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
        context.coordinator.downloads.webView = view
        view.load(URLRequest(url: model.server))
        return view
    }

    @MainActor
    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate {
        let model: BrowserModel
        let downloads = DownloadSaver()

        init(model: BrowserModel) {
            self.model = model
            super.init()
            downloads.onProblem = { [weak model] text in model?.problem = text }
        }

        /// Only ROMarr's own settings backups, exports, and support bundles may download via WKWebView.
        private func isAllowedConfigExport(_ url: URL?) -> Bool {
            guard let url, let server = model.server as URL?,
                  url.scheme?.lowercased() == server.scheme?.lowercased(),
                  url.host?.lowercased() == server.host?.lowercased(),
                  url.port == server.port else { return false }
            let path = url.path.lowercased()
            return path.hasPrefix("/api/v1/backup")
                || path.hasPrefix("/api/v1/health/support-bundle")
                || path.hasPrefix("/api/v1/export")
                || path.hasPrefix("/api/v1/frontend/export")
        }

        // The async form avoids a near-miss on the completion handler's concurrency attributes,
        // which would leave the method unbound and every navigation unchecked.
        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction) async -> WKNavigationActionPolicy {
            guard let url = navigationAction.request.url else { return .cancel }
            let mainFrame = navigationAction.targetFrame?.isMainFrame ?? true
            let userInitiated = navigationAction.navigationType == .linkActivated
            switch model.policy.decide(url, isMainFrame: mainFrame, userInitiated: userInitiated) {
            case .allow:
                // Only ROMarr backup/support-bundle exports may become downloads.
                if navigationAction.shouldPerformDownload {
                    return isAllowedConfigExport(url) ? .download : .cancel
                }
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

        /// Only ROMarr config backups and support bundles are saved as files; media downloads are blocked.
        func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse) async -> WKNavigationResponsePolicy {
            if !navigationResponse.canShowMIMEType {
                return isAllowedConfigExport(navigationResponse.response.url) ? .download : .cancel
            }
            if let http = navigationResponse.response as? HTTPURLResponse,
               let disposition = http.value(forHTTPHeaderField: "Content-Disposition"),
               disposition.trimmingCharacters(in: .whitespaces).lowercased().hasPrefix("attachment") {
                return isAllowedConfigExport(navigationResponse.response.url) ? .download : .cancel
            }
            return .allow
        }

        func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
            download.delegate = downloads
        }

        func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
            download.delegate = downloads
        }

        // WebKit answers "cancel" to every dialog whose delegate is missing, which would
        // silently stop each ROMarr action that asks `confirm()` first.
        func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                     initiatedByFrame frame: WKFrameInfo) async {
            await NativeDialog.alert(message, title: NativeDialog.title(for: frame), from: webView)
        }

        func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                     initiatedByFrame frame: WKFrameInfo) async -> Bool {
            await NativeDialog.confirm(message, title: NativeDialog.title(for: frame), from: webView)
        }

        func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String,
                     defaultText: String?, initiatedByFrame frame: WKFrameInfo) async -> String? {
            await NativeDialog.prompt(prompt, defaultText: defaultText, title: NativeDialog.title(for: frame), from: webView)
        }

        #if os(macOS)
        /// `<input type=file>` on the Mac (backup restore, screenshots). iOS shows its own picker.
        func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                     initiatedByFrame frame: WKFrameInfo) async -> [URL]? {
            let panel = NSOpenPanel()
            panel.canChooseFiles = true
            panel.canChooseDirectories = parameters.allowsDirectories
            panel.allowsMultipleSelection = parameters.allowsMultipleSelection
            let answer: NSApplication.ModalResponse
            if let window = webView.window { answer = await panel.beginSheetModal(for: window) } else { answer = panel.runModal() }
            return answer == .OK ? panel.urls : nil
        }
        #endif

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
