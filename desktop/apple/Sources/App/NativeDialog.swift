import WebKit
#if os(iOS)
import UIKit
#else
import AppKit
#endif

/// Native answers to the web page's `alert()`, `confirm()` and `prompt()`.
///
/// WebKit treats an unimplemented dialog delegate as "cancel", which would make every
/// ROMarr action guarded by `confirm()` silently do nothing.
@MainActor
enum NativeDialog {
    static func alert(_ message: String, title: String, from view: WKWebView) async {
        #if os(iOS)
        guard let presenter = presenter(for: view) else { return }
        await withCheckedContinuation { (done: CheckedContinuation<Void, Never>) in
            let sheet = UIAlertController(title: title, message: message, preferredStyle: .alert)
            sheet.addAction(UIAlertAction(title: "OK", style: .default) { _ in done.resume() })
            presenter.present(sheet, animated: true)
        }
        #else
        let sheet = panel(title: title, message: message, buttons: ["OK"])
        _ = await run(sheet, on: view)
        #endif
    }

    static func confirm(_ message: String, title: String, from view: WKWebView) async -> Bool {
        #if os(iOS)
        guard let presenter = presenter(for: view) else { return false }
        return await withCheckedContinuation { (done: CheckedContinuation<Bool, Never>) in
            let sheet = UIAlertController(title: title, message: message, preferredStyle: .alert)
            sheet.addAction(UIAlertAction(title: "Cancel", style: .cancel) { _ in done.resume(returning: false) })
            sheet.addAction(UIAlertAction(title: "OK", style: .default) { _ in done.resume(returning: true) })
            presenter.present(sheet, animated: true)
        }
        #else
        let sheet = panel(title: title, message: message, buttons: ["OK", "Cancel"])
        return await run(sheet, on: view) == .alertFirstButtonReturn
        #endif
    }

    static func prompt(_ message: String, defaultText: String?, title: String, from view: WKWebView) async -> String? {
        #if os(iOS)
        guard let presenter = presenter(for: view) else { return nil }
        return await withCheckedContinuation { (done: CheckedContinuation<String?, Never>) in
            let sheet = UIAlertController(title: title, message: message, preferredStyle: .alert)
            sheet.addTextField { $0.text = defaultText }
            sheet.addAction(UIAlertAction(title: "Cancel", style: .cancel) { _ in done.resume(returning: nil) })
            sheet.addAction(UIAlertAction(title: "OK", style: .default) { [weak sheet] _ in
                done.resume(returning: sheet?.textFields?.first?.text ?? "")
            })
            presenter.present(sheet, animated: true)
        }
        #else
        let sheet = panel(title: title, message: message, buttons: ["OK", "Cancel"])
        let field = NSTextField(string: defaultText ?? "")
        field.frame = NSRect(x: 0, y: 0, width: 280, height: 24)
        sheet.accessoryView = field
        sheet.window.initialFirstResponder = field
        return await run(sheet, on: view) == .alertFirstButtonReturn ? field.stringValue : nil
        #endif
    }

    /// The page's host, so a dialog always says which server is asking.
    static func title(for frame: WKFrameInfo) -> String {
        frame.securityOrigin.host.isEmpty ? "ROMarr" : frame.securityOrigin.host
    }

    #if os(iOS)
    /// The front-most view controller of the web view's window.
    static func presenter(for view: UIView) -> UIViewController? {
        var top = view.window?.rootViewController
        while let next = top?.presentedViewController { top = next }
        return top
    }
    #else
    private static func panel(title: String, message: String, buttons: [String]) -> NSAlert {
        let sheet = NSAlert()
        sheet.messageText = title
        sheet.informativeText = message
        buttons.forEach { sheet.addButton(withTitle: $0) }
        return sheet
    }

    private static func run(_ sheet: NSAlert, on view: NSView) async -> NSApplication.ModalResponse {
        if let window = view.window { return await sheet.beginSheetModal(for: window) }
        return sheet.runModal()
    }
    #endif
}
