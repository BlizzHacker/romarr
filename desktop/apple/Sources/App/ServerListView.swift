import SwiftUI

/// Switch between Standalone (This Device) and saved remote ROMarr servers.
struct ServerListView: View {
    @EnvironmentObject private var store: ServerStore
    @EnvironmentObject private var localServer: LocalServerManager
    var onPick: () -> Void = {}

    @State private var name = ""
    @State private var address = ""
    @State private var problem: String?

    var body: some View {
        Form {
            Section {
                Button {
                    store.select(nil)
                    localServer.startIfNeeded()
                    onPick()
                } label: {
                    HStack {
                        VStack(alignment: .leading) {
                            Text("This Device (Standalone)")
                                .fontWeight(.semibold)
                            switch localServer.state {
                            case .running(let url):
                                Text("Local server running · \(url.absoluteString)")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            case .starting, .idle:
                                Text("Starting embedded ROMarr engine…")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            case .failed(let msg):
                                Text(msg)
                                    .font(.caption)
                                    .foregroundStyle(.red)
                            }
                        }
                        Spacer()
                        if store.selected == nil {
                            Image(systemName: "checkmark").accessibilityLabel("Active")
                        }
                    }
                }
            } header: {
                Text("Standalone (Full Local Server)")
            } footer: {
                #if os(iOS)
                Text("Manage your local library on this device. ROM Hub, plugins and media downloads are not available in standalone mode.")
                #else
                Text("Runs the full ROMarr server, ROM Hub, plugins, and downloaders directly on this device with local storage.")
                #endif
            }

            if !store.profiles.isEmpty {
                Section("Remote servers (Lite Controller)") {
                    ForEach(store.profiles) { profile in
                        Button {
                            store.select(profile)
                            onPick()
                        } label: {
                            HStack {
                                VStack(alignment: .leading) {
                                    Text(profile.name)
                                    Text(profile.origin.absoluteString)
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                }
                                Spacer()
                                if store.selected?.id == profile.id {
                                    Image(systemName: "checkmark").accessibilityLabel("Connected")
                                }
                            }
                        }
                        .contextMenu {
                            Button("Remove", role: .destructive) { store.remove(profile) }
                        }
                    }
                    .onDelete { offsets in
                        offsets.map { store.profiles[$0] }.forEach(store.remove)
                    }
                }
            }
            Section {
                TextField("Name (optional)", text: $name)
                TextField("https://romarr.example.com", text: $address)
                    .autocorrectionDisabled()
                    #if os(iOS)
                    .textInputAutocapitalization(.never)
                    .keyboardType(.URL)
                    #endif
                    .onSubmit(add)
                if let problem {
                    Text(problem).font(.callout).foregroundStyle(.red)
                }
                Button("Add and connect", action: add)
                    .disabled(address.trimmingCharacters(in: .whitespaces).isEmpty)
            } header: {
                Text("Add a remote server")
            } footer: {
                Text("Connect to an existing ROMarr server over HTTPS as a remote controller, or switch back to Standalone anytime.")
            }
        }
        #if os(macOS)
        .formStyle(.grouped)
        #endif
    }

    private func add() {
        do {
            try store.add(name: name, address: address)
            name = ""
            address = ""
            problem = nil
            onPick()
        } catch {
            problem = error.localizedDescription
        }
    }
}
