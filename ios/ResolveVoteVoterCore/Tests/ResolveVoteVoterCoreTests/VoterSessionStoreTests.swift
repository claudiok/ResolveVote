import XCTest
@testable import ResolveVoteVoterCore

@MainActor
final class VoterSessionStoreTests: XCTestCase {
    private var suiteName: String!
    private var defaults: UserDefaults!
    private var transport: FakeTransport!
    private var store: VoterSessionStore!

    override func setUp() {
        super.setUp()
        suiteName = "ResolveVoteVoterCoreTests.\(UUID())"
        defaults = UserDefaults(suiteName: suiteName)!
        transport = FakeTransport()
        store = VoterSessionStore(
            transport: transport,
            defaults: defaults,
            acknowledgementTimeout: .seconds(60)
        )
        XCTAssertTrue(store.setDisplayName("Alice"))
        store.start()
    }

    override func tearDown() {
        store.stop()
        defaults.removePersistentDomain(forName: suiteName)
        store = nil
        transport = nil
        defaults = nil
        suiteName = nil
        super.tearDown()
    }

    func testTaggedSignedHostIsDiscoveredAndRegisters() {
        transport.emit(.peers([hostPeer()]))
        transport.emit(.message(hostAnnouncement(authenticated: true)))
        store.selectAutomaticallyIfUnambiguous()

        XCTAssertEqual(store.selectedHost?.id, "HOST0001")
        XCTAssertEqual(transport.sent.last?.content, "rv-client 1")
    }

    func testUnsignedHostAnnouncementIsRejected() {
        transport.emit(.peers([hostPeer(verified: false)]))
        transport.emit(.message(hostAnnouncement(authenticated: false)))
        store.selectAutomaticallyIfUnambiguous()
        XCTAssertNil(store.selectedHost)
    }

    func testMultipleHostsRequireSelection() {
        let second = VoterPeer(
            id: "HOST0002", nickname: "ResolveVote-B", isConnected: true,
            hasAuthenticatedAnnounce: true, lastSeen: .now
        )
        transport.emit(.peers([hostPeer(), second]))
        XCTAssertEqual(store.hostCandidates.count, 2)
        store.selectAutomaticallyIfUnambiguous()
        XCTAssertNil(store.selectedHost)
    }

    func testAuthenticatedRelayHostDoesNotRequireADirectBLELink() {
        let relayed = VoterPeer(
            id: "HOST0001", nickname: "ResolveVote-A", isConnected: false,
            hasAuthenticatedAnnounce: true, lastSeen: .now
        )
        transport.emit(.peers([relayed]))
        store.selectAutomaticallyIfUnambiguous()

        XCTAssertEqual(store.selectedHost?.isConnected, true)
        XCTAssertEqual(transport.sent.last?.content, "rv-client 1")
    }

    func testWrongHostAndWrongRoundAreRejected() {
        connectAndOpen()
        transport.emit(.message(structuredMessage(
            peerID: "EVIL", json: #"{"type":"poll","state":"open","code":"ZZZ2","clip":"wrong","previous_vote":null}"#
        )))
        XCTAssertEqual(store.poll, .open(code: "K7M4", clip: "clip.mov"))

        store.castVote(4)
        let pending = store.pendingVote!
        transport.emit(.message(structuredMessage(
            json: #"{"type":"vote_ack","code":"ZZZ2","rating":4,"result":"recorded"}"#
        )))
        XCTAssertEqual(store.pendingVote, pending)
    }

    func testRestoredVoteAndAcknowledgementUpdateReducer() {
        connectAndOpen(previousVote: 3)
        XCTAssertEqual(store.selectedVote, 3)

        store.castVote(5)
        let sent = transport.sent.last!
        XCTAssertEqual(sent.content, "rv K7M4 5")
        transport.emit(.message(structuredMessage(
            json: #"{"type":"vote_ack","code":"K7M4","rating":5,"result":"updated"}"#
        )))
        XCTAssertEqual(store.selectedVote, 5)
        XCTAssertEqual(store.feedback, .updated(5))
        XCTAssertNil(store.pendingVote)
    }

