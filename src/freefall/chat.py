"""Interactive terminal session (`freefall chat`).

Gives CLI, Windows and Linux users a smooth multi-turn prompt without retyping
flags on every task, while preserving quotes and keeping dry-run as the default.
"""

from __future__ import annotations

import argparse
from typing import Callable

from . import __version__
from .config import load_config

HELP_TEXT = """Commands:
  /help                  show this help
  /mode dry-run|live     switch mode (dry-run is default; live asks to confirm)
  /model <vendor:model>  change planner model for this session
  /doctor                run freefall doctor
  /notes                 list per-app notes
  /history               show tasks entered in this session
  /quit                  exit (or Ctrl+D / Ctrl+C)"""


def run_chat(
    args,
    *,
    prompt: Callable[[str], str] = input,
    runner: Callable[[argparse.Namespace], int] | None = None,
    doctor_fn: Callable[[argparse.Namespace], int] | None = None,
    notes_fn: Callable[[argparse.Namespace], int] | None = None,
) -> int:
    """Interactive REPL around `freefall run`."""
    from . import cli

    run_task = runner or cli.cmd_run
    run_doctor = doctor_fn or cli.cmd_doctor
    run_notes = notes_fn or cli.cmd_notes

    cfg = load_config(
        getattr(args, "config", None),
        {"provider": getattr(args, "provider", None), "decider": getattr(args, "decider", None)},
    )
    provider = cfg.provider
    decider = cfg.decider
    live = bool(getattr(args, "live", False))
    history: list[str] = []

    print(f"freefall {__version__} chat  (mode={'LIVE' if live else 'dry-run'}, provider={provider})")
    print("Type a task, or /help for commands. Esc twice stops a running task.")
    if not cli._vendor_has_key(cfg, provider):
        print("Note: no API key found for this provider yet. Run `freefall init` or `/model fake:demo` to try offline.")

    while True:
        badge = "LIVE" if live else "dry-run"
        try:
            line = prompt(f"\nfreefall [{badge}]> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nbye")
            return 0
        if not line:
            continue

        if line.startswith("/"):
            parts = line.split(maxsplit=1)
            cmd = parts[0].lower()
            rest = parts[1].strip() if len(parts) > 1 else ""
            if cmd in {"/quit", "/exit", "/q"}:
                print("bye")
                return 0
            if cmd in {"/help", "/?"}:
                print(HELP_TEXT)
                continue
            if cmd == "/history":
                if not history:
                    print("no tasks in this session yet")
                else:
                    for i, item in enumerate(history, 1):
                        print(f"  {i}. {item}")
                continue
            if cmd == "/mode":
                if rest == "dry-run":
                    live = False
                    print("mode set to dry-run (nothing will be clicked or typed)")
                elif rest == "live":
                    confirm = prompt("LIVE mode controls your mouse and keyboard. Type 'live' to confirm: ").strip()
                    if confirm == "live":
                        live = True
                        print("mode set to LIVE (Esc twice stops everything)")
                    else:
                        print("stayed in dry-run")
                else:
                    print("usage: /mode dry-run | /mode live")
                continue
            if cmd == "/model":
                if not rest or ":" not in rest:
                    print(f"current model: {provider}  (usage: /model vendor:model)")
                else:
                    provider = rest
                    print(f"planner model set to {provider}")
                continue
            if cmd == "/doctor":
                doc_args = argparse.Namespace(
                    config=getattr(args, "config", None),
                    key_env=getattr(args, "key_env", None),
                    display=getattr(args, "display", None),
                    exclude_app=getattr(args, "exclude_app", None),
                    capture_backend=getattr(args, "capture_backend", "auto"),
                    ping=False,
                    ping_spec=None,
                    stt=None,
                    stt_language=None,
                    json=False,
                    fix=False,
                )
                run_doctor(doc_args)
                continue
            if cmd == "/notes":
                notes_args = argparse.Namespace(
                    config=getattr(args, "config", None),
                    json=False,
                    notes_cmd="list",
                )
                run_notes(notes_args)
                continue
            print(f"unknown command {cmd!r}; type /help")
            continue

        history.append(line)
        run_args = argparse.Namespace(
            config=getattr(args, "config", None),
            key_env=getattr(args, "key_env", None),
            display=getattr(args, "display", None),
            exclude_app=getattr(args, "exclude_app", None),
            capture_backend=getattr(args, "capture_backend", "auto"),
            provider=provider,
            decider=decider,
            text=line,
            voice=False,
            voice_file=None,
            stt=getattr(args, "stt", None),
            stt_language=getattr(args, "stt_language", None),
            dry_run=not live,
            live=live,
            yes_live=live,
            max_turns=getattr(args, "max_turns", None),
            fps=getattr(args, "fps", None),
            runs_dir=getattr(args, "runs_dir", None),
            no_tap=getattr(args, "no_tap", False),
            no_confirm=False,
            quiet=getattr(args, "quiet", False),
        )
        run_task(run_args)
