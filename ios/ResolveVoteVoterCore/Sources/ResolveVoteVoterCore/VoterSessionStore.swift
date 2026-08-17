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
    @Published public private(set) var displayedPoll: PollState = .waiting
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
    private let hostLossGrace: Duration
    private let stateSyncRetryDelays: [Duration]
    private let briefWaitingSuppression: Duration
    private var taggedHostIDs: Set<String> = []
    private var seenMessageIDs: Set<String> = []
    private var seenMessageOrder: [String] = []
    private var timeoutTask: Task<Void, Never>?
    private var hostLossTask: Task<Void, Never>?
    private var stateSyncTask: Task<Void, Never>?
    private var waitingPresentationTask: Task<Void, Never>?
    private var awaitingPollState = false
    private var pollStateSession: String?
    private var pollStateVersion: Int?
    private var retiredPollStateSessions: [String] = []
    private var wasSelectedHostConnected = false
    private var connectionInterrupted = false
    private var radioFailureActive = false
    private var started = false

    public init(
        transport: VoterMeshTransport,
        defaults: UserDefaults = .standard,
        acknowledgementTimeout: Duration = .seconds(6),
        hostLossGrace: Duration = .seconds(5),
        stateSyncRetryDelays: [Duration] = [
            .seconds(1), .seconds(2), .seconds(4), .seconds(5)
        ],
        briefWaitingSuppression: Duration = .milliseconds(500)
    ) {
        self.transport = transport
        self.defaults = defaults
        self.acknowledgementTimeout = acknowledgementTimeout
        self.hostLossGrace = hostLossGrace
        self.stateSyncRetryDelays = stateSyncRetryDelays.isEmpty
            ? [.seconds(5)]
            : stateSyncRetryDelays
        self.briefWaitingSuppression = briefWaitingSuppression
        displayName = defaults.string(forKey: Self.displayNameKey) ?? ""
        transport.eventHandler = { [weak self] event in
            self?.handle(event)
        }
    }

    deinit {
        timeoutTask?.cancel()
        hostLossTask?.cancel()
        stateSyncTask?.cancel()
        waitingPresentationTask?.cancel()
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
        hostLossTask?.cancel()
        hostLossTask = nil
        stateSyncTask?.cancel()
        stateSyncTask = nil
        waitingPresentationTask?.cancel()
        waitingPresentationTask = nil
        awaitingPollState = false
        connectionInterrupted = false
        pendingVote = nil
        updatePoll(.waiting, suppressBriefWaiting: false)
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
        let identityChanged = selectedHost?.id != candidate.id
        defaults.set(candidate.id, forKey: Self.selectedHostIDKey)
        timeoutTask?.cancel()
        timeoutTask = nil
        hostLossTask?.cancel()
        hostLossTask = nil
        stateSyncTask?.cancel()
        stateSyncTask = nil
        if identityChanged {
            resetPollStateRevision()
        }
        selectedHost = candidate
        wasSelectedHostConnected = candidate.isConnected
        connectionInterrupted = false
        updatePoll(.waiting, suppressBriefWaiting: false)
        selectedVote = nil
        pendingVote = nil
        feedback = .idle
        lastProtocolError = nil
        if candidate.isConnected {
            beginStateSync(to: candidate.id)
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
        hostLossTask?.cancel()
        hostLossTask = nil
        stateSyncTask?.cancel()
        stateSyncTask = nil
        awaitingPollState = false
        connectionInterrupted = false
        resetPollStateRevision()
        defaults.removeObject(forKey: Self.selectedHostIDKey)
        selectedHost = nil
        wasSelectedHostConnected = false
        updatePoll(.waiting, suppressBriefWaiting: false)
        selectedVote = nil
        pendingVote = nil
        feedback = .idle
    }

    /// Called after a short discovery window. A remembered identity wins;
    /// otherwise exactly one authenticated ResolveVote candidate is selected.
    public func selectAutomaticallyIfUnambiguous() {
        // Peer snapshots change frequently on a BLE mesh. Do not re-select an
        // already selected host: that would reset a perfectly valid open poll
        // and briefly show the waiting UI on every discovery refresh.
        guard selectedHost == nil else { return }
        if let remembered = rememberedHostID,
           let peer = nearbyPeers.first(where: { $0.id == remembered }) {
            selectHost(candidate(for: peer, discovery: .rememberedIdentity))
            return
        }
        guard hostCandidates.count == 1,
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
            hostLossTask?.cancel()
            hostLossTask = nil
            let updated = candidate(
                for: peer,
                discovery: selectedHost?.discovery ?? .rememberedIdentity
            )
            selectedHost = updated
            wasSelectedHostConnected = updated.isConnected
            if updated.isConnected && !wasConnected {
                beginStateSync(to: peer.id)
            }
        } else if var selected = selectedHost {
            selected = HostCandidate(
                id: selected.id,
                nickname: selected.nickname,
                isConnected: false,
                discovery: selected.discovery
            )
            selectedHost = selected
            wasSelectedHostConnected = false
            stateSyncTask?.cancel()
            stateSyncTask = nil
            awaitingPollState = true
            connectionInterrupted = true
            if pendingVote == nil {
                feedback = .error("Connection interrupted. Reconnecting…")
            }
            scheduleSustainedHostLoss(for: selected.id)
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
        case .pollWaiting(let revision):
            guard acceptPollState(revision) else { return }
            markSelectedHostReachable()
            finishStateSync()
            timeoutTask?.cancel()
            timeoutTask = nil
            updatePoll(.waiting)
            selectedVote = nil
            pendingVote = nil
            feedback = .idle
        case .pollOpen(let code, let clip, let previousVote, let revision):
            guard acceptPollState(revision) else { return }
            markSelectedHostReachable()
            finishStateSync()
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
            updatePoll(.open(code: code, clip: clip))
            // Repeated state replies for one round can arrive out of order.
            // A stale pre-vote reply has `previous_vote: null`; do not let it
            // erase a vote already confirmed during the same round.
            if isNewRound || previousVote != nil || selectedVote == nil {
                selectedVote = previousVote
            }
            lastProtocolError = nil
        case .voteAcknowledgement(let code, let rating, let result):
            guard case .open(let currentCode, _) = poll,
                  currentCode == code,
                  let pending = pendingVote,
                  pending.roundCode == code,
                  pending.rating == rating else { return }
            markSelectedHostReachable()
            timeoutTask?.cancel()
            timeoutTask = nil
            selectedVote = rating
            pendingVote = nil
            feedback = result == "updated" ? .updated(rating) : .recorded(rating)
        case .error(let code):
            markSelectedHostReachable()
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

    private func beginStateSync(to peerID: String) {
        stateSyncTask?.cancel()
        awaitingPollState = true
        sendClientHello(to: peerID)
        let delays = stateSyncRetryDelays
        stateSyncTask = Task { [weak self] in
            var attempt = 0
            while !Task.isCancelled {
                let delay = delays[min(attempt, delays.count - 1)]
                attempt += 1
                do {
                    try await Task.sleep(for: delay)
                } catch {
                    return
                }
                guard let self,
                      self.awaitingPollState,
                      self.selectedHost?.id == peerID,
                      self.selectedHost?.isConnected == true else { return }
                self.sendClientHello(to: peerID)
            }
        }
    }

    private func finishStateSync() {
        awaitingPollState = false
        stateSyncTask?.cancel()
        stateSyncTask = nil
        if connectionInterrupted && pendingVote == nil {
            feedback = .idle
        }
        connectionInterrupted = false
    }

    /// Logical poll state changes immediately so voting is disabled as soon as
    /// a round closes. Presentation of a transition from open to waiting is
    /// delayed briefly, avoiding an hourglass flash when the next round opens
    /// almost immediately.
    private func updatePoll(
        _ newPoll: PollState,
        suppressBriefWaiting: Bool = true
    ) {
        poll = newPoll
        switch newPoll {
        case .open:
            waitingPresentationTask?.cancel()
            waitingPresentationTask = nil
            displayedPoll = newPoll
        case .waiting:
            guard suppressBriefWaiting else {
                waitingPresentationTask?.cancel()
                waitingPresentationTask = nil
                displayedPoll = .waiting
                return
            }
            guard case .open = displayedPoll else {
                displayedPoll = .waiting
                return
            }
            guard waitingPresentationTask == nil else { return }
            let delay = briefWaitingSuppression
            waitingPresentationTask = Task { [weak self] in
                do {
                    try await Task.sleep(for: delay)
                } catch {
                    return
                }
                guard let self, self.poll == .waiting else { return }
                self.displayedPoll = .waiting
                self.waitingPresentationTask = nil
            }
        }
    }

    private func markSelectedHostReachable() {
        guard let selected = selectedHost, !selected.isConnected else { return }
        hostLossTask?.cancel()
        hostLossTask = nil
        selectedHost = HostCandidate(
            id: selected.id,
            nickname: selected.nickname,
            isConnected: true,
            discovery: selected.discovery
        )
        wasSelectedHostConnected = true
    }

    private func scheduleSustainedHostLoss(for peerID: String) {
        guard hostLossTask == nil else { return }
        let grace = hostLossGrace
        hostLossTask = Task { [weak self] in
            do {
                try await Task.sleep(for: grace)
            } catch {
                return
            }
            guard let self,
                  self.selectedHost?.id == peerID,
                  self.selectedHost?.isConnected == false else { return }
            self.hostLossTask = nil
            self.connectionInterrupted = true
            if let pending = self.pendingVote {
                self.feedback = .retry(pending.rating)
            } else {
                self.feedback = .error(
                    "ResolveVote host lost. Searching for the same identity…"
                )
            }
        }
    }

    private func acceptPollState(_ revision: PollStateRevision?) -> Bool {
        guard let revision else {
            // Once this host has spoken the versioned protocol, an old
            // unversioned packet must not be allowed to roll state backward.
            return pollStateSession == nil
        }
        if pollStateSession == revision.session {
            guard revision.version >= (pollStateVersion ?? -1) else { return false }
            pollStateVersion = revision.version
            return true
        }
        if retiredPollStateSessions.contains(revision.session) {
            return false
        }
        if let previous = pollStateSession {
            retiredPollStateSessions.append(previous)
            if retiredPollStateSessions.count > 8 {
                retiredPollStateSessions.removeFirst(
                    retiredPollStateSessions.count - 8
                )
            }
        }
        pollStateSession = revision.session
        pollStateVersion = revision.version
        return true
    }

    private func resetPollStateRevision() {
        pollStateSession = nil
        pollStateVersion = nil
        retiredPollStateSessions.removeAll(keepingCapacity: true)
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