    func testRetryReusesMessageID() {
        connectAndOpen()
        store.castVote(2)
        let first = transport.sent.last!
        store.markPendingVoteTimedOut(messageID: first.messageID)
        XCTAssertEqual(store.feedback, .retry(2))
        store.retryPendingVote()
        XCTAssertEqual(transport.sent.last?.messageID, first.messageID)
        XCTAssertEqual(transport.sent.last?.content, first.content)
    }

    func testBluetoothLossPreservesPendingVoteForSameIDRetry() {
        transport.emit(.radioState(.poweredOn))
        connectAndOpen()
        store.castVote(2)
        let first = transport.sent.last!

        transport.emit(.radioState(.poweredOff))
        XCTAssertEqual(store.feedback, .retry(2))
        store.retryPendingVote()
        XCTAssertEqual(transport.sent.filter { $0.content == first.content }.count, 1)

        transport.emit(.radioState(.poweredOn))
        store.retryPendingVote()
        XCTAssertEqual(transport.sent.last?.messageID, first.messageID)
        XCTAssertEqual(transport.sent.filter { $0.content == first.content }.count, 2)
    }

    func testDisplayNamePersistsAndIsSanitized() {
        XCTAssertTrue(store.setDisplayName("  User: 7\n"))
        XCTAssertEqual(store.displayName, "User- 7")
        XCTAssertEqual(defaults.string(forKey: VoterSessionStore.displayNameKey), "User- 7")
        XCTAssertFalse(store.setDisplayName("\n\t"))
    }

    func testHostLossRetainsIdentityAndDoesNotSwitch() {
        connectAndOpen()
        transport.emit(.peers([]))
        XCTAssertEqual(store.selectedHost?.id, "HOST0001")
        XCTAssertEqual(store.selectedHost?.isConnected, false)
        XCTAssertEqual(store.rememberedHostID, "HOST0001")
        XCTAssertEqual(store.poll, .open(code: "K7M4", clip: "clip.mov"))

        transport.emit(.peers([VoterPeer(
            id: "HOST9999", nickname: "ResolveVote-other", isConnected: true,
            hasAuthenticatedAnnounce: true, lastSeen: .now
        )]))
        store.selectAutomaticallyIfUnambiguous()
        XCTAssertEqual(store.selectedHost?.id, "HOST0001")
    }

    func testReconnectPreservesPollAndRequestsFreshState() {
        connectAndOpen()
        transport.sent.removeAll()

        transport.emit(.peers([]))
        XCTAssertEqual(store.poll, .open(code: "K7M4", clip: "clip.mov"))
        XCTAssertFalse(store.isVotingEnabled)

        transport.emit(.peers([hostPeer()]))
        XCTAssertEqual(store.poll, .open(code: "K7M4", clip: "clip.mov"))
        XCTAssertEqual(transport.sent.last?.content, "rv-client 1")
    }

    func testAutomaticSelectionRefreshDoesNotResetAnOpenPoll() {
        connectAndOpen(previousVote: 4)
        let sentCount = transport.sent.count

        store.selectAutomaticallyIfUnambiguous()

        XCTAssertEqual(store.poll, .open(code: "K7M4", clip: "clip.mov"))
        XCTAssertEqual(store.displayedPoll, .open(code: "K7M4", clip: "clip.mov"))
        XCTAssertEqual(store.selectedVote, 4)
        XCTAssertEqual(transport.sent.count, sentCount)
    }

    func testSustainedHostLossRetainsLastAuthenticatedPoll() async {
        rebuildStore(hostLossGrace: .milliseconds(20))
        connectAndOpen()

        transport.emit(.peers([]))
        XCTAssertEqual(store.poll, .open(code: "K7M4", clip: "clip.mov"))
        try? await Task.sleep(for: .milliseconds(40))

        XCTAssertEqual(store.poll, .open(code: "K7M4", clip: "clip.mov"))
        XCTAssertEqual(store.selectedHost?.isConnected, false)
        XCTAssertEqual(
            store.feedback,
            .error("ResolveVote host lost. Searching for the same identity…")
        )
    }

