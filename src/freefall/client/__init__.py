"""Freefall clients for Windows and Linux.

A client is the part of Freefall that sits on the user's desktop: it captures
one target app, streams its frames to the brain (`freefall serve`) and runs
the commands the brain sends back. It speaks the same protocol as the macOS
app (`app/Sources/FreefallCore/Protocol.swift`).

    plan.py      what may be captured, as pure functions (the privacy rule)
    frames.py    composing, change detection and freshness, pure Pillow
    session.py   the protocol: frames up, commands down, every line acknowledged
    win/         Windows: window lookup and per-window capture (ctypes only)

The session and the capture plan have no OS calls in them, so they are tested
offline on every platform with synthetic windows and frames.
"""
