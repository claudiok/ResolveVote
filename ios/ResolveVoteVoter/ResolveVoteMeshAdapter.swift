import Foundation
import ResolveVoteMesh
import ResolveVoteVoterCore

@MainActor
final class ResolveVoteMeshAdapter: VoterMeshTransport {
    var eventHandler: ((VoterMeshEvent) -> Void)?

    var localPeerID: String { client.localPeerID }

    private let client: ResolveVoteMeshClient

    init(nickname: String) {
        client = ResolveVoteMeshClient(nickname: nickname)
        client.eventHandler = { [weak self] event in
            self?.forward(event)
        }
    }

    func start() {
        client.start()
    }

    func stop() {
        client.stop()
    }

    func updateNickname(_ nickname: String) {
        client.updateNickname(nickname)
    }

    @discardableResult
    func sendPrivate(
        _ content: String,
        to peerID: String,
        messageID: String
    ) -> String {
        client.sendPrivate(content, to: peerID, messageID: messageID)
    }

    private func forward(_ event: ResolveVoteMeshEvent) {
        switch event {
        case .radioState(let state):
            eventHandler?(.radioState(VoterRadioState(rawValue: state.rawValue) ?? .unknown))
        case .peers(let peers):
            eventHandler?(
                .peers(
                    peers.map {
                        VoterPeer(
                            id: $0.id,
                            nickname: $0.nickname,
                            isConnected: $0.isConnected,
                            hasAuthenticatedAnnounce: $0.isVerified,
                            lastSeen: $0.lastSeen
                        )
                    }
                )
            )
        case .message(let message):
            eventHandler?(
                .message(
                    VoterMessage(
                        peerID: message.peerID,
                        nickname: message.nickname,
                        content: message.content,
                        messageID: message.messageID,
                        isPrivate: message.isPrivate,
                        isAuthenticated: message.isAuthenticated
                    )
                )
            )
        case .delivery(let messageID, let state):
            eventHandler?(.delivery(messageID: messageID, state: deliveryState(state)))
        }
    }

    private func deliveryState(_ state: ResolveVoteMeshDeliveryState) -> VoterDeliveryState {
        switch state {
        case .sending: return .sending
        case .sent: return .sent
        case .delivered: return .delivered
        case .read: return .read
        case .failed(let reason): return .failed(reason)
        }
    }
}
