import Foundation

/// The file name a download is saved under: the server's suggestion reduced to one plain name.
enum DownloadName {
    /// Drops any folder part (either slash), leading or trailing dots and spaces, and falls
    /// back to a fixed name, so a server can never aim a download outside the chosen folder.
    static func safe(_ suggested: String) -> String {
        let last = suggested.replacingOccurrences(of: "\\", with: "/")
            .split(separator: "/", omittingEmptySubsequences: true).last.map(String.init) ?? ""
        let trimmed = last.trimmingCharacters(in: CharacterSet(charactersIn: ". ").union(.whitespacesAndNewlines))
        return trimmed.isEmpty ? "ROMarr download" : trimmed
    }
}
