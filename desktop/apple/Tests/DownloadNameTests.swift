import XCTest

/// A server-suggested download name can never leave the folder the person picked.
final class DownloadNameTests: XCTestCase {
    func testKeepsAnOrdinaryName() {
        XCTAssertEqual(DownloadName.safe("romarr-backup-2026-12-09.json"), "romarr-backup-2026-12-09.json")
    }

    func testDropsFolderPartsWithEitherSlash() {
        XCTAssertEqual(DownloadName.safe("../../etc/passwd"), "passwd")
        XCTAssertEqual(DownloadName.safe(#"..\..\Windows\win.ini"#), "win.ini")
        XCTAssertEqual(DownloadName.safe("/tmp/backup.json"), "backup.json")
    }

    func testRefusesHiddenOrEmptyNames() {
        XCTAssertEqual(DownloadName.safe(".hidden"), "hidden")
        XCTAssertEqual(DownloadName.safe(".."), "ROMarr download")
        XCTAssertEqual(DownloadName.safe("   "), "ROMarr download")
        XCTAssertEqual(DownloadName.safe(""), "ROMarr download")
    }
}
