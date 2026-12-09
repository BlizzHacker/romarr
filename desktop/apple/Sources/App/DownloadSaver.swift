import WebKit
#if os(iOS)
import UIKit
#else
import AppKit
#endif

/// Saves files the server sends as downloads (backups, exports).
///
/// On the Mac a save panel asks where to put it. On iPhone and iPad the file lands in a
/// private temporary folder, then the share sheet offers "Save to Files" and the rest.
@MainActor
final class DownloadSaver: NSObject, WKDownloadDelegate {
    weak var webView: WKWebView?
    var onProblem: (String) -> Void = { _ in }
    private var destinations: [ObjectIdentifier: URL] = [:]

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String) async -> URL? {
        let name = DownloadName.safe(suggestedFilename)
        #if os(iOS)
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        } catch {
            onProblem("Could not prepare the download: \(error.localizedDescription)")
            return nil
        }
        let target = folder.appendingPathComponent(name)
        #else
        let panel = NSSavePanel()
        panel.nameFieldStringValue = name
        panel.canCreateDirectories = true
        let answer: NSApplication.ModalResponse
        if let window = webView?.window { answer = await panel.beginSheetModal(for: window) } else { answer = panel.runModal() }
        guard answer == .OK, let target = panel.url else { return nil }
        // The panel already asked about replacing; WebKit refuses a destination that exists.
        try? FileManager.default.removeItem(at: target)
        #endif
        destinations[ObjectIdentifier(download)] = target
        return target
    }

    func downloadDidFinish(_ download: WKDownload) {
        guard let file = destinations.removeValue(forKey: ObjectIdentifier(download)) else { return }
        #if os(iOS)
        guard let view = webView, let presenter = NativeDialog.presenter(for: view) else { return }
        let share = UIActivityViewController(activityItems: [file], applicationActivities: nil)
        share.popoverPresentationController?.sourceView = view
        share.popoverPresentationController?.sourceRect = CGRect(x: view.bounds.midX, y: view.bounds.midY, width: 1, height: 1)
        presenter.present(share, animated: true)
        #else
        NSWorkspace.shared.activateFileViewerSelecting([file])
        #endif
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        if let file = destinations.removeValue(forKey: ObjectIdentifier(download)) {
            try? FileManager.default.removeItem(at: file)
        }
        onProblem("The download failed: \(error.localizedDescription)")
    }
}
