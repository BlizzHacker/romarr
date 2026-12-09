import WebKit
#if os(iOS)
import UIKit
#else
import AppKit
#endif

/// Saves server downloads through the platform's file UI.
@MainActor
final class DownloadSaver: NSObject, WKDownloadDelegate {
    private struct Destination {
        let folder: URL
        let stagedFile: URL
        #if os(macOS)
        let selectedFile: URL
        #endif
    }

    weak var webView: WKWebView?
    var onProblem: (String) -> Void = { _ in }
    private var destinations: [ObjectIdentifier: Destination] = [:]

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String) async -> URL? {
        let name = DownloadName.safe(suggestedFilename)
        let files = FileManager.default
        do {
            #if os(iOS)
            let folder = files.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
            try files.createDirectory(at: folder, withIntermediateDirectories: false,
                                      attributes: [.posixPermissions: 0o700])
            let destination = Destination(folder: folder, stagedFile: folder.appendingPathComponent(name))
            #else
            let panel = NSSavePanel()
            panel.nameFieldStringValue = name
            panel.canCreateDirectories = true
            let answer: NSApplication.ModalResponse
            if let window = webView?.window {
                answer = await panel.beginSheetModal(for: window)
            } else {
                answer = panel.runModal()
            }
            guard answer == .OK, let target = panel.url else { return nil }
            let folder = try files.url(for: .itemReplacementDirectory, in: .userDomainMask,
                                       appropriateFor: target, create: true)
            let destination = Destination(folder: folder, stagedFile: folder.appendingPathComponent(name),
                                          selectedFile: target)
            #endif
            destinations[ObjectIdentifier(download)] = destination
            return destination.stagedFile
        } catch {
            onProblem("Could not prepare the download: \(error.localizedDescription)")
            return nil
        }
    }

    func downloadDidFinish(_ download: WKDownload) {
        guard let destination = destinations.removeValue(forKey: ObjectIdentifier(download)) else { return }
        let files = FileManager.default
        #if os(iOS)
        guard let view = webView, let presenter = NativeDialog.presenter(for: view) else {
            try? files.removeItem(at: destination.folder)
            onProblem("Could not open the share sheet.")
            return
        }
        let share = UIActivityViewController(activityItems: [destination.stagedFile], applicationActivities: nil)
        share.completionWithItemsHandler = { _, _, _, _ in
            try? FileManager.default.removeItem(at: destination.folder)
        }
        share.popoverPresentationController?.sourceView = view
        share.popoverPresentationController?.sourceRect = CGRect(x: view.bounds.midX, y: view.bounds.midY, width: 1, height: 1)
        presenter.present(share, animated: true)
        if share.presentingViewController == nil {
            try? files.removeItem(at: destination.folder)
            onProblem("Could not open the share sheet.")
        }
        #else
        defer { try? files.removeItem(at: destination.folder) }
        let target = destination.selectedFile
        do {
            if files.fileExists(atPath: target.path) {
                _ = try files.replaceItemAt(target, withItemAt: destination.stagedFile)
            } else {
                try files.moveItem(at: destination.stagedFile, to: target)
            }
            NSWorkspace.shared.activateFileViewerSelecting([target])
        } catch {
            onProblem("Could not save the completed download: \(error.localizedDescription)")
        }
        #endif
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        if let destination = destinations.removeValue(forKey: ObjectIdentifier(download)) {
            try? FileManager.default.removeItem(at: destination.folder)
        }
        onProblem("The download failed: \(error.localizedDescription)")
    }
}
