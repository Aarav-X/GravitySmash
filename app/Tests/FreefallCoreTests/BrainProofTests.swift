import Testing
@testable import FreefallCore

@Suite struct BrainProofTests {
    let secret = String(repeating: "ab", count: 32)
    let challenge = String(repeating: "cd", count: 32)
    /// tests/test_brain_proof.py checks the same value: both halves must agree.
    let expected = "9897321347a57a92b82c990633f859ca729c63e1766ed3764335ba231cf480c8"

    @Test func matchesThePythonBrain() {
        #expect(BrainProof.proof(secret: secret, challenge: challenge) == expected)
        #expect(BrainProof.verify(expected, secret: secret, challenge: challenge))
    }

    @Test func refusesEverythingElse() {
        let other = BrainProof.random()
        #expect(!BrainProof.verify(nil, secret: secret, challenge: challenge))
        #expect(!BrainProof.verify("", secret: secret, challenge: challenge))
        #expect(!BrainProof.verify(secret, secret: secret, challenge: challenge))
        #expect(!BrainProof.verify(String(repeating: "z", count: 64), secret: secret, challenge: challenge))
        #expect(!BrainProof.verify(expected, secret: other, challenge: challenge))
        #expect(!BrainProof.verify(expected, secret: secret, challenge: other), "an old proof never answers a new challenge")
    }

    @Test func randomValuesAreFreshHex() {
        let a = BrainProof.random(), b = BrainProof.random()
        #expect(a != b && a.count == 64 && a.allSatisfy { "0123456789abcdef".contains($0) })
    }
}
