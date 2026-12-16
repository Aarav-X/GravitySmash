import CryptoKit
import Foundation

/// Proof that the program answering on the brain port is the brain this app
/// started. Any local program can listen on a loopback port, so a successful
/// connection says nothing about who answered.
///
/// The app makes a random secret for each brain it starts and writes it as the
/// first line of the child's stdin, a pipe only the two share. On the WebSocket
/// upgrade the app sends a fresh random challenge, and the brain returns an
/// HMAC of it. The secret itself never goes over the socket: a program that
/// took the port would simply receive it.
public enum BrainProof {
    /// Tells the brain that the first line of its stdin is the secret.
    public static let environmentFlag = "FREEFALL_APP_PROOF"
    public static let challengeHeader = "Freefall-Brain-Challenge"
    public static let proofHeader = "Freefall-Brain-Proof"
    static let context = "freefall-brain-v1\n"

    /// 32 random bytes as lowercase hex, for a secret or a challenge.
    public static func random() -> String {
        hex(SymmetricKey(size: .bits256).withUnsafeBytes { Data($0) })
    }

    public static func proof(secret: String, challenge: String) -> String {
        hex(Data(HMAC<SHA256>.authenticationCode(for: Data((context + challenge).utf8), using: key(secret))))
    }

    /// Compares in constant time. A missing or malformed proof is a "no".
    public static func verify(_ proof: String?, secret: String, challenge: String) -> Bool {
        guard let proof, let code = bytes(proof) else { return false }
        return HMAC<SHA256>.isValidAuthenticationCode(code, authenticating: Data((context + challenge).utf8), using: key(secret))
    }

    static func key(_ secret: String) -> SymmetricKey { SymmetricKey(data: Data(secret.utf8)) }

    static func hex(_ d: Data) -> String { d.map { String(format: "%02x", $0) }.joined() }

    static func bytes(_ hex: String) -> Data? {
        let digits = Array(hex.utf8)
        guard digits.count == 64 else { return nil }
        var out = Data()
        for i in stride(from: 0, to: digits.count, by: 2) {
            guard let hi = Character(UnicodeScalar(digits[i])).hexDigitValue,
                  let lo = Character(UnicodeScalar(digits[i + 1])).hexDigitValue else { return nil }
            out.append(UInt8(hi << 4 | lo))
        }
        return out
    }
}
