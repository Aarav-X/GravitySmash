"""Tamil and Tanglish (romanized Tamil) phrases for instant commands.

Each exact phrase maps to the English phrase it means, and instant.match()
runs that English phrase through its own grammar. So a Tamil request gets
the same intent, the same browser-only rule, the same repeat window and the
same safety gate as the English one, and nothing new can be executed here.

    கீழே ஸ்க்ரோல் பண்ணு | keela scroll pannu      -> scroll down
    பின்னாடி போ | pinnadi po                     -> go back       (browser only)
    புது டேப் | pudhu tab open pannu              -> new tab       (browser only)
    அன்டூ பண்ணு | undo pannu                     -> undo
    டபுள் கிளிக் பண்ணு | double click pannu       -> double click

Matching is by whole phrase only, after Unicode NFC, lowercasing and
collapsing whitespace. A trailing polite verb ("pannu", "pannunga",
"பண்ணுங்க", "செய்") is optional. Anything longer ("keela scroll panni
mail open pannu") is not matched and goes to the model as before.
"""

from __future__ import annotations

import re
import unicodedata

# Optional "do it" verbs that close a Tamil request: pannu (colloquial),
# sei (formal), with their polite forms.
_DO = (
    r"(?:\s+(?:pannu|pannunga|pannungo|panu|panunga|sei|seyyi|seyyu|seiyu|seiyunga|seyyunga"
    r"|பண்ணு|பண்ணுங்க|பண்ணுங்கள்|செய்|செய்யு|செய்யுங்க|செய்யுங்கள்))?"
)
# Optional "open" verb: thira (திற), or the English loanword with pannu.
_OPEN = r"(?:\s+(?:thira|thiravu|thirangal|திற|திறங்க|திறக்கவும்|open(?:\s+pannu(?:nga)?)?))?"
_GO = r"\s*(?:po|poo|pongal|ponga|போ|போங்க|போங்கள்)"

_SCROLL_W = r"(?:scroll|ஸ்க்ரோல்|ஸ்கிரோல்)"
_TAB_W = r"(?:tab|டேப்|டாப்)"
_CLICK_W = r"(?:click|கிளிக்|க்ளிக்)"
_PAGE_W = r"(?:page|பக்கம்|பேஜ்)"

# (English phrase instant.match understands, Tamil/Tanglish pattern)
_PHRASES: tuple[tuple[str, str], ...] = (
    # Scroll. "keela/kizhe" = down, "mela/mele" = up.
    ("scroll down", rf"(?:keela|keezha|kizhe|kizhae|keezhe|கீழே|கீழ)\s+{_SCROLL_W}{_DO}|{_SCROLL_W}\s+down{_DO}"),
    ("scroll up", rf"(?:mela|mele|melae|maela|மேலே|மேல)\s+{_SCROLL_W}{_DO}|{_SCROLL_W}\s+up{_DO}"),
    ("scroll down a little", rf"(?:konjam|கொஞ்சம்)\s+(?:keela|keezha|kizhe|கீழே)\s+{_SCROLL_W}{_DO}"),
    ("scroll up a little", rf"(?:konjam|கொஞ்சம்)\s+(?:mela|mele|மேலே)\s+{_SCROLL_W}{_DO}"),
    # Pages. "adutha" = next, a page down within the repeat rules of "next page".
    ("next page", rf"(?:adutha|aduththa|அடுத்த)\s+{_PAGE_W}"),
    ("page up", rf"(?:munthaya|mundhaya|munthina|முந்தைய)\s+{_PAGE_W}"),
    # Repeat the last scroll (only within 15 s of one, as in English).
    ("again", r"marupadiyum|marubadiyum|thirumbavum|மறுபடியும்|திரும்பவும்"),
    ("a little more", r"(?:innum|inum|இன்னும்)\s+(?:konjam|கொஞ்சம்)"),
    # Browser shortcuts (browser only, as in English).
    ("go back", rf"(?:pinnadi|pinnaadi|pinnal|பின்னாடி|பின்னால்|பின்னே){_GO}|back\s+(?:po|poo|ponga)"),
    ("go forward", rf"(?:munnadi|munnaadi|munnal|முன்னாடி|முன்னால்|முன்னே){_GO}|forward\s+(?:po|poo|ponga)"),
    ("reload", rf"(?:reload|refresh|ரீலோட்|ரிஃப்ரெஷ்|ரெஃப்ரெஷ்){_DO}"),
    ("new tab", rf"(?:pudhu|puthu|pudu|புது|புதிய)\s+{_TAB_W}{_OPEN}"),
    ("find on this page", r"(?:indha|intha|இந்த)\s+(?:page\s*(?:la|le|il)|பக்கத்தில்|பேஜ்ல|பேஜில்)\s+(?:thedu|theadu|தேடு)"),
    # Global.
    ("undo", rf"(?:undo|அன்டூ|அண்டூ){_DO}|செயல்தவிர்"),
    ("next tab", rf"(?:adutha|aduththa|அடுத்த)\s+{_TAB_W}(?:ku\s+po|க்கு\s+போ)?"),
    ("previous tab", rf"(?:munthaya|mundhaya|munthina|முந்தைய)\s+{_TAB_W}(?:ku\s+po|க்கு\s+போ)?"),
    ("zoom in", rf"zoom\s+in{_DO}|(?:perisakku|perisaakku|பெரிதாக்கு|பெரிசாக்கு)"),
    ("zoom out", rf"zoom\s+out{_DO}|(?:chinnadhakku|chinnathakku|சிறிதாக்கு|சின்னதாக்கு)"),
    # Click at the pointer. "inga" = here.
    ("double click", rf"(?:double|டபுள்)\s*{_CLICK_W}{_DO}|(?:rendu\s+thadava|ரெண்டு\s+தடவ)\s+{_CLICK_W}{_DO}"),
    ("right click", rf"(?:right|ரைட்)\s*{_CLICK_W}{_DO}"),
    ("click", rf"(?:(?:inga|ingae|இங்க|இங்கே)\s+)?{_CLICK_W}{_DO}"),
)

_COMPILED = tuple((english, re.compile(rf"^(?:{rx})$", re.I)) for english, rx in _PHRASES)


def normalize(text: str) -> str:
    """NFC, lowercase, one space between words, no trailing sentence punctuation."""
    s = unicodedata.normalize("NFC", text).lower()
    s = re.sub(r"\s+", " ", s).strip().rstrip(" .!।").strip()
    return s


def to_english(text: str) -> str | None:
    """The English instant phrase a Tamil or Tanglish request means, or None."""
    if not isinstance(text, str) or len(text) > 80:
        return None
    s = normalize(text)
    if not s:
        return None
    for english, rx in _COMPILED:
        if rx.match(s):
            return english
    return None
