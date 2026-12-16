"""Cohere Transcribe 2 and Nano on the local CPU.

The pinned melser bundles describe their frontend and cached decoder in
FORMAT.md. Only data and ONNX graphs are loaded from the model directory.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np
    import onnxruntime as ort


def _vocabulary(tokenizer: dict) -> dict[int, bytes]:
    """Keep fallback bytes together until a whole UTF-8 character is available."""
    special = {item["id"] for item in tokenizer["added_tokens"] if item["special"]}
    pieces = {}
    for token, index in tokenizer["model"]["vocab"].items():
        if index in special:
            pieces[index] = b""
        elif len(token) == 6 and token.startswith("<0x") and token.endswith(">"):
            pieces[index] = bytes.fromhex(token[3:5])
        else:
            pieces[index] = token.replace("▁", " ").encode()
    return pieces


class CohereTranscribe:
    def __init__(self, folder: Path, options: ort.SessionOptions):
        import numpy as np
        import onnxruntime as ort

        def session(name: str) -> ort.InferenceSession:
            return ort.InferenceSession(
                str(folder / name / "model.onnx"), sess_options=options, providers=["CPUExecutionProvider"]
            )

        self.config = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        self.vocab = _vocabulary(json.loads((folder / "tokenizer.json").read_text(encoding="utf-8")))
        tables = np.fromfile(folder / "frontend.f32", dtype="<f4")
        n = self.config["window_size"]
        self.window = tables[:n]
        self.filters = tables[n:].reshape(self.config["feature_bins"], -1)
        self.encoder = session("encoder")
        self.cache_init = session("cache_init")
        self.decoder = session("decoder")
        # Nano has four decoder layers, the full model eight. Use graph order
        # for both the initial cross-attention cache and each step's new state.
        self.cross_names = ["input." + node.name for node in self.cache_init.get_outputs()]
        self.empty_cache = {
            "input." + node.name.removeprefix("output."): np.empty(
                (1, int(node.shape[1]), 0, int(node.shape[3])), dtype=np.float32
            )
            for node in self.decoder.get_outputs()[1:]  # first output is logits
        }

    def _features(self, wave: np.ndarray) -> dict[str, np.ndarray]:
        """Per-utterance log-mel normalization excludes the final padded frame."""
        import numpy as np

        cfg = self.config
        noise = np.random.default_rng(len(wave)).standard_normal(len(wave), dtype=np.float32)
        signal = wave + cfg["dither"] * noise
        signal[1:] -= cfg["preemphasis"] * signal[:-1]
        hop = cfg["hop_size"]
        count = len(signal) // hop
        padded = np.pad(signal, len(self.window) // 2)
        frames = np.lib.stride_tricks.sliding_window_view(padded, len(self.window))[::hop][:count]
        power = np.abs(np.fft.rfft(frames * self.window, n=cfg["fft_size"])) ** 2
        mel = np.log(power @ self.filters.T + 2**-24)
        features = np.zeros((1, count + 1, len(self.filters)), dtype=np.float32)
        features[0, :count] = (mel - mel.mean(axis=0)) / (mel.std(axis=0, ddof=1) + 1e-5)
        mask = np.ones((1, count + 1), dtype=bool)
        mask[0, -1] = False
        return {"input_features": features, "input.attention_mask": mask}

    def _decode(self, wave: np.ndarray, prompt: list[int]) -> str:
        import numpy as np

        hidden, mask = self.encoder.run(None, self._features(wave))
        cross = self.cache_init.run(
            None, {"encoder_outputs.last_hidden_state": hidden, "encoder_outputs.attention_mask": mask}
        )
        inputs = {**self.empty_cache, "encoder_outputs.attention_mask": mask}
        inputs.update(zip(self.cross_names, cross, strict=True))
        # The decoder consumes one token at a time, including the prompt.
        # Cache state and language belong to this chunk only.
        tokens = prompt.copy()
        for i in range(self.config["max_length"] - 1):
            inputs["decoder_input_ids"] = np.array([[tokens[i]]], dtype=np.int64)
            logits, *present = self.decoder.run(None, inputs)
            inputs.update(zip(self.empty_cache, present, strict=True))
            if i + 1 < len(prompt):
                continue
            token = int(logits[0, -1].argmax())
            if token == self.config["eos_token_id"]:
                break
            tokens.append(token)
        return b"".join(self.vocab[t] for t in tokens[len(prompt) :]).decode(errors="replace").strip()

    def recognize(self, wave: np.ndarray, language_hint: str) -> str:
        """Split long requests at a quiet point in the last five seconds of each window."""
        import numpy as np

        cfg = self.config
        prompts = cfg["prompts"]
        prompt = prompts.get(language_hint, prompts["auto"])["verbatim"]
        limit = cfg["max_chunk_samples"]
        search = limit - cfg["boundary_search_samples"]
        width = cfg["energy_window_samples"]
        parts = []
        while len(wave):
            end = len(wave)
            if end > limit:
                energy = np.square(wave[search:limit]).reshape(-1, width).sum(axis=1)
                end = search + int(np.argmin(energy)) * width + width // 2
            chunk, wave = wave[:end], wave[end:]
            if len(chunk) >= 2 * cfg["hop_size"] and chunk.any():
                parts.append(self._decode(chunk, prompt))
        return " ".join(filter(None, parts))
