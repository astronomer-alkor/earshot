import Foundation

/// What a pairing link asks for. Anybody can make such a link, so it changes nothing until the user agrees to the address.
struct Pairing: Equatable {
    let url: String, token: String
    /// The address the app would connect to, as shown to the user.
    let host: String

    init?(_ link: URL, local: Bool = false) {
        let q = URLComponents(url: link, resolvingAgainstBaseURL: false)?.queryItems ?? []
        func value(_ name: String) -> String? {
            let found = q.filter { $0.name == name }
            return found.count == 1 ? found[0].value : nil
        }
        guard let url = value("url"), let token = value("token"), !token.isEmpty, let u = URL(string: url),
              let host = Self.host(u), u.user == nil,
              u.scheme == "wss" || local && u.scheme == "ws" && u.host == "localhost" else { return nil }
        (self.url, self.token, self.host) = (url, token, host)
    }

    /// `URL` decodes %2F or %0A in a name, so “mac.ts.net%0A.evil.example” could pass for the Mac: only plain names are allowed.
    static func host(_ u: URL) -> String? {
        guard let h = u.host, !h.isEmpty, h.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber) || $0 == "." || $0 == "-" }) else { return nil }
        return u.port.map { "\(h):\($0)" } ?? h
    }
}
