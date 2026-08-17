import SwiftUI
import ResolveVoteVoterCore

struct VotingView: View {
    @ObservedObject var store: VoterSessionStore

    @State private var showSettings = false
    @State private var showHostPicker = false
    @State private var autoSelectTask: Task<Void, Never>?

    var body: some View {
        NavigationStack {
            ZStack {
                LinearGradient(
                    colors: [Color.indigo.opacity(0.18), Color.clear],
                    startPoint: .top,
                    endPoint: .center
                )
                .ignoresSafeArea()

                VStack(spacing: 24) {
                    hostCard
                    Spacer(minLength: 10)
                    pollTitle
                    starButtons
                    feedback
                    Spacer()
                    foregroundReminder
                }
                .padding(20)
            }
            .navigationTitle("ResolveVote")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        showSettings = true
                    } label: {
                        Image(systemName: "gearshape")
                    }
                    .accessibilityLabel("Settings")
                }
            }
            .sheet(isPresented: $showSettings) {
                SettingsView(store: store)
            }
            .sheet(isPresented: $showHostPicker) {
                HostPickerView(store: store, isPresented: $showHostPicker)
            }
            .onChange(of: store.hostCandidates) { candidates in
                scheduleAutomaticSelection()
                if candidates.count > 1 {
                    showHostPicker = true
                }
            }
            .onChange(of: store.nearbyPeers) { _ in
                scheduleAutomaticSelection()
            }
            .onDisappear {
                autoSelectTask?.cancel()
            }
        }
    }

    private var hostCard: some View {
        HStack(spacing: 12) {
            Circle()
                .fill(connectionColor)
                .frame(width: 11, height: 11)
            VStack(alignment: .leading, spacing: 2) {
                Text(store.selectedHost?.nickname ?? "Finding ResolveVote…")
                    .font(.headline)
                Text(hostDetail)
                    .font(.caption.monospaced())
                    .foregroundStyle(.secondary)
            }
            Spacer()
            if store.selectedHost == nil && !store.hostCandidates.isEmpty {
                Button("Choose") { showHostPicker = true }
                    .buttonStyle(.bordered)
            }
        }
        .padding(16)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 18))
    }

    @ViewBuilder
    private var pollTitle: some View {
        switch store.displayedPoll {
        case .waiting:
            VStack(spacing: 8) {
                Image(systemName: "hourglass")
                    .font(.title)
                Text("Waiting for the next clip")
                    .font(.title2.bold())
                Text(waitingDetail)
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
            }
        case .open(_, let clip):
            VStack(spacing: 8) {
                Text("Now voting")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(.secondary)
                    .textCase(.uppercase)
                Text(clip)
                    .font(.title2.bold())
                    .lineLimit(2)
                    .multilineTextAlignment(.center)
                    .accessibilityLabel("Current clip: \(clip)")
                if let selected = store.selectedVote {
                    Text("Your current vote: \(selected) star\(selected == 1 ? "" : "s")")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    private var starButtons: some View {
        HStack(spacing: 7) {
            ForEach(1...5, id: \.self) { rating in
                Button {
                    store.castVote(rating)
                } label: {
                    VStack(spacing: 6) {
                        Image(systemName: store.selectedVote == rating ? "star.fill" : "star")
                            .font(.system(size: 27, weight: .semibold))
                        Text("\(rating)")
                            .font(.caption.bold())
                    }
                    .frame(maxWidth: .infinity, minHeight: 68)
                    .foregroundStyle(store.selectedVote == rating ? .black : .primary)
                    .background(
                        store.selectedVote == rating ? Color.yellow : Color.secondary.opacity(0.12),
                        in: RoundedRectangle(cornerRadius: 14)
                    )
                }
                .buttonStyle(.plain)
                .disabled(!store.isVotingEnabled)
                .opacity(store.isVotingEnabled || store.selectedVote == rating ? 1 : 0.55)
                .accessibilityLabel("Vote \(rating) stars")
            }
        }
    }

    @ViewBuilder
    private var feedback: some View {
        switch store.feedback {
        case .idle:
            EmptyView()
        case .sending(let rating):
            Label("Sending \(rating)★…", systemImage: "arrow.up.circle")
                .foregroundStyle(.secondary)
        case .recorded(let rating):
            Label("Recorded \(rating)★", systemImage: "checkmark.circle.fill")
                .foregroundStyle(.green)
        case .updated(let rating):
            Label("Updated to \(rating)★", systemImage: "checkmark.circle.fill")
                .foregroundStyle(.green)
        case .retry(let rating):
            VStack(spacing: 8) {
                Text("No confirmation for \(rating)★ yet.")
                    .foregroundStyle(.orange)
                Button("Retry vote") { store.retryPendingVote() }
                    .buttonStyle(.borderedProminent)
                    .disabled(
                        store.radioState != .poweredOn
                            || store.selectedHost?.isConnected != true
                    )
            }
        case .error(let message):
            Label(message, systemImage: "exclamationmark.triangle.fill")
                .font(.footnote)
                .foregroundStyle(.orange)
                .multilineTextAlignment(.center)
        }
    }

    private var foregroundReminder: some View {
        Label("Keep ResolveVote visible while voting", systemImage: "iphone")
            .font(.footnote)
            .foregroundStyle(.secondary)
    }

    private var connectionColor: Color {
        if store.radioState != .poweredOn { return .orange }
        return store.selectedHost?.isConnected == true ? .green : .secondary
    }

    private var hostDetail: String {
        if let host = store.selectedHost {
            return "#\(host.shortPeerID) · \(host.isConnected ? "connected" : "searching")"
        }
        switch store.radioState {
        case .unauthorized: return "Bluetooth permission denied"
        case .poweredOff: return "Bluetooth is off"
        case .unsupported: return "Bluetooth unavailable"
        default: return "nearby BLE mesh"
        }
    }

    private var waitingDetail: String {
        if store.selectedHost == nil { return "Looking for a signed ResolveVote host announcement." }
        if store.selectedHost?.isConnected != true { return "Searching for the selected host identity." }
        return "Connected. The host will open voting when a clip is selected."
    }

    private func scheduleAutomaticSelection() {
        autoSelectTask?.cancel()
        autoSelectTask = Task {
            try? await Task.sleep(for: .milliseconds(750))
            guard !Task.isCancelled else { return }
            store.selectAutomaticallyIfUnambiguous()
        }
    }
}