    func testStateSyncRetriesUntilPollStateArrives() async {
        rebuildStore(stateSyncRetryDelays: [.milliseconds(10)])
        transport.emit(.peers([hostPeer()]))
        store.selectAutomaticallyIfUnambiguous()
        XCTAssertEqual(helloCount, 1)

        try? await Task.sleep(for: .milliseconds(25))
        XCTAssertGreaterThanOrEqual(helloCount, 2)

        transport.emit(.message(structuredMessage(
            json: #"{"type":"poll","state":"waiting","session":"HOST-A","version":0}"#
        )))
        let countAfterState = helloCount
        try? await Task.sleep(for: .milliseconds(25))
        XCTAssertEqual(helloCount, countAfterState)
    }

    func testBriefWaitingStateIsNotPresented() async {
        rebuildStore(briefWaitingSuppression: .milliseconds(25))
        connectAndOpen()

        transport.emit(.message(structuredMessage(
            json: #"{"type":"poll","state":"waiting"}"#
        )))
        XCTAssertEqual(store.poll, .waiting)
        XCTAssertEqual(store.displayedPoll, .open(code: "K7M4", clip: "clip.mov"))

        transport.emit(.message(structuredMessage(
            json: #"{"type":"poll","state":"open","code":"NEXT","clip":"next.mov","previous_vote":null}"#
        )))
        try? await Task.sleep(for: .milliseconds(40))

        XCTAssertEqual(store.poll, .open(code: "NEXT", clip: "next.mov"))
        XCTAssertEqual(store.displayedPoll, .open(code: "NEXT", clip: "next.mov"))
    }

    func testSustainedWaitingStateIsPresentedAfterSuppressionWindow() async {
        rebuildStore(briefWaitingSuppression: .milliseconds(20))
        connectAndOpen()

        transport.emit(.message(structuredMessage(
            json: #"{"type":"poll","state":"waiting"}"#
        )))
        XCTAssertEqual(store.poll, .waiting)
        XCTAssertEqual(store.displayedPoll, .open(code: "K7M4", clip: "clip.mov"))

        try? await Task.sleep(for: .milliseconds(40))
        XCTAssertEqual(store.displayedPoll, .waiting)
    }

    func testDelayedPollStateCannotRollBackNewerState() {
        transport.emit(.peers([hostPeer()]))
        store.selectAutomaticallyIfUnambiguous()
        transport.emit(.message(structuredMessage(
            json: #"{"type":"poll","state":"open","code":"NEW2","clip":"new.mov","previous_vote":null,"session":"HOST-A","version":2}"#
        )))
        store.castVote(4)
        transport.emit(.message(structuredMessage(
            json: #"{"type":"vote_ack","code":"NEW2","rating":4,"result":"recorded"}"#
        )))
        transport.emit(.message(structuredMessage(
            json: #"{"type":"poll","state":"open","code":"NEW2","clip":"new.mov","previous_vote":null,"session":"HOST-A","version":2}"#
        )))
        XCTAssertEqual(store.selectedVote, 4)

        transport.emit(.message(structuredMessage(
            json: #"{"type":"poll","state":"waiting","session":"HOST-A","version":1}"#
        )))
        XCTAssertEqual(store.poll, .open(code: "NEW2", clip: "new.mov"))

        // A new host process has a new session and may restart its counter.
        transport.emit(.message(structuredMessage(
            json: #"{"type":"poll","state":"waiting","session":"HOST-B","version":0}"#
        )))
        XCTAssertEqual(store.poll, .waiting)

        // A delayed packet from the retired process must not become current.
        transport.emit(.message(structuredMessage(
            json: #"{"type":"poll","state":"open","code":"OLD2","clip":"old.mov","previous_vote":null,"session":"HOST-A","version":3}"#
        )))
        XCTAssertEqual(store.poll, .waiting)
    }

