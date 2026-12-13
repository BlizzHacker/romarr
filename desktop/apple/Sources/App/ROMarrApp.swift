import SwiftUI

/// Native ROMarr app for iPhone, iPad and Mac: runs 100% standalone on-device or connects to a remote ROMarr server.
@main
struct ROMarrApp: App {
    @StateObject private var store = ServerStore()
    @StateObject private var localServer = LocalServerManager()

    var body: some Scene {
        WindowGroup {
            NavigationStack {
                ContentView()
            }
            .environmentObject(store)
            .environmentObject(localServer)
            .task {
                localServer.startIfNeeded()
            }
        }
    }
}
