import SwiftUI
import ResolveVoteVoterCore

struct OnboardingView: View {
    @ObservedObject var store: VoterSessionStore
    let completed: () -> Void

    @State private var proposedName = ""
    @State private var showValidation = false

    var body: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: 24) {
                Spacer()
                Image(systemName: "star.bubble.fill")
                    .font(.system(size: 64))
                    .foregroundStyle(.yellow)

                Text("Welcome to ResolveVote")
                    .font(.largeTitle.bold())

                Text("Choose the name other voters will see. It is visible to nearby Bitchat peers and is saved with your vote in the clip’s Resolve metadata.")
                    .foregroundStyle(.secondary)

                TextField("Display name", text: $proposedName)
                    .textInputAutocapitalization(.words)
                    .autocorrectionDisabled()
                    .textFieldStyle(.roundedBorder)
                    .submitLabel(.continue)
                    .onSubmit(save)

                if showValidation {
                    Text("Enter a display name.")
                        .font(.footnote)
                        .foregroundStyle(.red)
                }

                Button(action: save) {
                    Text("Continue")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)

                Text("ResolveVote uses Bluetooth only while this app is open. No account, registration, analytics, or internet connection is required.")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                Spacer()
            }
            .padding(28)
        }
    }

    private func save() {
        guard store.setDisplayName(proposedName) else {
            showValidation = true
            return
        }
        completed()
    }
}
