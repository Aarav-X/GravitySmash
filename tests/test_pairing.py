"""Loopback phone pairing: one-time tokens, revocable device keys, text-only state."""

from __future__ import annotations

import asyncio
import json

from freefall.pairing import MAX_BODY, MAX_DEVICES, MAX_TEXT, PAGE, PairingService, safe_snapshot


class FakeLink:
    def __init__(self):
        self.snap = {
            "label": "Working",
            "tasks": [{"task_id": 1, "title": "export report", "state": "active"}],
            "confirmations": [{"confirm_id": "c1", "summary": 'press "Send"', "countdown_s": 10}],
        }
        self.submitted: list[str] = []
        self.answers: list[tuple[str, bool]] = []
        self.confirm_ok = True
        self.fail_submit = False

    def snapshot(self):
        return self.snap

    async def submit(self, text):
        if self.fail_submit:
            raise ValueError("refused")
        self.submitted.append(text)

    async def answer(self, confirm_id, approved):
        self.answers.append((confirm_id, approved))
        return self.confirm_ok


async def http(port, method, path, body=None, headers=None, raw_body=None):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    data = raw_body if raw_body is not None else (b"" if body is None else json.dumps(body).encode())
    lines = [f"{method} {path} HTTP/1.1", "Host: 127.0.0.1", f"Content-Length: {len(data)}"]
    for k, v in (headers or {}).items():
        lines.append(f"{k}: {v}")
    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode() + data)
    await writer.drain()
    raw = await asyncio.wait_for(reader.read(), 2)
    writer.close()
    try:
        await writer.wait_closed()
    except Exception:
        pass
    head, _, payload = raw.partition(b"\r\n\r\n")
    hlines = head.decode("latin-1").split("\r\n")
    status = int(hlines[0].split()[1])
    hdrs = {}
    for line in hlines[1:]:
        k, _, v = line.partition(":")
        hdrs[k.strip().lower()] = v.strip()
    if hdrs.get("content-type", "").startswith("application/json"):
        return status, hdrs, json.loads(payload)
    return status, hdrs, payload.decode("utf-8")


async def pair(port, info, name="Phone"):
    token = info["pair_url"].split("#", 1)[1]
    status, _, data = await http(port, "POST", "/api/pair", {"token": token, "name": name})
    assert status == 200, data
    return data


def test_safe_snapshot_drops_image_like_keys_at_every_depth():
    out = safe_snapshot(
        {
            "label": "ok",
            "jpeg": "abc",
            "frames": [1],
            "nested": {"image": "x", "b64": "y", "safe": "z"},
            "items": [{"screenshot": "x", "data_url": "y", "title": "kept", "png": "x", "nan": float("nan")}],
        }
    )
    assert out == {"label": "ok", "nested": {"safe": "z"}, "items": [{"title": "kept"}]}


def test_one_time_pairing_authentication_and_immediate_revocation():
    async def run():
        link = FakeLink()
        svc = PairingService(link)
        info = await svc.start()
        assert info["address"] == f"http://127.0.0.1:{svc.port}"
        assert info["pair_url"].startswith(info["address"] + "/pair#") and info["expires_in"] == 600
        token = info["pair_url"].split("#", 1)[1]

        assert (await http(svc.port, "GET", "/api/state"))[0] == 401
        assert (await http(svc.port, "GET", "/api/state", headers={"Authorization": "Bearer forged"}))[0] == 401
        assert (await http(svc.port, "POST", "/api/pair", {"token": "wrong", "name": "Phone"}))[0] == 403
        assert (await http(svc.port, "POST", "/api/pair", {"token": token, "name": ""}))[0] == 403
        first = await pair(svc.port, info, "Alice's iPhone")
        # The one-time token cannot pair a second device.
        assert (await http(svc.port, "POST", "/api/pair", {"token": token, "name": "Other"}))[0] == 403
        second = await pair(svc.port, svc.new_pairing(), "iPad")
        assert first["key"] != second["key"] and first["name"] == "Alice's iPhone"
        assert [d["name"] for d in svc.devices()] == ["Alice's iPhone", "iPad"]
        assert all(set(d) == {"id", "name"} for d in svc.devices())
        assert first["key"] not in json.dumps(svc.devices())

        h1 = {"Authorization": f"Bearer {first['key']}"}
        h2 = {"Authorization": f"Bearer {second['key']}"}
        status, _, state = await http(svc.port, "GET", "/api/state", headers=h1)
        assert status == 200 and state["label"] == "Working" and state["tasks"][0]["title"] == "export report"
        assert svc.revoke(first["id"]) is True and svc.revoke(first["id"]) is False
        assert (await http(svc.port, "GET", "/api/state", headers=h1))[0] == 401
        assert (await http(svc.port, "GET", "/api/state", headers=h2))[0] == 200
        await svc.stop()
        assert not svc.running and svc.devices() == []
        try:
            await asyncio.open_connection("127.0.0.1", svc.port)
            raise AssertionError("server still accepted a connection")
        except OSError:
            pass

    asyncio.run(run())


