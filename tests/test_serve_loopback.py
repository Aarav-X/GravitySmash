"""`freefall serve` listens on this computer only unless told otherwise.

The brain does not authenticate network clients, so a brain on 0.0.0.0 would
let anyone on the same network plan on this computer's API keys. Every
Freefall client (the Mac app, freefall-windows, freefall-linux) connects over
loopback, so a non-loopback --host is refused unless --allow-network says so.
"""

import pytest

from freefall import cli


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "localhost", "LOCALHOST", "::1", "[::1]"])
def test_loopback_hosts(host):
    assert cli.is_loopback_host(host)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.10", "10.0.0.5", "example.com", "", "127.0.0.1.nip.io"])
def test_other_hosts(host):
    assert not cli.is_loopback_host(host)


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "::"])
def test_serve_refuses_a_network_host_before_starting(monkeypatch, capsys, host):
    started = []
    monkeypatch.setattr("freefall.server.serve", lambda *a, **k: started.append(a))
    assert cli.main(["serve", "--host", host]) == 2
    assert not started
    err = capsys.readouterr().err
    assert "not a loopback address" in err and "--allow-network" in err


def test_allow_network_gets_past_the_check(monkeypatch):
    # Past the host check, the next step reads the config: stop there.
    seen = []

    def stop(args):
        seen.append(args.host)
        raise SystemExit(7)

    monkeypatch.setattr(cli, "_config_from_args", stop)
    with pytest.raises(SystemExit) as e:
        cli.main(["serve", "--host", "0.0.0.0", "--allow-network"])
    assert e.value.code == 7 and seen == ["0.0.0.0"]


def test_default_host_is_loopback():
    args = cli.build_parser().parse_args(["serve"])
    assert args.host == "127.0.0.1" and not args.allow_network
