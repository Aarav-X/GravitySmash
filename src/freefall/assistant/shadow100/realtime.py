"""Isolated, synchronous voice policy. No executor, microphone or network."""
from dataclasses import dataclass
from itertools import count
import re
from threading import Lock, Event
from time import monotonic
from .engine import Result, norm, EXTRA

# Reviewed forms only. Never split arbitrary names such as OpenAI or OpenOffice.
MERGED = {"openclaude": "Claude", "openblackboard": "blackboard",
          "opensafari": "Safari", "openfirefox": "Firefox"}
ASK = {"opencord": "Claude", "open cord": "Claude", "open cloud": "Claude"}
POLITE = re.compile(r"^(?:(?:can|could|would) you |would you mind |please )?(?:please )?")
VERB = re.compile(r"^(?:start up|start|show me|bring me to|take me into|pop open|fire up|"
                  r"jump to|switch over to|head to|go into|open up|launch|open|pull up|"
                  r"bring up|switch to|take me to|go to|load up|boot up|get up) (.+)$")
MODIFIER = re.compile(r"\b(on|in|at|with|from|into|using|monitor|display|screen|fullscreen|window|also|plus|instead|to|and|or|then)\b")


class Policy:
    def __init__(self, engine):
        self.engine = engine
        self.reviewed = {key: target for key, target in MERGED.items()
                         if engine.names.get(norm(target)) == {target}}
        self.ask = {key: target for key, target in ASK.items()
                    if engine.names.get(norm(target)) == {target}}
        self.variations = {}
        for key, target in engine.phrases.items():
            if key.startswith("open ") and target.startswith("open "):
                name = key[5:]
                if name not in engine.names and norm(target[5:]) in engine.names:
                    self.variations[name] = target

    def clean(self, text):
        if not text or len(text) > 300 or not text.isprintable():
            return ""
        s = norm(text)
        for prefix in self.engine.prefixes:
            if s.startswith(prefix) and s[len(prefix):len(prefix)+1] in (" ", ".", ",", "-", ":", "!"):
                return s[len(prefix):].lstrip(" ,:.!-")
        return s

    def resolve(self, text):
        s = self.clean(text)
        if not s or s.startswith("type "):
            return Result("pass", "protected")
        if s in self.engine.phrases:
            return Result("match", "phrase", self.engine.phrases[s])
        if s.endswith("?") and s.startswith(("can you ", "would you ", "could you ")):
            s = s[:-1].rstrip()
        s = POLITE.sub("", s, count=1).removesuffix(" please").rstrip(",")
        if s in self.reviewed and s not in self.engine.names:
            return Result("match", "reviewed", "open " + self.reviewed[s])
        if s in self.ask and s not in self.engine.names and s[5:] not in self.engine.names:
            return Result("clarify", "heard", suggestions=(self.ask[s],))
        m = VERB.fullmatch(s)
        if not m:
            return Result("pass", "unsupported")
        key = m[1]
        if key not in self.engine.names:
            key = re.sub(r"^(?:my|the) ", "", key)
        if EXTRA.search(key) or (key not in self.engine.names and MODIFIER.search(key)):
            return Result("pass", "complex")
        if key in self.variations:
            return Result("match", "variation", self.variations[key])
        if key in self.engine.names:
            return Result("match", "name", "open " + next(iter(self.engine.names[key])))
        if key.startswith(("my ", "the ")):
            return Result("pass", "unsupported")
        return self.engine.resolve("open " + key)
