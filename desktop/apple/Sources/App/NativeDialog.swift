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
        let sheet = UIAlertController(title: title, message: message, preferredStyle: .alert)
        await present(sheet, from: view, cancelled: ()) { finish in
            sheet.addAction(UIAlertAction(title: "OK", style: .default) { _ in finish(()) })
        }
        #else
        let sheet = panel(title: title, message: message, buttons: ["OK"])
        _ = await run(sheet, on: view)
        #endif
    }

    static func confirm(_ message: String, title: String, from view: WKWebView) async -> Bool {
        #if os(iOS)
        let sheet = UIAlertController(title: title, message: message, preferredStyle: .alert)
        return await present(sheet, from: view, cancelled: false) { finish in
            sheet.addAction(UIAlertAction(title: "Cancel", style: .cancel) { _ in finish(false) })
            sheet.addAction(UIAlertAction(title: "OK", style: .default) { _ in finish(true) })
        }
        #else
        let sheet = panel(title: title, message: message, buttons: ["OK", "Cancel"])
        return await run(sheet, on: view) == .alertFirstButtonReturn
        #endif
    }

    static func prompt(_ message: String, defaultText: String?, title: String, from view: WKWebView) async -> String? {
        #if os(iOS)
        let sheet = UIAlertController(title: title, message: message, preferredStyle: .alert)
        sheet.addTextField { $0.text = defaultText }
        return await present(sheet, from: view, cancelled: nil as String?) { finish in
            sheet.addAction(UIAlertAction(title: "Cancel", style: .cancel) { _ in finish(nil) })
            sheet.addAction(UIAlertAction(title: "OK", style: .default) { [weak sheet] _ in
                finish(sheet?.textFields?.first?.text ?? "")
            })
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
    /// The front-most controller, provided its window and presentation are stable.
    static func presenter(for view: UIView) -> UIViewController? {
        guard let window = view.window, var top = window.rootViewController else { return nil }
        while let next = top.presentedViewController {
            guard !top.isBeingDismissed, !next.isBeingDismissed, !next.isBeingPresented else { return nil }
            top = next
        }
        guard top.viewIfLoaded?.window === window, !top.isBeingDismissed, !top.isBeingPresented else {
            return nil
        }
        return top
    }

    /// Reply once even when UIKit declines to present a dialog.
    private static func present<T>(_ sheet: UIAlertController, from view: WKWebView, cancelled: T,
                                   actions: (@escaping (T) -> Void) -> Void) async -> T {
        guard let presenter = presenter(for: view) else { return cancelled }
        return await withCheckedContinuation { continuation in
            var pending: CheckedContinuation<T, Never>? = continuation
            let finish: (T) -> Void = { value in
                guard let reply = pending else { return }
                pending = nil
                reply.resume(returning: value)
            }
            actions(finish)
            presenter.present(sheet, animated: true)
            if sheet.presentingViewController == nil {
                finish(cancelled)
            }
        }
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
