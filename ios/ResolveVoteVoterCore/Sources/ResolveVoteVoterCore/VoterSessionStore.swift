import Combine
import Foundation

@MainActor
public final class VoterSessionStore: ObservableObject {
    public static let displayNameKey = "ResolveVote.displayName"
    public static let selectedHostIDKey = "ResolveVote.selectedHostID"

    @Published public private(set) var radioState: VoterRadioState = .unknown
    @Published public private(set) var nearbyPeers: [VoterPeer] = []
    @Published public private(set) var hostCandidates: [HostCandidate] = []
    @Published public private(set) var selectedHost: HostCandidate?
    @Published public private(set) var poll: PollState = .waiting
    @Published public private(set) var selectedVote: Int?
    @Published public private(set) var feedback: VoteFeedback = .idle
    @Published public private(set) var pendingVote: PendingVote?
    @Published public private(set) var lastProtocolError: String?
    @Published public private(set) var displayName: String

    public var isVotingEnabled: Bool {
        guard radioState == .poweredOn,
              selectedHost?.isConnected == true,
              case .open = poll,
              pendingVote == nil else { return false }
        return true
    }

    public var rememberedHostID: String? {
        defaults.string(forKey: Self.selectedHostIDKey)
    }

    public var shortIdentity: String {
        let id = transport.localPeerID
        return id.isEmpty ? "Unavailable" : String(id.suffix(8)).uppercased()
    }

    private let transport: VoterMeshTransport
    private let defaults: UserDefaults
    private let acknowledgementTimeout: Duration
    private var taggedHostIDs: Set<String> = []
    private var seenMessageIDs: Set<String> = []
    private var seenMessageOrder: [String] = []
    private var timeoutTask: Task<Void, Never>?
    private var wasSelectedHostConnected = false
    private var radioFailureActive = false
    private var started = false

    public init(
        transport: VoterMeshTransport,
        defaults: UserDefaults = .standard,
        acknowledgementTimeout: Duration = .seconds(6)
    ) {
        self.transport = transport
        self.defaults = defaults
        self.acknowledgementTimeout = acknowledgementTimeout
        displayName = defaults.string(forKey: Self.displayNameKey) ?? ""
        transport.eventHandler = { [weak self] event in
            self?.handle(event)
        }
    }

    deinit {
        timeoutTask?.cancel()
    }

    public func start() {
        guard !started, !displayName.isEmpty else { return }
        started = true
        transport.updateNickname(displayName)
        transport.start()
    }

    public func stop() {
        timeoutTask?.cancel()
        timeoutTask = nil
        pendingVote = nil
        poll = .waiting
        feedback = .idle
        wasSelectedHostConnected = false
        if let selected = selectedHost {
            selectedHost = HostCandidate(
                id: selected.id,
                nickname: selected.nickname,
                isConnected: false,
                discovery: selected.discovery
            )
        }
        guard started else { return }
        started = false
        transport.stop()
    }

    @discardableResult
    public func setDisplayName(_ proposed: String) -> Bool {
        guard let normalized = Self.normalizedDisplayName(proposed) else { return false }
        displayName = normalized
        defaults.set(normalized, forKey: Self.displayNameKey)
        transport.updateNickname(normalized)
        return true
    }

    public func selectHost(_ candidate: HostCandidate) {
        guard candidate.id != transport.localPeerID else { return }
        defaults.set(candidate.id, forKey: Self.selectedHostIDKey)
        timeoutTask?.cancel()
        timeoutTask = nil
        selectedHost = candidate
        wasSelectedHostConnected = candidate.isConnected
        poll = .waiting
        selectedVote = nil
        pendingVote = nil
        feedback = .idle
        lastProtocolError = nil
        if candidate.isConnected {
            sendClientHello(to: candidate.id)
        }
    }

    public func selectPeerManually(_ peer: VoterPeer) {
        selectHost(
            HostCandidate(
                id: peer.id,
                nickname: peer.nickname,
                // Bitchat private packets are flood-routed. A peer with an
                // authenticated announce can be reachable through relays even
                // when it is not one of this phone's direct BLE links.
                isConnected: peer.hasAuthenticatedAnnounce,
                discovery: .manual
            )
        )
    }

    public func forgetSelectedHost() {
        timeoutTask?.cancel()
        timeoutTask = nil
        defaults.removeObject(forKey: Self.selectedHostIDKey)
        selectedHost = nil
        wasSelectedHostConnected = false
        poll = .waiting
        selectedVote = nil
        pendingVote = nil
        feedback = .idle
    }

