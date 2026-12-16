//! The owner proof of a brain the app started (`src/freefall/server`): the app
//! sends a fresh nonce and its proof in `session.create` and trusts nothing
//! (no frame, no audio) until the brain's `session.created` carries the
//! brain's proof. The token itself never crosses the socket. Only the app that
//! started a brain may have Drive mode, so the proof is what turns the user's
//! consent into something the brain honours. The crypto is the caller's: this
//! crate holds only the shape.

pub trait OwnerAuth {
    /// A fresh nonce for this session: 32 to 128 ASCII letters and digits.
    fn nonce(&mut self) -> String;
    /// hex HMAC-SHA256(token, "freefall owner app\n" + nonce)
    fn app_proof(&self, nonce: &str) -> String;
    /// Does `proof` equal HMAC-SHA256(token, "freefall owner brain\n" + nonce)? Constant time.
    fn brain_proof_ok(&self, nonce: &str, proof: &str) -> bool;
}
