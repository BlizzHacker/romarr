import SwiftUI

/// Saved ROMarr servers: pick one, add one, or remove one.
struct ServerListView: View {
    @EnvironmentObject private var store: ServerStore
    var onPick: () -> Void = {}

    @State private var name = ""
    @State private var address = ""
    @State private var problem: String?

    var body: some View {
        Form {
            if !store.profiles.isEmpty {
                Section("Saved servers") {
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
                Text("Add a server")
            } footer: {
                Text("ROMarr runs on your own server. Enter its HTTPS address; the server needs a trusted certificate. You sign in on the server's own page, and this app never stores your password.")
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
