import XCTest

/// Only the chosen server and approved sign-in pages ever load inside the app.
final class NavigationPolicyTests: XCTestCase {
    private let server = URL(string: "https://romarr.example.com:8686")!

    func testServerPagesLoad() {
        let policy = NavigationPolicy(server: server)
        XCTAssertEqual(policy.decide(URL(string: "https://ROMARR.example.com:8686/library")!, isMainFrame: true, userInitiated: true), .allow)
    }

    func testAnotherAuthorityAsksBeforeTakingTheWindow() {
        let policy = NavigationPolicy(server: server)
        let auth = URL(string: "https://auth.example.com/application/o/authorize/?client_id=romarr")!
        XCTAssertEqual(policy.decide(auth, isMainFrame: true, userInitiated: false), .askSignIn(authority: "auth.example.com"))
        // Same host on another port is another authority.
        XCTAssertEqual(policy.decide(URL(string: "https://romarr.example.com/")!, isMainFrame: true, userInitiated: true),
                       .askSignIn(authority: "romarr.example.com"))
    }

    func testApprovedSignInAuthorityLoadsUntilTheServerChanges() {
        var policy = NavigationPolicy(server: server)
        policy.approve("Auth.Example.com")
        XCTAssertEqual(policy.decide(URL(string: "https://auth.example.com/flow")!, isMainFrame: true, userInitiated: false), .allow)
        XCTAssertEqual(NavigationPolicy(server: server).decide(URL(string: "https://auth.example.com/flow")!, isMainFrame: true, userInitiated: false),
                       .askSignIn(authority: "auth.example.com"))
    }

    func testPlainHTTPAndOtherSchemesNeverLoadInside() {
        let policy = NavigationPolicy(server: server)
        XCTAssertEqual(policy.decide(URL(string: "http://romarr.example.com:8686/")!, isMainFrame: true, userInitiated: true), .openExternally)
        XCTAssertEqual(policy.decide(URL(string: "http://romarr.example.com:8686/")!, isMainFrame: true, userInitiated: false), .cancel)
        XCTAssertEqual(policy.decide(URL(string: "mailto:help@example.com")!, isMainFrame: true, userInitiated: true), .openExternally)
        XCTAssertEqual(policy.decide(URL(string: "javascript:alert(1)")!, isMainFrame: true, userInitiated: false), .cancel)
        XCTAssertEqual(policy.decide(URL(string: "data:text/html,hi")!, isMainFrame: true, userInitiated: false), .cancel)
    }

    func testEmbeddedHTTPSFramesAndBlankPagesLoad() {
        let policy = NavigationPolicy(server: server)
        XCTAssertEqual(policy.decide(URL(string: "https://www.youtube-nocookie.com/embed/x")!, isMainFrame: false, userInitiated: false), .allow)
        XCTAssertEqual(policy.decide(URL(string: "about:blank")!, isMainFrame: true, userInitiated: false), .allow)
    }

    func testExportsRequireAnExactPathOnTheChosenOrigin() {
        var policy = NavigationPolicy(server: URL(string: "https://romarr.example.com")!)
        policy.approve("auth.example.com")
        XCTAssertTrue(policy.allowsConfigExport(URL(string: "https://romarr.example.com:443/api/v1/backup")))
        XCTAssertTrue(policy.allowsConfigExport(URL(string: "https://romarr.example.com/api/v1/frontend/export?section=all")))
        XCTAssertTrue(policy.allowsConfigExport(URL(string: "https://romarr.example.com/api/v1/frontend/portable?format=retroarch")))
        XCTAssertFalse(policy.allowsConfigExport(URL(string: "https://auth.example.com/api/v1/frontend/portable")))
        XCTAssertFalse(policy.allowsConfigExport(URL(string: "https://romarr.example.com/api/v1/frontend/portable-extra")))
        XCTAssertFalse(policy.allowsConfigExport(URL(string: "https://romarr.example.com/api/v1/export-media")))
        XCTAssertFalse(policy.allowsConfigExport(URL(string: "https://auth.example.com/api/v1/backup")))
        XCTAssertFalse(policy.allowsConfigExport(URL(string: "https://romarr.example.com:8686/api/v1/backup")))

        let local = NavigationPolicy(server: URL(string: "http://127.0.0.1:49210")!)
        XCTAssertTrue(local.allowsConfigExport(URL(string: "http://127.0.0.1:49210/api/v1/health/support-bundle")))
        XCTAssertFalse(local.allowsConfigExport(URL(string: "http://127.0.0.1:49211/api/v1/health/support-bundle")))
    }

    func testStandaloneLoopbackAllowsOnlyItsOwnPort() {
        let local = URL(string: "http://127.0.0.1:49210")!
        let policy = NavigationPolicy(server: local)
        XCTAssertEqual(policy.decide(URL(string: "http://127.0.0.1:49210/#library")!, isMainFrame: true, userInitiated: true), .allow)
        // A different loopback port or LAN HTTP host is still blocked.
        XCTAssertEqual(policy.decide(URL(string: "http://127.0.0.1:9999/")!, isMainFrame: true, userInitiated: true), .openExternally)
        XCTAssertEqual(policy.decide(URL(string: "http://192.168.0.5:7878/")!, isMainFrame: true, userInitiated: false), .cancel)
    }
}
