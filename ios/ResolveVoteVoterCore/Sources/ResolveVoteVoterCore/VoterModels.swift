import Foundation

public struct VoterPeer: Identifiable, Hashable, Sendable {
    public let id: String
    public let nickname: String
    public let isConnected: Bool
    public let hasAuthenticatedAnnounce: Bool
    public let lastSeen: Date

    public init(
        id: String,
        nickname: String,
        isConnected: Bool,
        hasAuthenticatedAnnounce: Bool,
        lastSeen: Date
    ) {
        self.id = id
        self.nickname = nickname
        self.isConnected = isConnected
        self.hasAuthenticatedAnnounce = hasAuthenticatedAnnounce
        self.lastSeen = lastSeen
    }
}

public struct VoterMessage: Equatable, Sendable {
    public let peerID: String
    public let nickname: String
    public let content: String
    public let messageID: String
    public let isPrivate: Bool
    public let isAuthenticated: Bool

    public init(
        peerID: String,
        nickname: String,
        content: String,
        messageID: String,
        isPrivate: Bool,
        isAuthenticated: Bool
    ) {
        self.peerID = peerID
        self.nickname = nickname
        self.content = content
        self.messageID = messageID
        self.isPrivate = isPrivate
        self.isAuthenticated = isAuthenticated
    }
}

public enum VoterRadioState: String, Equatable, Sendable {
    case unknown
    case resetting
    case unsupported
    case unauthorized
    case poweredOff
    case poweredOn
}

public enum VoterDeliveryState: Equatable, Sendable {
    case sending
    case sent
    case delivered
    case read
    case failed(String)
}

public enum VoterMeshEvent: Equatable, Sendable {
    case radioState(VoterRadioState)
    case peers([VoterPeer])
    case message(VoterMessage)
    case delivery(messageID: String, state: VoterDeliveryState)
}

@MainActor
public protocol VoterMeshTransport: AnyObject {
    var eventHandler: ((VoterMeshEvent) -> Void)? { get set }
    var localPeerID: String { get }

    func start()
    func stop()
    func updateNickname(_ nickname: String)

    @discardableResult
    func sendPrivate(
        _ content: String,
        to peerID: String,
        messageID: String
    ) -> String
}

public struct HostCandidate: Identifiable, Hashable, Sendable {
    public enum Discovery: String, Sendable {
        case taggedAnnouncement
        case resolveVoteNickname
        case manual
        case rememberedIdentity
    }

    public let id: String
    public let nickname: String
    public let isConnected: Bool
    public let discovery: Discovery

    public var shortPeerID: String {
        String(id.suffix(8)).uppercased()
    }
}

public enum PollState: Equatable, Sendable {
    case waiting
    case open(code: String, clip: String)
}

public enum VoteFeedback: Equatable, Sendable {
    case idle
    case sending(Int)
    case recorded(Int)
    case updated(Int)
    case retry(Int)
    case error(String)
}

public struct PendingVote: Equatable, Sendable {
    public let messageID: String
    public let hostID: String
    public let roundCode: String
    public let rating: Int
    public let command: String
}

public struct PollStateRevision: Equatable, Sendable {
    public let session: String
    public let version: Int

    public init(session: String, version: Int) {
        self.session = session
        self.version = version
    }
}

public enum ResolveVoteHostEvent: Equatable, Sendable {
    case pollWaiting(revision: PollStateRevision?)
    case pollOpen(
        code: String,
        clip: String,
        previousVote: Int?,
        revision: PollStateRevision?
    )
    case voteAcknowledgement(code: String, rating: Int, result: String)
    case error(code: String)
}
