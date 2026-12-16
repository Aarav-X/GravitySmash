//! The owner token of the brain this app starts, and the proofs that go with
//! it (`freefall_client_core::owner`). The token is 32 random bytes from the OS
//! generator, kept in memory only: it goes to the brain as an environment
//! variable at start, never into arguments, files or logs, and never over the
//! socket. Mirrors `BrainLaunch.newOwnerToken` / `ownerProof` in the Swift app
//! and `owner_proof` in `src/freefall/server/__init__.py`.

use freefall_client_core::owner::OwnerAuth;
use hmac::{Hmac, Mac};
use sha2::Sha256;

pub const TOKEN_ENV: &str = "FREEFALL_OWNER_TOKEN";
const APP_ROLE: &str = "freefall owner app\n";
const BRAIN_ROLE: &str = "freefall owner brain\n";

#[derive(Clone)]
pub struct OwnerToken(String);

impl std::fmt::Debug for OwnerToken {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("<owner token>")
    }
}

fn random_hex(bytes: usize) -> Result<String, String> {
    let mut b = vec![0u8; bytes];
    getrandom::getrandom(&mut b).map_err(|e| format!("no secure random numbers: {e}"))?;
    Ok(b.iter().map(|x| format!("{x:02x}")).collect())
}

impl OwnerToken {
    /// A fresh token: 32 random bytes as 64 hex characters.
    pub fn new() -> Result<Self, String> {
        random_hex(32).map(OwnerToken)
    }

    pub fn from_string(s: &str) -> Self {
        OwnerToken(s.to_string())
    }

    /// The value for the brain's environment (`FREEFALL_OWNER_TOKEN`). The one place it leaves.
    pub fn expose(&self) -> &str {
        &self.0
    }

    fn mac(&self, role: &str, nonce: &str) -> Hmac<Sha256> {
        let mut m = Hmac::<Sha256>::new_from_slice(self.0.as_bytes()).expect("HMAC takes any key length");
        m.update(role.as_bytes());
        m.update(nonce.as_bytes());
        m
    }

    /// hex HMAC-SHA256(token, role + nonce)
    pub fn proof(&self, role_is_app: bool, nonce: &str) -> String {
        let tag = self
            .mac(if role_is_app { APP_ROLE } else { BRAIN_ROLE }, nonce)
            .finalize()
            .into_bytes();
        tag.iter().map(|x| format!("{x:02x}")).collect()
    }
}

/// What a session presents: this token's proofs, a fresh nonce each time.
pub struct TokenAuth(pub OwnerToken);

impl OwnerAuth for TokenAuth {
    fn nonce(&mut self) -> String {
        // 32 hex characters: letters and digits, within the brain's 32 to 128.
        random_hex(16).unwrap_or_else(|_| "0".repeat(32))
    }
    fn app_proof(&self, nonce: &str) -> String {
        self.0.proof(true, nonce)
    }
    fn brain_proof_ok(&self, nonce: &str, proof: &str) -> bool {
        // Constant time: verify_slice compares the tag without early exit.
        let Some(bytes) = decode_hex(proof) else { return false };
        self.0.mac(BRAIN_ROLE, nonce).verify_slice(&bytes).is_ok()
    }
}

fn decode_hex(s: &str) -> Option<Vec<u8>> {
    if s.len() != 64 || !s.is_ascii() {
        return None;
    }
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).ok())
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn proofs_match_the_brains_own_hmac() {
        // Computed with Python: hmac.new(token, role + nonce, sha256).hexdigest()
        let t = OwnerToken::from_string("0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef");
        let nonce = "abcdefghijklmnopqrstuvwxyz012345";
        assert_eq!(t.proof(true, nonce), include_str!("../tests/owner_app.txt").trim());
        assert_eq!(t.proof(false, nonce), include_str!("../tests/owner_brain.txt").trim());
        assert_ne!(
            t.proof(true, nonce),
            t.proof(false, nonce),
            "the roles keep a proof from being replayed"
        );
    }

    #[test]
    fn the_brain_proof_is_checked_strictly() {
        let t = OwnerToken::new().unwrap();
        let auth = TokenAuth(t.clone());
        let nonce = "n".repeat(32);
        let good = t.proof(false, &nonce);
        assert!(auth.brain_proof_ok(&nonce, &good));
        assert!(
            !auth.brain_proof_ok(&nonce, &t.proof(true, &nonce)),
            "the app's proof is not the brain's"
        );
        assert!(!auth.brain_proof_ok(&nonce, &"0".repeat(64)));
        assert!(!auth.brain_proof_ok(&nonce, "short"));
        assert!(!auth.brain_proof_ok(&nonce, &good.to_uppercase().replace('A', "G")));
        assert!(!auth.brain_proof_ok("other-nonce-other-nonce-other-no", &good));
    }

    #[test]
    fn tokens_and_nonces_are_random_and_well_formed() {
        let a = OwnerToken::new().unwrap();
        let b = OwnerToken::new().unwrap();
        assert_eq!(a.expose().len(), 64);
        assert!(a.expose().chars().all(|c| c.is_ascii_hexdigit()));
        assert_ne!(a.expose(), b.expose());
        let mut auth = TokenAuth(a);
        let (n1, n2) = (auth.nonce(), auth.nonce());
        assert_ne!(n1, n2);
        assert!((32..=128).contains(&n1.len()) && n1.chars().all(|c| c.is_ascii_alphanumeric()));
    }

    #[test]
    fn the_token_never_prints() {
        let t = OwnerToken::from_string("<SECRET>");
        assert!(!format!("{t:?}").contains("SECRET"));
    }
}
