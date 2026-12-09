import SwiftUI
import WebKit
#if os(iOS)
import UIKit
#else
import AppKit
#endif

/// Hands a URL to the system browser, mail or phone app.
enum ExternalOpener {
    @MainActor
    static func open(_ url: URL) {
        #if os(iOS)
        UIApplication.shared.open(url)
        #else
        NSWorkspace.shared.open(url)
        #endif
    }
}

/// WKWebView bridge that routes every navigation through `NavigationPolicy`.
struct WebView {
    @ObservedObject var model: BrowserModel

    func makeCoordinator() -> Coordinator { Coordinator(model: model) }

    @MainActor
    private func makeWebView(context: Context) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .default()
        let view = WKWebView(frame: .zero, configuration: configuration)
        view.navigationDelegate = context.coordinator
        view.uiDelegate = context.coordinator
        view.allowsBackForwardNavigationGestures = true
        model.webView = view
        view.load(URLRequest(url: model.server))
        return view
    }

    @MainActor
    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate {
        let model: BrowserModel

        init(model: BrowserModel) { self.model = model }

        // The async form avoids a near-miss on the completion handler's concurrency attributes,
        // which would leave the method unbound and every navigation unchecked.
        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction) async -> WKNavigationActionPolicy {
            guard let url = navigationAction.request.url else { return .cancel }
            let mainFrame = navigationAction.targetFrame?.isMainFrame ?? true
            let userInitiated = navigationAction.navigationType == .linkActivated
            switch model.policy.decide(url, isMainFrame: mainFrame, userInitiated: userInitiated) {
            case .allow:
                return .allow
            case .askSignIn:
                model.pendingSignIn = url
                return .cancel
            case .openExternally:
                ExternalOpener.open(url)
                return .cancel
            case .cancel:
                return .cancel
            }
        }

        /// Links that ask for a new window open in the system browser instead.
        func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                     for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
            if let url = action.request.url, ["https", "http", "mailto"].contains(url.scheme?.lowercased() ?? "") {
                ExternalOpener.open(url)
            }
            return nil
        }

        func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
            model.loading = true
            model.problem = nil
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            model.loading = false
        }

        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
            report(error)
        }

        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            report(error)
        }

        func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
            webView.reload()
        }

        private func report(_ error: Error) {
            model.loading = false
            let failure = error as NSError
            if failure.domain == NSURLErrorDomain && failure.code == NSURLErrorCancelled { return }
            if failure.domain == "WebKitErrorDomain" && failure.code == 102 { return } // frame load interrupted by policy
            switch failure.code {
            case NSURLErrorServerCertificateUntrusted, NSURLErrorServerCertificateHasBadDate,
                 NSURLErrorServerCertificateHasUnknownRoot, NSURLErrorServerCertificateNotYetValid,
                 NSURLErrorSecureConnectionFailed:
                model.problem = "The server's certificate was rejected. ROMarr needs a trusted HTTPS certificate."
            default:
                model.problem = "Could not reach the server: \(failure.localizedDescription)"
            }
        }
    }
}

#if os(iOS)
extension WebView: UIViewRepresentable {
    func makeUIView(context: Context) -> WKWebView { makeWebView(context: context) }
    func updateUIView(_ view: WKWebView, context: Context) {}
}
#else
extension WebView: NSViewRepresentable {
    func makeNSView(context: Context) -> WKWebView { makeWebView(context: context) }
    func updateNSView(_ view: WKWebView, context: Context) {}
}
#endif
