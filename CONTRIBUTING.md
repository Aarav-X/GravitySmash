# Contributing

Thanks for helping. A few rules keep this project safe to run on people's machines.

## Setup

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/python -m pytest
```

## Rules

1. **Tests stay offline.** No network, no real screen injection. Use `providers/fake.py`, `decide/fake.py`, `httpx.MockTransport` and synthetic frames.
2. **Dry-run stays the default.** Anything that injects input must go through `act/executor.py`, the safety gate and the kill switch.
3. **No vendor SDKs.** Provider adapters use httpx directly and follow `providers/base.py` (`create(model, config)`, set `self.timing`, never put keys in errors).
4. **No remote telemetry or analytics,** ever. Local JSONL only.
5. **Pin exact versions** for any new dependency and explain why it is needed.
6. **No secrets in code, tests, fixtures or git history.**

## Adding a provider

1. Add `src/freefall/providers/<vendor>.py` with `create(model, config) -> Provider`.
2. Register the vendor alias in `providers/__init__.py` (`VENDORS`).
3. Add a key env var default in `config.py` (`DEFAULT_KEY_ENVS`) and a base URL if needed.
4. Add a mocked streaming test in `tests/test_providers.py`.

## Adding a decider

Implement `decide/base.py`'s `Decider` protocol in `decide/<name>.py` with `create(spec_rest, config)`, register it in `decide/__init__.py`, and test it with a mocked transport.

## Working on a client

A client for another OS lives in `src/freefall/client/`. `plan.py` (which windows may be captured), `frames.py` (building a frame) and `session.py` (the protocol) are shared and have no OS calls; put the native part in its own package next to `win/` and give `ClientSession` a source with `displays()`, `grab()`, `close()` and `exited`. Keep the capture rule: the target app's windows only, no frame when there is none, and no fallback to the whole display. Tests for it stay offline like the rest: `tests/test_client_session.py` runs the session against the real brain over an in-memory pipe with a fake source.

## Style

Python 3.11+, type hints, small modules, plain docstrings that say why. Run `pytest` before sending a change.