def test_state_page_is_text_only_and_carries_security_headers():
    async def run():
        link = FakeLink()
        link.snap.update(
            {
                "jpeg": "SHOULD-NOT-LEAVE",
                "frames": [{"image": "x"}],
                "nested": {"screenshot": "x", "ok": "yes"},
            }
        )
        svc = PairingService(link)
        await svc.start()
        dev = await pair(svc.port, svc.new_pairing())
        headers = {"Authorization": f"Bearer {dev['key']}"}
        status, hdrs, state = await http(svc.port, "GET", "/api/state", headers=headers)
        assert status == 200 and state["label"] == "Working" and state["nested"] == {"ok": "yes"}
        blob = json.dumps(state)
        assert (
            "jpeg" not in blob and "frames" not in blob and "screenshot" not in blob and "SHOULD-NOT-LEAVE" not in blob
        )
        for key in ("content-security-policy", "cache-control", "x-content-type-options", "referrer-policy"):
            assert key in hdrs
        assert "default-src 'none'" in hdrs["content-security-policy"] and hdrs["cache-control"] == "no-store"

        status, hdrs, page = await http(svc.port, "GET", "/")
        assert status == 200 and hdrs["content-type"].startswith("text/html")
        assert page == PAGE and "<img" not in page.lower() and "innerHTML" not in page
        assert "/api/state" in page and "/api/pair" in page and "localStorage" in page and "textContent" in page
        assert (await http(svc.port, "GET", "/pair"))[2] == PAGE
        await svc.stop()

    asyncio.run(run())


def test_requests_and_confirmations_are_forwarded_without_mode_changes():
    async def run():
        link = FakeLink()
        svc = PairingService(link)
        await svc.start()
        dev = await pair(svc.port, svc.new_pairing())
        headers = {"Authorization": f"Bearer {dev['key']}"}
        status, _, data = await http(
            svc.port,
            "POST",
            "/api/request",
            {"text": "export the report\nand email it", "mode": "drive", "confirmations": False},
            headers=headers,
        )
        assert status == 200 and data == {"ok": True} and link.submitted == ["export the report\nand email it"]
        assert (await http(svc.port, "POST", "/api/request", {"text": "  \n "}, headers=headers))[0] == 400
        assert (await http(svc.port, "POST", "/api/request", {"text": "x" * (MAX_TEXT + 1)}, headers=headers))[0] == 400
        assert link.submitted == ["export the report\nand email it"]
        link.fail_submit = True
        assert (await http(svc.port, "POST", "/api/request", {"text": "hello"}, headers=headers))[0] == 400
        link.fail_submit = False

        status, _, data = await http(
            svc.port, "POST", "/api/confirm", {"confirm_id": "c1", "approved": True}, headers=headers
        )
        assert status == 200 and data == {"ok": True} and link.answers == [("c1", True)]
        link.confirm_ok = False
        status, _, data = await http(
            svc.port, "POST", "/api/confirm", {"confirm_id": "expired", "approved": False}, headers=headers
        )
        assert status == 200 and data == {"ok": False} and link.answers[-1] == ("expired", False)
        for bad in [{"confirm_id": "c1", "approved": "yes"}, {"confirm_id": "", "approved": True}, {"approved": True}]:
            assert (await http(svc.port, "POST", "/api/confirm", bad, headers=headers))[0] == 400
        assert (await http(svc.port, "POST", "/api/request", {"text": "x"}))[0] == 401
        await svc.stop()

    asyncio.run(run())


def test_pairing_token_expires_and_limits_are_enforced():
    async def run():
        clock = [100.0]
        svc = PairingService(FakeLink(), now=lambda: clock[0], pair_ttl_s=60)
        info = await svc.start()
        token = info["pair_url"].split("#", 1)[1]
        clock[0] += 61
        assert (await http(svc.port, "POST", "/api/pair", {"token": token, "name": "Phone"}))[0] == 403
        for i in range(MAX_DEVICES):
            await pair(svc.port, svc.new_pairing(), f"Phone {i}")
        status, _, data = await http(
            svc.port, "POST", "/api/pair", {"token": svc.new_pairing()["pair_url"].split("#", 1)[1], "name": "Extra"}
        )
        assert status == 429 and data == {"error": "too_many_devices"}
        await svc.stop()

    asyncio.run(run())


def test_malformed_and_oversized_requests_are_rejected():
    async def run():
        svc = PairingService(FakeLink())
        await svc.start()
        dev = await pair(svc.port, svc.new_pairing())
        headers = {"Authorization": f"Bearer {dev['key']}"}
        # Forged Content-Length above the body cap is refused before reading it.
        status, _, data = await http(
            svc.port, "POST", "/api/request", raw_body=b"{}", headers={**headers, "Content-Length": str(MAX_BODY + 1)}
        )
        assert status == 413 and data == {"error": "too_large"}
        assert (await http(svc.port, "POST", "/api/request", raw_body=b"not json", headers=headers))[0] == 400
        assert (await http(svc.port, "GET", "/api/unknown", headers=headers))[0] == 404
        await svc.stop()

    asyncio.run(run())
