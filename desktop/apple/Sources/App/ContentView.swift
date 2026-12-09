import SwiftUI

/// The selected server's web interface, or the server list when none is chosen.
struct ContentView: View {
    @EnvironmentObject private var store: ServerStore
    @State private var showingServers = false

    var body: some View {
        Group {
            if let server = store.selected {
                BrowserView(server: server)
                    .id(server.id)
                    .navigationTitle(server.name)
            } else {
                ServerListView()
                    .navigationTitle("ROMarr")
            }
        }
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .toolbar {
            if store.selected != nil {
                ToolbarItem(placement: .primaryAction) {
                    Button {
                        showingServers = true
                    } label: {
                        Label("Servers", systemImage: "server.rack")
                    }
                    .accessibilityHint("Switch, add or remove ROMarr servers")
                }
            }
        }
        .sheet(isPresented: $showingServers) {
            NavigationStack {
                ServerListView { showingServers = false }
                    .navigationTitle("Servers")
                    .toolbar {
                        ToolbarItem(placement: .cancellationAction) {
                            Button("Done") { showingServers = false }
                        }
                    }
            }
            #if os(macOS)
            .frame(minWidth: 420, minHeight: 420)
            #endif
        }
    }
}
