import SwiftUI

/// Native ROMarr shell for iPhone, iPad and Mac: it shows a ROMarr server the person runs themselves.
@main
struct ROMarrApp: App {
    @StateObject private var store = ServerStore()

    var body: some Scene {
        WindowGroup {
            NavigationStack {
                ContentView()
            }
            .environmentObject(store)
        }
    }
}
