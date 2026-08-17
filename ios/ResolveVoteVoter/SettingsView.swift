import SwiftUI
import ResolveVoteVoterCore
import UIKit

struct SettingsView: View {
    @ObservedObject var store: VoterSessionStore
    @Environment(\.dismiss) private var dismiss
    @Environment(\.openURL) private var openURL

    @State private var name = ""
    @State private var showHosts = false
    @State private var validationMessage: String?

    var body: some View {
        NavigationStack {
            Form {
                Section("Identity") {
                    TextField("Display name", text: $name)
                        .textInputAutocapitalization(.words)
                        .autocorrectionDisabled()
                    if let validationMessage {
                        Text(validationMessage).foregroundStyle(.red)
                    }
                    LabeledContent("Device identity", value: store.shortIdentity)
                        .font(.footnote.monospaced())
                }

                Section("ResolveVote host") {
                    if let host = store.selectedHost {
                        LabeledContent("Selected", value: host.nickname)
                        LabeledContent("Peer ID", value: host.shortPeerID)
                            .font(.footnote.monospaced())
                    } else {
                        Text("No host selected").foregroundStyle(.secondary)
                    }
                    Button("Choose or switch host") { showHosts = true }
                    Button("Forget selected host", role: .destructive) {
                        store.forgetSelectedHost()
                    }
                    .disabled(store.selectedHost == nil)
                }

                Section("Bluetooth") {
                    LabeledContent("Status", value: store.radioState.rawValue)
                    Button("Open iOS Settings") {
                        if let url = URL(string: UIApplication.openSettingsURLString) {
                            openURL(url)
                        }
                    }
                }

                Section {
                    Text("Keep this app in the foreground during voting. Version 1 does not request Bluetooth background execution.")
                }
            }
            .navigationTitle("Settings")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") { save() }
                }
            }
            .onAppear { name = store.displayName }
            .sheet(isPresented: $showHosts) {
                HostPickerView(store: store, isPresented: $showHosts)
            }
        }
    }

    private func save() {
        guard store.setDisplayName(name) else {
            validationMessage = "Enter a display name."
            return
        }
        dismiss()
    }
}
