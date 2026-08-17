import SwiftUI
import ResolveVoteVoterCore

@main
struct ResolveVoteVoterApp: App {
    @Environment(\.scenePhase) private var scenePhase
    @StateObject private var model = VoterAppModel()

    var body: some Scene {
        WindowGroup {
            RootView(model: model)
                .onChange(of: scenePhase) { phase in
                    switch phase {
                    case .active:
                        model.startIfReady()
                    case .background:
                        model.store.stop()
                    case .inactive:
                        break
                    @unknown default:
                        break
                    }
                }
        }
    }
}

@MainActor
final class VoterAppModel: ObservableObject {
    let store: VoterSessionStore
    private let adapter: ResolveVoteMeshAdapter

    init(defaults: UserDefaults = .standard) {
        let initialName = defaults.string(forKey: VoterSessionStore.displayNameKey)
            ?? "ResolveVoter"
        adapter = ResolveVoteMeshAdapter(nickname: initialName)
        store = VoterSessionStore(transport: adapter, defaults: defaults)
    }

    func startIfReady() {
        guard !store.displayName.isEmpty else { return }
        store.start()
    }
}

private struct RootView: View {
    let model: VoterAppModel
    @ObservedObject private var store: VoterSessionStore

    init(model: VoterAppModel) {
        self.model = model
        _store = ObservedObject(wrappedValue: model.store)
    }

    var body: some View {
        if store.displayName.isEmpty {
            OnboardingView(store: store) {
                model.startIfReady()
            }
        } else {
            VotingView(store: store)
                .onAppear { model.startIfReady() }
        }
    }
}
