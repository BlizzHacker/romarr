import SwiftUI

/// Runs Standalone ROMarr on this device by default, or connects to a chosen remote ROMarr server.
struct ContentView: View {
    @EnvironmentObject private var store: ServerStore
    @EnvironmentObject private var localServer: LocalServerManager
    @State private var showingServers = false

    private var activeServer: ServerProfile? {
        store.selected ?? localServer.localProfile
    }

    var body: some View {
        Group {
            if let server = activeServer {
                BrowserView(server: server)
                    .id(server.id)
                    .navigationTitle(server.name)
            } else {
                switch localServer.state {
                case .idle, .starting:
                    VStack(spacing: 14) {
                        ProgressView()
                            .controlSize(.large)
                        Text("Starting Standalone ROMarr…")
                            .font(.headline)
                        Text("Launching your local ROMarr server, ROM Hub, and downloaders on this device.")
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                            .multilineTextAlignment(.center)
                            .padding(.horizontal)
                        Button("Connect to a Remote Server Instead") {
                            showingServers = true
                        }
                        .buttonStyle(.bordered)
                    }
                    .navigationTitle("ROMarr")
                case .failed(let message):
                    VStack(spacing: 14) {
                        Image(systemName: "exclamationmark.triangle")
                            .font(.largeTitle)
                            .foregroundStyle(.orange)
                        Text("Standalone Engine Unavailable")
                            .font(.headline)
                        Text(message)
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                            .multilineTextAlignment(.center)
                            .padding(.horizontal)
                        HStack {
                            Button("Retry Standalone") {
                                localServer.startIfNeeded()
                            }
                            .buttonStyle(.borderedProminent)
                            Button("Use Remote Server") {
                                showingServers = true
                            }
                            .buttonStyle(.bordered)
                        }
                    }
                    .navigationTitle("ROMarr")
                case .running:
                    ServerListView()
                        .navigationTitle("ROMarr")
                }
            }
        }
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button {
                    showingServers = true
                } label: {
                    Label("Servers", systemImage: "server.rack")
                }
                .accessibilityHint("Switch between Standalone (This Device) and remote ROMarr servers")
            }
        }
        .sheet(isPresented: $showingServers) {
            NavigationStack {
                ServerListView { showingServers = false }
                    .navigationTitle("Standalone & Remote")
                    .toolbar {
                        ToolbarItem(placement: .cancellationAction) {
                            Button("Done") { showingServers = false }
                        }
                    }
            }
            #if os(macOS)
            .frame(minWidth: 420, minHeight: 460)
            #endif
        }
    }
}
