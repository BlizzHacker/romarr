import Combine
import Foundation

/// A saved ROMarr server: the name a person gave it and its HTTPS origin.
struct ServerProfile: Codable, Identifiable, Hashable {
    var name: String
    var origin: URL
    var id: String { origin.absoluteString }
}

/// The saved server list and the current selection, kept in `UserDefaults`.
///
/// Only names and origins are stored. Sessions live in the web view's own
/// cookie store, so no password or token ever passes through this type.
@MainActor
final class ServerStore: ObservableObject {
    @Published private(set) var profiles: [ServerProfile] = []
    @Published private(set) var selected: ServerProfile?

    private let defaults: UserDefaults
    private static let profilesKey = "servers.v1"
    private static let selectedKey = "servers.selected.v1"

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        if let data = defaults.data(forKey: Self.profilesKey),
           let saved = try? JSONDecoder().decode([ServerProfile].self, from: data) {
            profiles = saved.filter { (try? ServerAddress.origin(from: $0.origin.absoluteString)) == $0.origin }
        }
        let chosen = defaults.string(forKey: Self.selectedKey)
        selected = profiles.first { $0.id == chosen }
    }

    /// Saves (or renames) a server and selects it. Throws `ServerAddressError` for a bad address.
    @discardableResult
    func add(name: String, address: String) throws -> ServerProfile {
        let origin = try ServerAddress.origin(from: address)
        let label = name.trimmingCharacters(in: .whitespacesAndNewlines)
        let profile = ServerProfile(name: label.isEmpty ? (origin.host ?? origin.absoluteString) : label, origin: origin)
        var next = profiles.filter { $0.id != profile.id }
        next.append(profile)
        profiles = next.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
        select(profile)
        return profile
    }

    func remove(_ profile: ServerProfile) {
        profiles = profiles.filter { $0.id != profile.id }
        if selected?.id == profile.id { select(nil) } else { persist() }
    }

    func select(_ profile: ServerProfile?) {
        selected = profile.flatMap { chosen in profiles.first { $0.id == chosen.id } }
        persist()
    }

    private func persist() {
        if let data = try? JSONEncoder().encode(profiles) { defaults.set(data, forKey: Self.profilesKey) }
        defaults.set(selected?.id, forKey: Self.selectedKey)
    }
}
