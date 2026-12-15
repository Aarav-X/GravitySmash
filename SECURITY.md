# Security

Freefall can see your screen and, in `--live` mode, control your mouse and keyboard. Treat it like any tool with those powers.

## Reporting a vulnerability

Please report privately to the maintainers (open a private security advisory on the repository once it is public). Do not open a public issue for vulnerabilities. We aim to reply within 7 days.

## What the project guarantees

- **Dry-run by default.** Nothing is injected unless you pass `--live` and confirm at the prompt.
- **Kill switch.** Esc twice within 1 s stops the run and releases held keys. Real mouse or keyboard input pauses the agent. `--live` refuses to start if the listen-only input tap cannot be installed.
- **Confirmation for irreversible actions.** Sends, deletes, purchases and similar actions need a terminal confirmation in live mode. See the Safety section of the README.
- **No remote telemetry.** Timing logs are local JSONL files under `runs/`. Nothing is sent anywhere except the model and decision providers you configure.
- **No keys on disk.** Keys are read from environment variables at call time. Config files only name the variable. Logs record variable names, never values. Provider error messages are reduced to the error text.
- **Pinned dependencies.** Exact versions in `pyproject.toml`, locked in `uv.lock`; CI runs `pip-audit`.
- **Brain<->app authentication.** The brain WebSocket requires a shared secret (`FREEFALL_BRAIN_TOKEN`; the app generates one into the Keychain and passes it to the brain it starts) and proves it back with an HMAC handshake before the client sends frames or runs commands. Non-loopback binds are refused without a 32+ character token. Tokenless loopback mode still works for local development, with a loud warning.
- **Fail-closed safety checks.** If the decision model times out or errors, risky actions wait for your confirmation instead of silently proceeding; every action is re-checked at execution time.
- **Private run logs.** `runs/` is created `0700` with `0600` files; the app's history redacts typed text to a character count.
- **Cost budgets.** Set `FREEFALL_MAX_TOTAL_TOKENS` / `FREEFALL_LIVE_TOKEN_BUDGET` to cap planner/live token spend per run or session.

## What you should know

- Screenshots of your screen are sent to the model provider you choose, and to the decision provider for risk and verification checks. Use a local server (`ollama:`, `lmstudio:`) if that is not acceptable.
- `runs/*.jsonl` contains the prompts, typed text and model output. Keep it private.
- Exclude apps from capture with `--exclude-app <bundle id>` (for example a password manager).
- Grant Screen Recording, Accessibility and Input Monitoring only to the terminal you run it from.
