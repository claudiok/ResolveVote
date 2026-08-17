import XCTest
@testable import ResolveVoteMesh

final class ResolveVoteMeshSmokeTests: XCTestCase {
    func testPublicBridgeModelsRemainValueTypes() {
        let peer = ResolveVoteMeshPeer(
            id: "0123456789abcdef",
            nickname: "ResolveVote",
            isConnected: true,
            isVerified: true,
            lastSeen: Date(timeIntervalSince1970: 1)
        )

        XCTAssertEqual(peer.id, "0123456789abcdef")
        XCTAssertTrue(peer.isVerified)
    }

    func testPrivateVotePacketMatchesPinnedTLVFixture() throws {
        let packet = PrivateMessagePacket(
            messageID: "vote-1",
            content: "rv K7M4 5"
        )
        let encoded = try XCTUnwrap(packet.encode())
        XCTAssertEqual(
            encoded.map { String(format: "%02x", $0) }.joined(),
            "0006766f74652d3101097276204b374d342035"
        )

        let decoded = try XCTUnwrap(PrivateMessagePacket.decode(from: encoded))
        XCTAssertEqual(decoded.messageID, "vote-1")
        XCTAssertEqual(decoded.content, "rv K7M4 5")
    }
}
