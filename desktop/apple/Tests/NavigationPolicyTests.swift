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
}