    func testProtocolFixtures() {
        XCTAssertEqual(
            ResolveVoteProtocol.decodeHostEvent(
                #"rv-event 1 {"clip":"photo.jpg","code":"AB23","previous_vote":4,"session":"HOST-A","state":"open","type":"poll","version":7}"#
            ),
            .pollOpen(
                code: "AB23",
                clip: "photo.jpg",
                previousVote: 4,
                revision: PollStateRevision(session: "HOST-A", version: 7)
            )
        )
        XCTAssertEqual(
            ResolveVoteProtocol.decodeHostEvent(
                #"rv-event 1 {"state":"waiting","type":"poll"}"#
            ),
            .pollWaiting(revision: nil)
        )
        XCTAssertNil(ResolveVoteProtocol.decodeHostEvent(
            #"rv-event 1 {"state":"waiting","type":"poll","version":1}"#
        ))
        XCTAssertNil(ResolveVoteProtocol.voteCommand(code: "BAD!", rating: 4))
    }

    private var helloCount: Int {
        transport.sent.filter { $0.content == "rv-client 1" }.count
    }

    private func rebuildStore(
        hostLossGrace: Duration = .seconds(60),
        stateSyncRetryDelays: [Duration] = [.seconds(60)],
        briefWaitingSuppression: Duration = .milliseconds(500)
    ) {
        store.stop()
        transport = FakeTransport()
        store = VoterSessionStore(
            transport: transport,
            defaults: defaults,
            acknowledgementTimeout: .seconds(60),
            hostLossGrace: hostLossGrace,
            stateSyncRetryDelays: stateSyncRetryDelays,
            briefWaitingSuppression: briefWaitingSuppression
        )
        store.start()
    }

    private func connectAndOpen(previousVote: Int? = nil) {
        transport.emit(.peers([hostPeer()]))
        store.selectAutomaticallyIfUnambiguous()
        let previous = previousVote.map(String.init) ?? "null"
        transport.emit(.message(structuredMessage(
            json: "{\"type\":\"poll\",\"state\":\"open\",\"code\":\"K7M4\",\"clip\":\"clip.mov\",\"previous_vote\":\(previous)}"
        )))
    }

    private func hostPeer(verified: Bool = true) -> VoterPeer {
        VoterPeer(
            id: "HOST0001", nickname: "ResolveVote-A", isConnected: true,
            hasAuthenticatedAnnounce: verified, lastSeen: .now
        )
    }

    private func hostAnnouncement(authenticated: Bool) -> VoterMessage {
        VoterMessage(
            peerID: "HOST0001", nickname: "ResolveVote-A",
            content: "ResolveVote bot online. DM this account to vote. [rv-host:1]",
            messageID: UUID().uuidString, isPrivate: false,
            isAuthenticated: authenticated
        )
    }

    private func structuredMessage(
        peerID: String = "HOST0001",
        json: String
    ) -> VoterMessage {
        VoterMessage(
            peerID: peerID, nickname: "ResolveVote-A",
            content: "rv-event 1 \(json)", messageID: UUID().uuidString,
            isPrivate: true, isAuthenticated: true
        )
    }

}

@MainActor
private final class FakeTransport: VoterMeshTransport {
    struct Sent: Equatable {
        let content: String
        let peerID: String
        let messageID: String
    }

    var eventHandler: ((VoterMeshEvent) -> Void)?
    var localPeerID = "LOCAL001"
    var sent: [Sent] = []
    var started = false

    func start() { started = true }
    func stop() { started = false }
    func updateNickname(_ nickname: String) {}

    func sendPrivate(_ content: String, to peerID: String, messageID: String) -> String {
        sent.append(Sent(content: content, peerID: peerID, messageID: messageID))
        return messageID
    }

    func emit(_ event: VoterMeshEvent) {
        eventHandler?(event)
    }
}
