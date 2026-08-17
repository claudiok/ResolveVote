import SwiftUI
import ResolveVoteVoterCore

struct HostPickerView: View {
    @ObservedObject var store: VoterSessionStore
    @Binding var isPresented: Bool

    var body: some View {
        NavigationStack {
            List {
                if !store.hostCandidates.isEmpty {
                    Section("ResolveVote hosts") {
                        ForEach(store.hostCandidates) { host in
                            Button {
                                store.selectHost(host)
                                isPresented = false
                            } label: {
                                peerLabel(
                                    name: host.nickname,
                                    id: host.shortPeerID,
                                    connected: host.isConnected
                                )
                            }
                        }
                    }
                }

                Section {
                    ForEach(store.nearbyPeers) { peer in
                        Button {
                            store.selectPeerManually(peer)
                            isPresented = false
                        } label: {
                            peerLabel(
                                name: peer.nickname,
                                id: String(peer.id.suffix(8)).uppercased(),
                                connected: peer.hasAuthenticatedAnnounce
                            )
                        }
                    }
                } header: {
                    Text("All nearby peers")
                } footer: {
                    Text("Use this list when the host has an arbitrary custom name. Only choose a ResolveVote host you recognize.")
                }
            }
            .overlay {
                if store.nearbyPeers.isEmpty {
                    VStack(spacing: 10) {
                        Image(systemName: "antenna.radiowaves.left.and.right")
                            .font(.largeTitle)
                        Text("No peers nearby").font(.headline)
                        Text("Keep the app open and move closer to the ResolveVote Mac.")
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                            .multilineTextAlignment(.center)
                    }
                    .padding()
                }
            }
            .navigationTitle("Choose Host")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Close") { isPresented = false }
                }
            }
        }
    }

    private func peerLabel(name: String, id: String, connected: Bool) -> some View {
        HStack {
            VStack(alignment: .leading) {
                Text(name).foregroundStyle(.primary)
                Text("#\(id)")
                    .font(.caption.monospaced())
                    .foregroundStyle(.secondary)
            }
            Spacer()
            Circle()
                .fill(connected ? .green : .secondary)
                .frame(width: 9, height: 9)
        }
    }
}
