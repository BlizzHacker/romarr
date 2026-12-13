import Foundation

/// Why typed text is not a usable ROMarr server address.
enum ServerAddressError: Error, Equatable, LocalizedError {
    case empty
    case notHTTPS
    case noHost
    case hasCredentials
    case notAnOrigin
    case badPort

    var errorDescription: String? {
        switch self {
        case .empty: return "Enter your ROMarr server address."
        case .notHTTPS: return "ROMarr connects over HTTPS only. Use an https:// address with a trusted certificate."
        case .noHost: return "The address needs a host name, such as romarr.example.com."
        case .hasCredentials: return "Leave the user name and password out of the address. Sign in on the server page instead."
        case .notAnOrigin: return "Enter only the server origin, such as https://romarr.example.com:8686, without a path, query or fragment."
        case .badPort: return "The port must be between 1 and 65535."
        }
    }
}

/// Turns typed text into the canonical HTTPS origin of a ROMarr server.
///
/// Mirrors the Android app's `profileOrigin` rule: HTTPS only, no user info,
/// no path beyond `/`, no query or fragment, and a port from 1 to 65535.
/// A bare host such as `romarr.example.com` is read as `https://romarr.example.com`.
enum ServerAddress {
    static func origin(from text: String) throws -> URL {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { throw ServerAddressError.empty }
        let candidate = trimmed.contains("://") ? trimmed : "https://" + trimmed
        guard let parts = URLComponents(string: candidate) else { throw ServerAddressError.notAnOrigin }
        guard parts.scheme?.lowercased() == "https" else { throw ServerAddressError.notHTTPS }
        guard parts.user == nil, parts.password == nil else { throw ServerAddressError.hasCredentials }
        guard let host = parts.host?.lowercased(), !host.isEmpty else { throw ServerAddressError.noHost }
        guard parts.query == nil, parts.fragment == nil, parts.path.isEmpty || parts.path == "/" else {
            throw ServerAddressError.notAnOrigin
        }
        var origin = URLComponents()
        origin.scheme = "https"
        origin.host = host
        if let port = parts.port {
            guard (1...65535).contains(port) else { throw ServerAddressError.badPort }
            if port != 443 { origin.port = port }
        }
        guard let url = origin.url else { throw ServerAddressError.notAnOrigin }
        return url
    }

    /// `host[:port]` with the default HTTPS port left out; nil for anything that is not HTTPS.
    static func authority(of url: URL) -> String? {
        guard url.scheme?.lowercased() == "https", let host = url.host?.lowercased(), !host.isEmpty else { return nil }
        if let port = url.port, port != 443 { return "\(host):\(port)" }
        return host
    }

    /// True only for the embedded standalone loopback server (`http://127.0.0.1:<port>`).
    static func isLoopback(_ url: URL) -> Bool {
        guard url.scheme?.lowercased() == "http",
              url.host?.lowercased() == "127.0.0.1",
              let port = url.port, (1...65535).contains(port) else {
            return false
        }
        return true
    }

    /// `127.0.0.1:<port>` for the local loopback server, else nil.
    static func loopbackAuthority(of url: URL) -> String? {
        guard isLoopback(url), let port = url.port else { return nil }
        return "127.0.0.1:\(port)"
    }
}
