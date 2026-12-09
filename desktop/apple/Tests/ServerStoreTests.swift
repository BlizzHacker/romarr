import XCTest

/// Saved servers survive a restart, stay sorted, and drop anything that is no longer a valid origin.
@MainActor
final class ServerStoreTests: XCTestCase {
    private var defaults: UserDefaults!
    private var suite: String!

    override func setUp() async throws {
        suite = "org.romarr.app.tests.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suite)
    }

    override func tearDown() async throws {
        defaults.removePersistentDomain(forName: suite)
    }

    func testAddSelectsPersistsAndSorts() throws {
        let store = ServerStore(defaults: defaults)
        try store.add(name: "Zed", address: "zed.example.com")
        try store.add(name: "", address: "https://alpha.example.com:8686")
        XCTAssertEqual(store.profiles.map(\.name), ["alpha.example.com", "Zed"])
        XCTAssertEqual(store.selected?.origin.absoluteString, "https://alpha.example.com:8686")

        let reopened = ServerStore(defaults: defaults)
        XCTAssertEqual(reopened.profiles, store.profiles)
        XCTAssertEqual(reopened.selected, store.selected)
    }

    func testSameOriginReplacesTheOldName() throws {
        let store = ServerStore(defaults: defaults)
        try store.add(name: "Old", address: "https://romarr.example.com")
        try store.add(name: "New", address: "romarr.example.com:443")
        XCTAssertEqual(store.profiles.map(\.name), ["New"])
    }

    func testRemovingTheSelectedServerClearsTheSelection() throws {
        let store = ServerStore(defaults: defaults)
        let profile = try store.add(name: "Home", address: "https://romarr.example.com")
        store.remove(profile)
        XCTAssertTrue(store.profiles.isEmpty)
        XCTAssertNil(ServerStore(defaults: defaults).selected)
    }

    func testBadAddressSavesNothing() {
        let store = ServerStore(defaults: defaults)
        XCTAssertThrowsError(try store.add(name: "LAN", address: "http://192.168.1.50:8686"))
        XCTAssertTrue(store.profiles.isEmpty)
    }

    func testTamperedSavedOriginIsDropped() throws {
        let saved = [ServerProfile(name: "Bad", origin: URL(string: "http://romarr.example.com")!)]
        defaults.set(try JSONEncoder().encode(saved), forKey: "servers.v1")
        XCTAssertTrue(ServerStore(defaults: defaults).profiles.isEmpty)
    }
}
