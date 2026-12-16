"""URL rules for open. No DNS, network calls or application lookup."""

from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

from .tlds import TLDS

SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
# Never infer a web address from an absolute path or an application suffix.
_DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", re.I | re.ASCII)
REFUSED = "open_scheme_refused: use an HTTP or HTTPS link or a mailto draft"
INVALID = "open_invalid_url: check the address and encode spaces as %20"


def instant_link(name: str) -> str | None:
    """Recognize explicit schemes even when invalid, so the planner never retries them.

    A bare name becomes an https link only when it parses as a host whose
    top-level domain is real (IANA root zone): "budget.csv" or "Notes" stay
    names for the client to resolve as an app or folder.
    """
    host = re.split(r"[/#?]", name, maxsplit=1)[0]
    domain, _, port = host.partition(":")
    # Preserve bundle identifiers and common local names such as Notes.app.
    local = domain.lower().startswith(("com.", "org.", "net.", "io.")) and domain.count(".") >= 2
    local |= domain.lower().endswith((".app", ".exe", ".txt", ".md", ".pdf", ".docx", ".xlsx"))
    real = domain.rpartition(".")[2].lower() in TLDS
    if not local and real and _DOMAIN.fullmatch(domain) and (not port or port.isdecimal()):
        return "https://" + name
    if SCHEME.match(name):
        return name
    return None


def _hostname_ok(hostname: str) -> bool:
    """A host's labels, without DNS: no empty or hyphen-edged label, no
    ASCII punctuation but hyphens, and a dotted quad must be a real IPv4
    address. A trailing dot (a fully qualified name) is fine, as is a
    non-ASCII (IDN) label."""
    if not hostname or len(hostname) > 253:
        return False
    labels = hostname.removesuffix(".").split(".")
    for label in labels:
        if not 1 <= len(label) <= 63 or label.startswith("-") or label.endswith("-"):
            return False
        if any(c.isascii() and not (c.isalnum() or c == "-") for c in label):
            return False
    if len(labels) == 4 and all(label.isascii() and label.isdecimal() for label in labels):
        return all(
            len(label) <= 3 and int(label) <= 255 and (label == "0" or not label.startswith("0"))
            for label in labels
        )
    return True


def _mail_ok(address: str) -> bool:
    local, _, domain = address.partition("@")
    return (
        bool(local)
        and not local.startswith(".")
        and not local.endswith(".")
        and ".." not in local
        and _hostname_ok(domain)
    )


def link_error(address: str) -> str | None:
    """Return the error for a link no client should try to open."""
    try:
        url = urlsplit(address)
        if url.scheme not in ("http", "https", "mailto"):
            return REFUSED
        if any(ord(c) < 32 or ord(c) == 127 for c in unquote(address)):
            return INVALID
        if url.scheme == "mailto":
            if url.netloc or url.fragment or not re.fullmatch(r"[^@/:,;?&%]+@[\w.-]+", url.path) or not _mail_ok(url.path):
                return INVALID
            if any(part.split("=")[0].lower() not in ("subject", "body") for part in url.query.split("&") if part):
                return INVALID
        elif not url.hostname or ("[" not in url.netloc and not _hostname_ok(url.hostname)) or "@" in url.netloc or "%" in url.netloc or url.port == 0 or url.netloc.endswith(":"):
            return INVALID
    except ValueError:
        return INVALID
    return None