    /// Called after a short discovery window. A remembered identity wins;
    /// otherwise exactly one authenticated ResolveVote candidate is selected.
    public func selectAutomaticallyIfUnambiguous() {
        if let remembered = rememberedHostID,
           let peer = nearbyPeers.first(where: { $0.id == remembered }) {
            selectHost(candidate(for: peer, discovery: .rememberedIdentity))
            return
        }
        guard selectedHost == nil, hostCandidates.count == 1,
              let only = hostCandidates.first else { return }
        selectHost(only)
    }

    public func castVote(_ rating: Int) {
        guard (1...5).contains(rating),
              pendingVote == nil,
              let host = selectedHost,
              host.isConnected,
              case .open(let code, _) = poll,
              let command = ResolveVoteProtocol.voteCommand(code: code, rating: rating)
        else { return }

        let pending = PendingVote(
            messageID: UUID().uuidString,
            hostID: host.id,
            roundCode: code,
            rating: rating,
            command: command
        )
        send(pending)
    }

    public func retryPendingVote() {
        guard radioState == .poweredOn,
              let pending = pendingVote,
              selectedHost?.id == pending.hostID,
              selectedHost?.isConnected == true,
              case .open(let code, _) = poll,
              code == pending.roundCode else { return }
        send(pending)
    }

    public func markPendingVoteTimedOut(messageID: String) {
        guard let pending = pendingVote, pending.messageID == messageID else { return }
        feedback = .retry(pending.rating)
    }

    public static func normalizedDisplayName(_ proposed: String) -> String? {
        let cleaned = proposed
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .unicodeScalars
            .filter { !CharacterSet.controlCharacters.contains($0) }
        let text = String(String.UnicodeScalarView(cleaned))
            .replacingOccurrences(of: ":", with: "-")
        let shortened = String(text.prefix(32)).trimmingCharacters(in: .whitespaces)
        return shortened.isEmpty ? nil : shortened
    }

    private func handle(_ event: VoterMeshEvent) {
        switch event {
        case .radioState(let state):
            radioState = state
            if state == .poweredOn {
                if radioFailureActive {
                    radioFailureActive = false
                    if pendingVote == nil {
                        feedback = .idle
                    }
                }
            } else {
                radioFailureActive = true
                if let pendingVote {
                    feedback = .retry(pendingVote.rating)
                } else {
                    feedback = .error(radioError(for: state))
                }
            }
        case .peers(let peers):
            handlePeers(peers)
        case .message(let message):
            handleMessage(message)
        case .delivery(let messageID, let state):
            handleDelivery(messageID: messageID, state: state)
        }
    }

    private func handlePeers(_ peers: [VoterPeer]) {
        nearbyPeers = peers
            .filter {
                $0.id != transport.localPeerID && $0.hasAuthenticatedAnnounce
            }
            .sorted { $0.nickname.localizedCaseInsensitiveCompare($1.nickname) == .orderedAscending }

        var candidates: [HostCandidate] = []
        for peer in nearbyPeers where peer.hasAuthenticatedAnnounce {
            let discovery: HostCandidate.Discovery?
            if taggedHostIDs.contains(peer.id) {
                discovery = .taggedAnnouncement
            } else if ResolveVoteProtocol.isFallbackHostNickname(peer.nickname) {
                discovery = .resolveVoteNickname
            } else {
                discovery = nil
            }
            if let discovery {
                candidates.append(candidate(for: peer, discovery: discovery))
            }
        }
        hostCandidates = candidates.sorted {
            if $0.discovery != $1.discovery {
                return $0.discovery == .taggedAnnouncement
            }
            return $0.nickname.localizedCaseInsensitiveCompare($1.nickname) == .orderedAscending
        }

        guard let selectedID = selectedHost?.id ?? rememberedHostID else { return }
        if let peer = nearbyPeers.first(where: { $0.id == selectedID }) {
            let wasConnected = wasSelectedHostConnected
            let updated = candidate(
                for: peer,
                discovery: selectedHost?.discovery ?? .rememberedIdentity
            )
            selectedHost = updated
            wasSelectedHostConnected = updated.isConnected
            if updated.isConnected && !wasConnected {
                sendClientHello(to: peer.id)
            }
        } else if var selected = selectedHost {
            timeoutTask?.cancel()
            timeoutTask = nil
            selected = HostCandidate(
                id: selected.id,
                nickname: selected.nickname,
                isConnected: false,
                discovery: selected.discovery
            )
            selectedHost = selected
            wasSelectedHostConnected = false
            poll = .waiting
            pendingVote = nil
            feedback = .error("ResolveVote host lost. Searching for the same identity…")
        }
    }

