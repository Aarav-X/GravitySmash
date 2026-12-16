"""Proof to Freefall.app that this is the brain it started.

Any local program can listen on a loopback port, so the app cannot tell its own
brain from another program by connecting. It writes a random secret as the first
line of our stdin, sends a fresh challenge on the WebSocket upgrade, and checks
the HMAC we return before it sends anything else. The secret never goes over
the socket. `BrainProof.swift` is the other half.
"""

import hashlib
import hmac
import re

ENV_FLAG = "FREEFALL_APP_PROOF"
CHALLENGE_HEADER = "Freefall-Brain-Challenge"
PROOF_HEADER = "Freefall-Brain-Proof"
CONTEXT = "freefall-brain-v1\n"
_HEX64 = re.compile(r"[0-9a-f]{64}")


def read_secret(stream) -> str:
    """The secret the app wrote as the first line of our stdin."""
    secret = stream.readline(66).decode("ascii", "replace").rstrip("\n")
    if not _HEX64.fullmatch(secret):
        raise ValueError("Freefall.app did not send its proof secret")  # never echo what came
    return secret


def prove(secret: str, challenge: str) -> str:
    return hmac.new(secret.encode(), (CONTEXT + challenge).encode(), hashlib.sha256).hexdigest()


def responder(secret: str | None):
    """A websockets `process_response` hook that answers a challenge. Clients
    that send none (freefall-client, scripts) connect as before."""
    if secret is None:
        return None

    def process_response(connection, request, response):
        challenges = request.headers.get_all(CHALLENGE_HEADER)
        if len(challenges) == 1 and _HEX64.fullmatch(challenges[0]):
            response.headers[PROOF_HEADER] = prove(secret, challenges[0])

    return process_response
