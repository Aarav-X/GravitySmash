"""Talk to a running brain's owner-only control socket (stdlib only).

    python3 app/scripts/brain_ctl.py act 'click 1036 653' 'type "Jev"'
    python3 app/scripts/brain_ctl.py tasks
    python3 app/scripts/brain_ctl.py run_task "type Jev in the search field and press Search"

This is the same channel the MCP server uses (~/.freefall/control-<port>.sock, or
.json with a loopback port and token on Windows).
"""

import json
import os
import socket
import sys
from pathlib import Path


def _connect(port, timeout):
    """(socket, token). POSIX: owner-only unix socket. Windows: the loopback port and token
    the brain wrote to ~/.freefall/control-<port>.json (same convention as the MCP bridge)."""
    if sys.platform == "win32":
        path = Path.home() / ".freefall" / f"control-{port}.json"
        endpoint = json.loads(path.read_text(encoding="utf-8"))
        s = socket.create_connection(("127.0.0.1", int(endpoint["port"])), timeout=timeout)
        return s, endpoint["token"]
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(str(Path.home() / ".freefall" / f"control-{port}.sock"))
    return s, None


def call(op, **args):
    port = int(os.getenv("FREEFALL_PORT", "8765"))
    s, token = _connect(port, float(os.getenv("FREEFALL_CTL_TIMEOUT", "120")))
    request = {"op": op, **args}
    if token is not None:
        request["token"] = token
    with s:
        s.sendall(json.dumps(request).encode() + b"\n")
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf or b"{}")


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    op, rest = argv[0], argv[1:]
    if op == "act":
        out = call("act", lines=rest)
    elif op == "run_task":
        out = call("run_task", text=" ".join(rest))
    elif op == "task_status":
        out = call("task_status", id=int(rest[0]))
    else:
        out = call(op)
    if isinstance(out.get("value"), dict):
        out["value"].pop("jpeg", None)
    print(json.dumps(out, indent=1, default=str)[:4000])
    return 1 if "error" in out else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
