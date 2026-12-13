import Combine
import Foundation

/// Owns the embedded, process-scoped ROMarr loopback server on iPhone, iPad, and Mac.
@MainActor
final class LocalServerManager: ObservableObject {
    enum State: Equatable {
        case idle
        case starting
        case running(URL)
        case failed(String)
    }

    @Published private(set) var state: State = .idle

    var localProfile: ServerProfile? {
        guard case .running(let url) = state else { return nil }
        return ServerProfile(name: "This Device (Standalone)", origin: url)
    }

    func startIfNeeded() {
        switch state {
        case .starting, .running:
            return
        case .idle, .failed:
            break
        }
        state = .starting

        let dataDir = Self.defaultDataDirectory()
        let bundlePath = Bundle.main.resourcePath ?? Bundle.main.bundlePath

        DispatchQueue.global(qos: .userInitiated).async {
            do {
                try FileManager.default.createDirectory(atPath: dataDir, withIntermediateDirectories: true)
                var bridgeError: NSError?
                let urlString = ROMarrPythonBridge.startStandalone(
                    withDataDir: dataDir,
                    bundlePath: bundlePath,
                    error: &bridgeError
                )
                if let urlString, let url = URL(string: urlString) {
                    Task { @MainActor in
                        self.state = .running(url)
                    }
                } else {
                    let message = bridgeError?.localizedDescription ?? "Standalone ROMarr engine could not start."
                    Task { @MainActor in
                        self.state = .failed(message)
                    }
                }
            } catch {
                let message = error.localizedDescription
                Task { @MainActor in
                    self.state = .failed(message)
                }
            }
        }
    }

    private static func defaultDataDirectory() -> String {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        return base.appendingPathComponent("ROMarr", isDirectory: true).path
    }
}
