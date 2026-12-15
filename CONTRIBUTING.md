# Contributing

Thanks for helping. A few rules keep this project safe to run on people's machines.

## Setup

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"  # or: uv sync --extra dev
.venv/bin/ruff check src tests
.venv/bin/python -m pip_audit .
.venv/bin/python -m pytest
```

Dependencies are pinned exactly in `pyproject.toml` and frozen in `uv.lock`.
After bumping a pin, run `uv lock` and commit `uv.lock`. CI (Linux) installs
from the lockfile, then runs ruff, `pip_audit` and pytest on Python
3.11-3.13; mypy is advisory until its baseline (58 errors) burns down.
`mcp` stays on the 1.x line for now; migrating to mcp 2.x is a separate TODO.

## Rules

1. **Tests stay offline.** No network, no real screen injection. Use `providers/fake.py`, `decide/fake.py`, `httpx.MockTransport` and synthetic frames.
2. **Dry-run stays the default.** Anything that injects input must go through `act/executor.py`, the safety gate and the kill switch.
3. **No vendor SDKs.** Provider adapters use httpx directly and follow `providers/base.py` (`create(model, config)`, set `self.timing`, never put keys in errors).
4. **No remote telemetry or analytics,** ever. Local JSONL only.
5. **Pin exact versions** for any new dependency, explain why it is needed, then run `uv lock` so `uv.lock` matches.
6. **No secrets in code, tests, fixtures or git history.**

## Adding a provider

1. Add `src/freefall/providers/<vendor>.py` with `create(model, config) -> Provider`.
2. Register the vendor alias in `providers/__init__.py` (`VENDORS`).
3. Add a key env var default in `config.py` (`DEFAULT_KEY_ENVS`) and a base URL if needed.
4. Add a mocked streaming test in `tests/test_providers.py`.

## Adding a decider

Implement `decide/base.py`'s `Decider` protocol in `decide/<name>.py` with `create(spec_rest, config)`, register it in `decide/__init__.py`, and test it with a mocked transport.

## Style

Python 3.11+, type hints, small modules, plain docstrings that say why. Run `ruff check src tests`, `python -m pip_audit .` and `pytest` before sending a change.