    private func handleMessage(_ message: VoterMessage) {
        guard remember(message.messageID) else { return }

        if ResolveVoteProtocol.isTaggedHostAnnouncement(message) {
            taggedHostIDs.insert(message.peerID)
            if let peer = nearbyPeers.first(where: { $0.id == message.peerID }) {
                upsertCandidate(candidate(for: peer, discovery: .taggedAnnouncement))
            } else {
                upsertCandidate(
                    HostCandidate(
                        id: message.peerID,
                        nickname: message.nickname,
                        isConnected: true,
                        discovery: .taggedAnnouncement
                    )
                )
            }
            return
        }

        guard message.isPrivate,
              message.isAuthenticated,
              message.peerID == selectedHost?.id,
              let hostEvent = ResolveVoteProtocol.decodeHostEvent(message.content)
        else { return }
        handleHostEvent(hostEvent)
    }

    private func handleHostEvent(_ event: ResolveVoteHostEvent) {
        switch event {
        case .pollWaiting:
            timeoutTask?.cancel()
            timeoutTask = nil
            poll = .waiting
            selectedVote = nil
            pendingVote = nil
            feedback = .idle
        case .pollOpen(let code, let clip, let previousVote):
            let isNewRound: Bool
            if case .open(let current, _) = poll {
                isNewRound = current != code
            } else {
                isNewRound = true
            }
            if isNewRound {
                timeoutTask?.cancel()
                timeoutTask = nil
                pendingVote = nil
                feedback = .idle
            }
            poll = .open(code: code, clip: clip)
            selectedVote = previousVote
            lastProtocolError = nil
        case .voteAcknowledgement(let code, let rating, let result):
            guard case .open(let currentCode, _) = poll,
                  currentCode == code,
                  let pending = pendingVote,
                  pending.roundCode == code,
                  pending.rating == rating else { return }
            timeoutTask?.cancel()
            timeoutTask = nil
            selectedVote = rating
            pendingVote = nil
            feedback = result == "updated" ? .updated(rating) : .recorded(rating)
        case .error(let code):
            timeoutTask?.cancel()
            timeoutTask = nil
            pendingVote = nil
            lastProtocolError = code
            feedback = .error(Self.humanError(code))
        }
    }

    private func handleDelivery(messageID: String, state: VoterDeliveryState) {
        guard let pending = pendingVote, pending.messageID == messageID else { return }
        if case .failed = state {
            timeoutTask?.cancel()
            timeoutTask = nil
            feedback = .retry(pending.rating)
        }
    }

    private func send(_ pending: PendingVote) {
        pendingVote = pending
        feedback = .sending(pending.rating)
        transport.sendPrivate(
            pending.command,
            to: pending.hostID,
            messageID: pending.messageID
        )
        timeoutTask?.cancel()
        let messageID = pending.messageID
        timeoutTask = Task { [weak self] in
            try? await Task.sleep(for: self?.acknowledgementTimeout ?? .seconds(6))
            guard !Task.isCancelled else { return }
            self?.markPendingVoteTimedOut(messageID: messageID)
        }
    }

    private func sendClientHello(to peerID: String) {
        transport.sendPrivate(
            ResolveVoteProtocol.clientHello,
            to: peerID,
            messageID: UUID().uuidString
        )
    }

    private func candidate(
        for peer: VoterPeer,
        discovery: HostCandidate.Discovery
    ) -> HostCandidate {
        HostCandidate(
            id: peer.id,
            nickname: peer.nickname,
            isConnected: peer.hasAuthenticatedAnnounce,
            discovery: discovery
        )
    }

    private func upsertCandidate(_ candidate: HostCandidate) {
        if let index = hostCandidates.firstIndex(where: { $0.id == candidate.id }) {
            hostCandidates[index] = candidate
        } else {
            hostCandidates.append(candidate)
        }
    }

    private func remember(_ messageID: String) -> Bool {
        guard !messageID.isEmpty, !seenMessageIDs.contains(messageID) else { return false }
        seenMessageIDs.insert(messageID)
        seenMessageOrder.append(messageID)
        while seenMessageOrder.count > 2_048 {
            seenMessageIDs.remove(seenMessageOrder.removeFirst())
        }
        return true
    }

    private func radioError(for state: VoterRadioState) -> String {
        switch state {
        case .unauthorized: return "Bluetooth permission is denied."
        case .unsupported: return "Bluetooth LE is unavailable on this device."
        case .poweredOff: return "Turn on Bluetooth to find ResolveVote."
        case .unknown, .resetting: return "Starting Bluetooth…"
        case .poweredOn: return ""
        }
    }

    private static func humanError(_ code: String) -> String {
        switch code {
        case "wrong_round": return "That clip is no longer open. Waiting for current state…"
        case "no_active_poll": return "Waiting for the next clip."
        case "invalid_vote": return "Choose a rating from 1 to 5."
        default: return "Host error: \(code)"
        }
    }
}
