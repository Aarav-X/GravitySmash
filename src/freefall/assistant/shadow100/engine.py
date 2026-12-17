"""Pure transcript resolver. No execution, model calls, or Freefall imports."""
from collections import defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
import re


@dataclass(frozen=True)
class Result:
    status: str  # match, clarify, pass
    reason: str
    command: str | None = None  # canonical text for downstream validation only
    suggestions: tuple[str, ...] = ()


def norm(s):
    return " ".join(s.casefold().split()).strip(" .,!")


def sound(word):
    """English Soundex-style key, used only to suggest candidates."""
    prev = ""
    digits = ""
    for ch in word:
        code = next((str(i) for i, group in enumerate(
            ("bfpv", "cgjkqsxz", "dt", "l", "mn", "r"), 1) if ch in group), "")
        if prev and code and code != prev:
            digits += code
        prev = code or "-"
    return word[0] + digits[:3]


def deletions(word):
    return {word} | {word[:i] + word[i+1:] for i in range(len(word))}


def near(a, b):
    if len(a) != len(b):
        return abs(len(a)-len(b)) == 1 and bool(deletions(a) & deletions(b))
    diff = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
    if len(diff) == 1:
        return True
    if len(diff) == 2:
        i, j = diff
        return j == i+1 and a[i] == b[j] and a[j] == b[i]
    return False


OPEN = re.compile(
    r"(?:(?:can|could|would) you )?(?:please )?"
    r"(?:open up|open|launch|bring up|pull up|switch to|take me to|go to|load up|boot up|get up)"
    r" (.+?)(?:,? please)?"
)
EXTRA = re.compile(r"\b(and|or|then|except|without|instead|after|before|unless|if|don't|not|never|but)\b")


class Engine:
    @classmethod
    def load(cls, directory):
        def read(name):
            return json.loads((Path(directory) / (name + ".json")).read_text())
        return cls(read("applications"), read("aliases"))

    def __init__(self, apps, aliases):
        self.prefixes = sorted({p.casefold().strip() for p in aliases["prefixes"]}, key=len, reverse=True)
        self.names = defaultdict(set)
        self.compact = defaultdict(set)
        self.edits = defaultdict(set)
        self.sounds = defaultdict(set)
        self.phrases = {}

        def add(label, canonical):
            key = norm(label)
            if not key or not key.isprintable() or len(key) > 100:
                raise ValueError("Invalid alias")
            self.names[key].add(canonical)
            flat = key.replace(" ", "")
            self.compact[flat].add(canonical)
            if flat.isascii() and flat.isalpha() and len(flat) >= 4:
                self.sounds[sound(flat)].add(canonical)
                for variant in deletions(flat):
                    self.edits[variant].add(flat)

        for app in apps:
            add(app, app)
        for app, words in aliases["applications"].items():
            if app not in apps or not isinstance(words, list):
                raise ValueError(app)
            for word in words:
                add(word, app)
        for group in ("folders", "websites"):
            for label in aliases.get(group, {}):
                add(label, label)
        for label, words in aliases.get("object_aliases", {}).items():
            if len(self.names.get(norm(label), ())) != 1 or not isinstance(words, list):
                raise ValueError(label)
            for word in words:
                add(word, next(iter(self.names[norm(label)])))
        for phrase, target in aliases["phrases"].items():
            key = norm(phrase)
            if not key or key in self.phrases or not target.isprintable():
                raise ValueError(phrase)
            self.phrases[key] = target
        if any(len(values) > 1 for values in self.names.values()):
            raise ValueError("Conflicting exact aliases")

    def resolve(self, text):
        if not text or len(text) > 300 or not text.isprintable():
            return Result("pass", "invalid")
        s = norm(text)
        for prefix in self.prefixes:
            if s.startswith(prefix) and s[len(prefix):len(prefix)+1] in (" ", ",", ":", ".", "!", "-"):
                s = s[len(prefix):].lstrip(" ,:.!-")
                break
        if s.startswith("type "):
            return Result("pass", "dictation")
        if s in self.phrases:
            return Result("match", "phrase", self.phrases[s])
        if s.endswith("?") and s.startswith(("could you ", "can you ", "would you ")):
            s = s[:-1].rstrip()
        m = OPEN.fullmatch(s)
        if not m:
            return Result("pass", "unsupported")
        key = m[1]
        if EXTRA.search(key) or not re.fullmatch(r"[\w +&'-]{1,100}", key):
            return Result("pass", "complex")
        if key not in self.names:
            key = re.sub(r"^(my|the) ", "", key)
        if key in self.names:
            return Result("match", "name", "open " + next(iter(self.names[key])))
        shortcut = self.phrases.get(key, "")
        if shortcut.startswith("open "):
            return Result("match", "shortcut", shortcut)
        flat = key.replace(" ", "")
        if not flat.isascii() or not flat.isalpha() or len(flat) < 4:
            return Result("clarify", "unknown")
        options = self.compact.get(flat, set())
        reason = "spacing"
        if not options:
            words = set().union(*(self.edits.get(v, ()) for v in deletions(flat)))
            options = {name for w in words if near(w, flat) for name in self.compact[w]}
            reason = "spelling"
        if not options:
            options = self.sounds.get(sound(flat), set())
            reason = "phonetic" if options else "unknown"
        return Result("clarify", reason, suggestions=tuple(sorted(options)[:3]))
