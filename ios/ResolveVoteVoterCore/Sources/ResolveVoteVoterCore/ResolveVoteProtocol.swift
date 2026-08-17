import Foundation

public enum ResolveVoteProtocol {
    public static let discoveryTag = "[rv-host:1]"
    public static let structuredPrefix = "rv-event 1 "
    public static let clientHello = "rv-client 1"

    public static func isTaggedHostAnnouncement(_ message: VoterMessage) -> Bool {
        !message.isPrivate
            && message.isAuthenticated
            && message.content.contains(discoveryTag)
    }

    public static func isFallbackHostNickname(_ nickname: String) -> Bool {
        nickname == "ResolveVote" || nickname.hasPrefix("ResolveVote-")
    }

    public static func voteCommand(code: String, rating: Int) -> String? {
        guard code.range(of: #"\A[A-Z2-9]{4}\z"#, options: .regularExpression) != nil,
              (1...5).contains(rating) else { return nil }
        return "rv \(code) \(rating)"
    }

    public static func decodeHostEvent(_ content: String) -> ResolveVoteHostEvent? {
        guard content.hasPrefix(structuredPrefix) else { return nil }
        let json = Data(content.dropFirst(structuredPrefix.count).utf8)
        guard let envelope = try? JSONDecoder().decode(Envelope.self, from: json) else {
            return nil
        }
        let revision: PollStateRevision?
        switch (envelope.session, envelope.version) {
        case (nil, nil):
            // Keep compatibility with the first ResolveVote host spike.
            revision = nil
        case let (session?, version?)
            where !session.isEmpty && session.count <= 64 && version >= 0:
            revision = PollStateRevision(session: session, version: version)
        default:
            return nil
        }
        switch envelope.type {
        case "poll":
            switch envelope.state {
            case "waiting":
                return .pollWaiting(revision: revision)
            case "open":
                guard let code = envelope.code,
                      let clip = envelope.clip,
                      voteCommand(code: code, rating: 1) != nil else { return nil }
                let previous = envelope.previousVote.flatMap { (1...5).contains($0) ? $0 : nil }
                return .pollOpen(
                    code: code,
                    clip: clip,
                    previousVote: previous,
                    revision: revision
                )
            default:
                return nil
            }
        case "vote_ack":
            guard let code = envelope.code,
                  let rating = envelope.rating,
                  let result = envelope.result,
                  voteCommand(code: code, rating: rating) != nil,
                  result == "recorded" || result == "updated" else { return nil }
            return .voteAcknowledgement(code: code, rating: rating, result: result)
        case "error":
            guard let code = envelope.code, !code.isEmpty else { return nil }
            return .error(code: code)
        default:
            return nil
        }
    }

    private struct Envelope: Decodable {
        let type: String
        let state: String?
        let code: String?
        let clip: String?
        let previousVote: Int?
        let rating: Int?
        let result: String?
        let session: String?
        let version: Int?

        enum CodingKeys: String, CodingKey {
            case type, state, code, clip, rating, result, session, version
            case previousVote = "previous_vote"
        }
    }
}
