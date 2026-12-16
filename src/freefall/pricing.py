"""Local list-price estimates, not provider invoices."""

from __future__ import annotations

from urllib.parse import urlsplit

from .config import _is_loopback

# $ per 1M tokens, from research/08-pricing.md (paid tier, 2026-12-14).
# Keys: in_text, in_audio, in_image, out_text, out_audio.
PRICES: dict[str, dict[str, float]] = {
    "gemini-4-live": dict(in_text=0.75, in_audio=3.00, in_image=1.00, out_text=4.50, out_audio=12.00),
    "gpt-realtime-2.1": dict(in_text=4.00, in_audio=32.00, in_image=5.00, out_text=24.00, out_audio=64.00),
    "gpt-realtime-2.1-mini": dict(in_text=0.60, in_audio=10.00, in_image=0.80, out_text=2.40, out_audio=20.00),
    "qwen3.8-omni-flash-realtime": dict(in_text=0.23, in_audio=0.93, in_image=0.23, out_text=0.70, out_audio=1.87),
    # planner and helper models
    "gemini-3.5-flash-lite": dict(in_text=0.30, in_audio=0.30, in_image=0.30, out_text=2.50, out_audio=2.50),
    "gemini-3.1-flash-lite": dict(in_text=0.25, in_audio=0.50, in_image=0.25, out_text=1.50, out_audio=1.50),
    "gpt-6-luna": dict(in_text=0.10, in_audio=0.10, in_image=0.10, out_text=0.50, out_audio=0.50),
}


def planner_cost_usd(spec: str, inputs: int | None, outputs: int | None, *, base_url: str = "") -> float | None:
    """Estimate a text/image planner turn only when aggregate counts suffice."""
    vendor, _, model = spec.partition(":")
    if vendor in {"fake", "chatgpt", "codex"}:
        return 0.0
    if vendor in {"ollama", "lmstudio", "vllm"} and not model.endswith(("-cloud", ":cloud")):
        try:
            if _is_loopback(urlsplit(base_url).hostname):
                return 0.0
        except ValueError:
            return None
    # A proxy can serve the same model name at a different price.
    if (vendor, model) not in {
        ("openai", "gpt-6-luna"),
        ("gemini", "gemini-3.5-flash-lite"),
        ("gemini", "gemini-3.1-flash-lite"),
    }:
        return None
    if type(inputs) is not int or type(outputs) is not int or inputs < 0 or outputs < 0:
        return None
    price = PRICES[model]
    if price["in_text"] != price["in_image"]:
        return None
    return round((inputs * price["in_text"] + outputs * price["out_text"]) / 1e6, 9)
