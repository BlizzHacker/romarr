import Foundation

/// What the web view should do with one navigation request.
enum NavigationDecision: Equatable {
    /// Load it inside ROMarr.
    case allow
    /// A page outside the server wants the whole window, usually a sign-in provider.
    /// Ask before letting that authority load inside ROMarr.
    case askSignIn(authority: String)
    /// Hand it to the system (browser, mail, phone).
    case openExternally
    /// Drop it silently.
    case cancel
}

/// Decides where each navigation goes, so the app only ever shows the chosen
/// server and sign-in pages the person approved for this server selection.
struct NavigationPolicy {
    let serverAuthority: String
    let loopbackAuthority: String?
    private(set) var approvedAuthorities: Set<String> = []

    init(server: URL) {
        serverAuthority = ServerAddress.authority(of: server) ?? ""
        loopbackAuthority = ServerAddress.loopbackAuthority(of: server)
    }

    /// Lets one sign-in authority load inside ROMarr until the server changes.
    mutating func approve(_ authority: String) {
        approvedAuthorities.insert(authority.lowercased())
    }

    func decide(_ url: URL, isMainFrame: Bool, userInitiated: Bool) -> NavigationDecision {
        let scheme = url.scheme?.lowercased() ?? ""
        switch scheme {
        case "about", "blob":
            return .allow
        case "data":
            return isMainFrame ? .cancel : .allow
        case "http":
            if let local = loopbackAuthority,
               let target = ServerAddress.loopbackAuthority(of: url),
               local == target {
                return .allow
            }
            return userInitiated ? .openExternally : .cancel
        case "https":
            guard let authority = ServerAddress.authority(of: url) else { return .cancel }
            if authority == serverAuthority || approvedAuthorities.contains(authority) { return .allow }
            if !isMainFrame { return .allow }
            return .askSignIn(authority: authority)
        default:
            // Every other scheme never loads inside the app.
            return userInitiated ? .openExternally : .cancel
        }
    }
}
