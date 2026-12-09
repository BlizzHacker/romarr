import Combine
import SwiftUI
import WebKit

/// Per-server browsing state: the navigation policy, the sign-in question, and load errors.
@MainActor
final class BrowserModel: ObservableObject {
    let server: URL
    @Published var policy: NavigationPolicy
    @Published var pendingSignIn: URL?
    @Published var problem: String?
    @Published var loading = false
    weak var webView: WKWebView?

    init(server: URL) {
        self.server = server
        policy = NavigationPolicy(server: server)
    }

    /// The person allowed this sign-in page: let its authority load in the app and open it.
    func approvePendingSignIn() {
        guard let url = pendingSignIn, let authority = ServerAddress.authority(of: url) else { return }
        policy.approve(authority)
        pendingSignIn = nil
        webView?.load(URLRequest(url: url))
    }

    func openPendingSignInExternally() {
        if let url = pendingSignIn { ExternalOpener.open(url) }
        pendingSignIn = nil
    }

    func reload() {
        problem = nil
        if let webView, webView.url != nil { webView.reload() } else { webView?.load(URLRequest(url: server)) }
    }
}

/// One server's web interface with a reload control, a load indicator and the sign-in question.
struct BrowserView: View {
    let server: ServerProfile
    @StateObject private var model: BrowserModel

    init(server: ServerProfile) {
        self.server = server
        _model = StateObject(wrappedValue: BrowserModel(server: server.origin))
    }

    var body: some View {
        WebView(model: model)
            .ignoresSafeArea(.container, edges: .bottom)
            .overlay(alignment: .top) {
                if model.loading { ProgressView().padding(8) }
            }
            .overlay(alignment: .bottom) {
                if let problem = model.problem {
                    VStack(spacing: 8) {
                        Text(problem).multilineTextAlignment(.center)
                        Button("Try again", action: model.reload)
                    }
                    .padding()
                    .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 12))
                    .padding()
                }
            }
            .toolbar {
                ToolbarItem(placement: .automatic) {
                    Button(action: model.reload) { Label("Reload", systemImage: "arrow.clockwise") }
                }
            }
            .confirmationDialog(
                "Allow sign-in page?",
                isPresented: Binding(get: { model.pendingSignIn != nil }, set: { if !$0 { model.pendingSignIn = nil } }),
                titleVisibility: .visible
            ) {
                Button("Allow in ROMarr", action: model.approvePendingSignIn)
                Button("Open in browser", action: model.openPendingSignInExternally)
                Button("Cancel", role: .cancel) { model.pendingSignIn = nil }
            } message: {
                Text("\(server.origin.host ?? "Your server") wants to open \(model.pendingSignIn.flatMap(ServerAddress.authority) ?? "another site"). Allow it only if this is your sign-in provider. The choice lasts until you switch servers.")
            }
    }
}
