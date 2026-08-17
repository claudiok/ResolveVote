import BitFoundation
import CoreBluetooth
import Foundation

public struct ResolveVoteMeshPeer: Identifiable, Hashable, Sendable {
    public let id: String
    public let nickname: String
    public let isConnected: Bool
    public let isVerified: Bool
    public let lastSeen: Date

    public init(
        id: String,
        nickname: String,
        isConnected: Bool,
        isVerified: Bool,
        lastSeen: Date
    ) {
        self.id = id
        self.nickname = nickname
        self.isConnected = isConnected
        self.isVerified = isVerified
        self.lastSeen = lastSeen
    }
}

public struct ResolveVoteMeshMessage: Equatable, Sendable {
    public let peerID: String
    public let nickname: String
    public let content: String
    public let messageID: String
    public let timestamp: Date
    public let isPrivate: Bool
    public let isAuthenticated: Bool
}

public enum ResolveVoteMeshRadioState: String, Sendable {
    case unknown
    case resetting
    case unsupported
    case unauthorized
    case poweredOff
    case poweredOn
}

public enum ResolveVoteMeshDeliveryState: Equatable, Sendable {
    case sending
    case sent
    case delivered
    case read
    case failed(String)
}

public enum ResolveVoteMeshEvent: Sendable {
    case radioState(ResolveVoteMeshRadioState)
    case peers([ResolveVoteMeshPeer])
    case message(ResolveVoteMeshMessage)
    case delivery(messageID: String, state: ResolveVoteMeshDeliveryState)
}

/// Narrow, UI-independent facade over the pinned Bitchat BLE/Noise engine.
/// All callbacks and methods are main-actor isolated; the upstream transport
/// owns its internal serial queues and returns events to the main actor.
@MainActor
public final class ResolveVoteMeshClient: NSObject {
    public var eventHandler: ((ResolveVoteMeshEvent) -> Void)?

    public var localPeerID: String { service.myPeerID.id }
    public var nickname: String { service.myNickname }

    private let service: BLEService
    private var started = false
    private var peersByID: [String: ResolveVoteMeshPeer] = [:]

    public init(nickname: String) {
        let keychain = KeychainManager.makeDefault()
        let identityManager = SecureIdentityStateManager(keychain)
        let identityBridge = NostrIdentityBridge(keychain: keychain)
        service = BLEService(
            keychain: keychain,
            idBridge: identityBridge,
            identityManager: identityManager
        )
        service.votingOnlyMode = true
        super.init()
        service.eventDelegate = self
        service.peerEventsDelegate = self
        service.setNickname(nickname)
    }

    public func start() {
        guard !started else { return }
        started = true
        service.startServices()
        eventHandler?(.radioState(radioState(service.getCurrentBluetoothState())))
        publishPeers(service.currentPeerSnapshots())
    }

    public func stop() {
        guard started else { return }
        started = false
        service.stopServices()
    }

    public func updateNickname(_ nickname: String) {
        service.setNickname(nickname)
    }

    @discardableResult
    public func sendPrivate(
        _ content: String,
        to peerID: String,
        messageID: String = UUID().uuidString
    ) -> String {
        let peer = PeerID(str: peerID)
        service.sendPrivateMessage(
            content,
            to: peer,
            recipientNickname: service.peerNickname(peerID: peer) ?? "ResolveVote",
            messageID: messageID
        )
        return messageID
    }

    private func publishPeers(_ snapshots: [TransportPeerSnapshot]) {
        let peers = snapshots.map {
            ResolveVoteMeshPeer(
                id: $0.peerID.id,
                nickname: $0.nickname,
                isConnected: $0.isConnected,
                isVerified: $0.isVerified,
                lastSeen: $0.lastSeen
            )
        }
        peersByID = Dictionary(uniqueKeysWithValues: peers.map { ($0.id, $0) })
        eventHandler?(.peers(peers))
    }

    private func deliveryState(_ status: DeliveryStatus) -> ResolveVoteMeshDeliveryState {
        switch status {
        case .notSentYet, .sending:
            return .sending
        case .sent, .carried, .partiallyDelivered:
            return .sent
        case .delivered:
            return .delivered
        case .read:
            return .read
        case .failed(let reason):
            return .failed(reason)
        }
    }

    private func radioState(_ state: CBManagerState) -> ResolveVoteMeshRadioState {
        switch state {
        case .unknown: return .unknown
        case .resetting: return .resetting
        case .unsupported: return .unsupported
        case .unauthorized: return .unauthorized
        case .poweredOff: return .poweredOff
        case .poweredOn: return .poweredOn
        @unknown default: return .unknown
        }
    }
}

extension ResolveVoteMeshClient: TransportPeerEventsDelegate {
    func didUpdatePeerSnapshots(_ snapshots: [TransportPeerSnapshot]) {
        publishPeers(snapshots)
    }
}

extension ResolveVoteMeshClient: TransportEventDelegate {
    func didReceiveTransportEvent(_ event: TransportEvent) {
        switch event {
        case let .publicMessageReceived(peerID, nickname, content, timestamp, messageID):
            eventHandler?(
                .message(
                    ResolveVoteMeshMessage(
                        peerID: peerID.id,
                        nickname: nickname,
                        content: content,
                        messageID: messageID ?? UUID().uuidString,
                        timestamp: timestamp,
                        isPrivate: false,
                        // BLEPublicMessageHandler emits this event only after
                        // verifying the packet signature against the sender.
                        isAuthenticated: true
                    )
                )
            )

        case let .noisePayloadReceived(peerID, type, payload, timestamp):
            guard type == .privateMessage,
                  let packet = PrivateMessagePacket.decode(from: payload) else { return }
            let nickname = service.peerNickname(peerID: peerID) ?? "ResolveVote"
            eventHandler?(
                .message(
                    ResolveVoteMeshMessage(
                        peerID: peerID.id,
                        nickname: nickname,
                        content: packet.content,
                        messageID: packet.messageID,
                        timestamp: timestamp,
                        isPrivate: true,
                        isAuthenticated: true
                    )
                )
            )
            service.sendDeliveryAck(for: packet.messageID, to: peerID)

        case let .messageDeliveryStatusUpdated(messageID, status):
            eventHandler?(.delivery(messageID: messageID, state: deliveryState(status)))

        case let .bluetoothStateUpdated(state):
            eventHandler?(.radioState(radioState(state)))

        case .peerConnected, .peerDisconnected, .peerListUpdated:
            publishPeers(service.currentPeerSnapshots())

        case .peerSnapshotsUpdated(let snapshots):
            publishPeers(snapshots)

        case .messageReceived, .groupMessageReceived, .publicVoiceFrameReceived:
            break
        }
    }
}
