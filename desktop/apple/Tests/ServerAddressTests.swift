import XCTest

/// The HTTPS-origin rule, kept in step with the Android app's `profileOrigin`.
final class ServerAddressTests: XCTestCase {
    func testBareHostBecomesHTTPSOrigin() throws {
        XCTAssertEqual(try ServerAddress.origin(from: "  ROMarr.Example.com  ").absoluteString, "https://romarr.example.com")
    }

    func testKeepsCustomPortAndDropsDefaultPort() throws {
        XCTAssertEqual(try ServerAddress.origin(from: "https://romarr.example.com:8686/").absoluteString, "https://romarr.example.com:8686")
        XCTAssertEqual(try ServerAddress.origin(from: "https://romarr.example.com:443").absoluteString, "https://romarr.example.com")
    }

    func testRejectsEverythingThatIsNotAnHTTPSOrigin() {
        let cases: [(String, ServerAddressError)] = [
            ("", .empty),
            ("http://192.168.1.50:8686", .notHTTPS),
            ("ftp://romarr.example.com", .notHTTPS),
            ("https://user:secret@romarr.example.com", .hasCredentials),
            ("https://romarr.example.com/romarr", .notAnOrigin),
            ("https://romarr.example.com/?next=/", .notAnOrigin),
            ("https://romarr.example.com/#settings", .notAnOrigin),
            ("https://romarr.example.com:0", .badPort),
        ]
        for (text, expected) in cases {
            XCTAssertThrowsError(try ServerAddress.origin(from: text), text) { error in
                XCTAssertEqual(error as? ServerAddressError, expected, text)
            }
        }
        // Foundation may refuse to parse an out-of-range port at all; either way it is rejected.
        XCTAssertThrowsError(try ServerAddress.origin(from: "https://romarr.example.com:70000"))
    }

    func testAuthorityIgnoresCaseAndDefaultPort() {
        XCTAssertEqual(ServerAddress.authority(of: URL(string: "https://Auth.Example.com:443/x")!), "auth.example.com")
        XCTAssertEqual(ServerAddress.authority(of: URL(string: "https://auth.example.com:9443")!), "auth.example.com:9443")
        XCTAssertNil(ServerAddress.authority(of: URL(string: "http://auth.example.com")!))
    }
}
