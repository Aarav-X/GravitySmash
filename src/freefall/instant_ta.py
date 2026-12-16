"""Tamil and Tanglish (romanized Tamil) phrases for instant commands.

Each exact phrase maps to the English phrase it means, and instant.match()
runs that English phrase through its own grammar. So a Tamil request gets
the same intent, the same browser-only rule, the same repeat window and the
same safety gate as the English one, and nothing new can be executed here.

    கீழே ஸ்க்ரோல் பண்ணு | keela scroll pannu      -> scroll down
    3 thadava keela scroll pannu                 -> scroll down 3
    rendu page keela | ara page mela             -> scroll down 2 pages | scroll up half a page
    பின்னாடி போ | pinnadi po                     -> go back       (browser only)
    புது டேப் | pudhu tab open pannu              -> new tab       (browser only)
    அன்டூ பண்ணு | undo pannu                     -> undo
    டபுள் கிளிக் பண்ணு | double click pannu       -> double click
    chrome open pannu | Safari-a thira           -> open Chrome | open Safari
    enter press pannu | cmd+s அமுக்கு             -> press enter | press cmd+s
    "vanakkam" nu type pannu                     -> type "vanakkam"   (quoted text only)

Tamil puts the verb last ("Chrome open pannu"), so open, press and type are
matched in that order. Matching is by whole phrase only, after Unicode NFC
and collapsing whitespace, ignoring case. A trailing polite verb ("pannu",
"pannunga", "பண்ணுங்க", "செய்") is optional. Anything longer ("keela scroll
panni mail open pannu") is not matched and goes to the model as before.
"""

from __future__ import annotations

import re
import unicodedata

# Optional "do it" verbs that close a Tamil request: pannu (colloquial),
# sei (formal), with their polite forms.
_DO_WORDS = (
    r"pannu|pannunga|pannungo|panu|panunga|sei|seyyi|seyyu|seiyu|seiyunga|seyyunga"
    r"|பண்ணு|பண்ணுங்க|பண்ணுங்கள்|செய்|செய்யு|செய்யுங்க|செய்யுங்கள்"
)
_DO = rf"(?:\s+(?:{_DO_WORDS}))?"
# Optional "open" verb: thira (திற), or the English loanword with pannu.
_OPEN = rf"(?:\s+(?:thira|thiravu|thirangal|திற|திறங்க|திறக்கவும்|open(?:\s+(?:{_DO_WORDS}))?))?"
_GO = r"\s*(?:po|poo|pongal|ponga|போ|போங்க|போங்கள்)"

_SCROLL_W = r"(?:scroll|scrol|ஸ்க்ரோல்|ஸ்கிரோல்|ஸ்க்ரால்|ஸ்கிரால்)"
_TAB_W = r"(?:tab|டேப்|டாப்)"
_CLICK_W = r"(?:click|klik|கிளிக்|க்ளிக்)"
_PAGE_W = r"(?:page|பக்கம்|பேஜ்)"
_DOWN_W = r"(?:keela|keezha|kizhe|kizhae|keezhe|கீழே|கீழ)"
_UP_W = r"(?:mela|mele|melae|maela|மேலே|மேல)"
_TIMES_W = r"(?:thadava|thadavai|dhadava|vaati|murai|தடவை|தடவ|வாட்டி|முறை)"
_HALF_W = r"(?:ara|arai|அரை)"

# Counts as spoken: digits, Tanglish and Tamil number words.
_NUMBERS = {
    1: "onnu|oru|ondru|ஒன்னு|ஒரு|ஒன்று",
    2: "rendu|randu|irandu|ரெண்டு|இரண்டு",
    3: "moonu|munu|moondru|மூணு|மூன்று",
    4: "naalu|nalu|naangu|நாலு|நான்கு",
    5: "anju|anchu|ainthu|அஞ்சு|ஐந்து",
    6: "aaru|ஆறு",
    7: "ezhu|yezhu|ஏழு",
    8: "ettu|எட்டு",
    9: "ombodhu|onbathu|ஒன்பது",
    10: "pathu|paththu|பத்து",
}
_WORD_TO_NUMBER = {w: n for n, words in _NUMBERS.items() for w in words.split("|")}
_NUM = r"(?P<n>\d{1,2}|" + "|".join(sorted(_WORD_TO_NUMBER, key=len, reverse=True)) + ")"

# Words that mean the request has more than one step or names a place, so
# a Latin "<name> open pannu" is a task for the model, not an app name.
_NOT_A_NAME = frozenset(
    "panni pannitu pannittu apram aprom approm appuram apparam piragu aprm and then "
    "keela mela scroll click tab page po la le ku kku oda ah um".split()
)

# "Chrome-la" (in Chrome), "Chrome-ku" (to Chrome): a place, not the app to open.
_CASE_SUFFIX = re.compile(r"[-'’](?:la|le|il|ku|kku|oda|ode|um|ah|ல|லே|இல்|ல்|கு|க்கு|ஓட|ஓடு)$")

# (English template instant.match understands, Tamil/Tanglish pattern).
# Templates take the pattern's named groups: n (a count), name, keys, text.
_PHRASES: tuple[tuple[str, str], ...] = (
    # Scroll by notches: "3 thadava keela scroll pannu", "keela 3 thadava scroll".
    ("scroll down {n}", rf"{_NUM}\s+{_TIMES_W}\s+{_DOWN_W}\s+{_SCROLL_W}{_DO}"),
    ("scroll down {n}", rf"{_DOWN_W}\s+{_NUM}\s+{_TIMES_W}\s+{_SCROLL_W}{_DO}"),
    ("scroll up {n}", rf"{_NUM}\s+{_TIMES_W}\s+{_UP_W}\s+{_SCROLL_W}{_DO}"),
    ("scroll up {n}", rf"{_UP_W}\s+{_NUM}\s+{_TIMES_W}\s+{_SCROLL_W}{_DO}"),
    # Scroll by pages: "rendu page keela", "ara page mela scroll pannu".
    ("scroll down {n} pages", rf"{_NUM}\s+{_PAGE_W}\s+{_DOWN_W}(?:\s+{_SCROLL_W})?{_DO}"),
    ("scroll up {n} pages", rf"{_NUM}\s+{_PAGE_W}\s+{_UP_W}(?:\s+{_SCROLL_W})?{_DO}"),
    ("scroll down half a page", rf"{_HALF_W}\s+{_PAGE_W}\s+{_DOWN_W}(?:\s+{_SCROLL_W})?{_DO}"),
    ("scroll up half a page", rf"{_HALF_W}\s+{_PAGE_W}\s+{_UP_W}(?:\s+{_SCROLL_W})?{_DO}"),
    # Scroll. "keela/kizhe" = down, "mela/mele" = up.
    ("scroll down", rf"{_DOWN_W}\s+{_SCROLL_W}{_DO}|{_SCROLL_W}\s+down{_DO}"),
    ("scroll up", rf"{_UP_W}\s+{_SCROLL_W}{_DO}|{_SCROLL_W}\s+up{_DO}"),
    ("scroll down a little", rf"(?:konjam|கொஞ்சம்)\s+{_DOWN_W}\s+{_SCROLL_W}{_DO}"),
    ("scroll up a little", rf"(?:konjam|கொஞ்சம்)\s+{_UP_W}\s+{_SCROLL_W}{_DO}"),
    # Pages. "adutha" = next, a page down within the repeat rules of "next page".
    ("next page", rf"(?:adutha|aduththa|அடுத்த)\s+{_PAGE_W}"),
    ("page up", rf"(?:munthaya|mundhaya|munthina|முந்தைய)\s+{_PAGE_W}"),
    # Repeat the last scroll (only within 15 s of one, as in English).
    ("again", r"marupadiyum|marubadiyum|thirumbavum|மறுபடியும்|திரும்பவும்"),
    ("a little more", r"(?:innum|inum|இன்னும்)\s+(?:konjam|கொஞ்சம்)"),
    # Browser shortcuts (browser only, as in English).
    ("go back", rf"(?:pinnadi|pinnaadi|pinnal|பின்னாடி|பின்னால்|பின்னே){_GO}|back{_GO}"),
    ("go forward", rf"(?:munnadi|munnaadi|munnal|முன்னாடி|முன்னால்|முன்னே){_GO}|forward{_GO}"),
    ("reload", rf"(?:reload|refresh|ரீலோட்|ரிஃப்ரெஷ்|ரெஃப்ரெஷ்){_DO}"),
    ("new tab", rf"(?:pudhu|puthu|pudu|புது|புதிய)\s+{_TAB_W}{_OPEN}"),
    (
        "find on this page",
        r"(?:indha|intha|இந்த)\s+(?:page[-\s]?(?:la|le|il|ல|லே|இல்)|பக்கத்தில்|பேஜ்ல|பேஜில்)\s+(?:thedu|theadu|தேடு)",
    ),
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
    # Verb last. Open: a Latin app name, optionally with the object suffix
    # "-a"/"-ai" ("Chrome-a thira"), then open/thira.
    (
        "open {name}",
        r"(?P<name>[a-z0-9][a-z0-9 .&+~/-]{0,40}?)(?:[-'’](?:a|aa|ah|ai|ya|va|ஐ|ய|அ|ஆ|வ|யை|வை))?\s+"
        r"(?:open(?:\s+(?:pannu|pannunga|panu|பண்ணு|பண்ணுங்க|செய்))?|thira|thiravu|thiranga|thirangal|திற|திறங்க|திறக்கவும்)",
    ),
    # Press: a key chord the English grammar's key parser must accept.
    (
        "press {keys}",
        r"(?P<keys>[a-z0-9+][a-z0-9+ ]{0,29}?)(?:\s+(?:key|keys|கீ))?\s+"
        rf"(?:press|azhuthu|azhuththu|amukku|அழுத்து|அமுக்கு)(?:\s+(?:{_DO_WORDS}))?",
    ),
    # Type: quoted text only, so the boundary of what is typed is never a guess.
    (
        "type {text}",
        r"(?P<text>\"[^\"\n]+\"|“[^”\n]+”)\s*(?:nu|nnu|endru|ன்னு|னு|என்று)?\s*"
        rf"(?:type|டைப்)(?:\s+(?:{_DO_WORDS}))?",
    ),
)

_COMPILED = tuple((english, re.compile(rf"^(?:{rx})$", re.I)) for english, rx in _PHRASES)


def normalize(text: str) -> str:
    """NFC, one space between words, no trailing sentence punctuation. Case is kept."""
    s = unicodedata.normalize("NFC", text)
    s = re.sub(r"\s+", " ", s).strip().rstrip(" .!।").strip()
    return s


def _fill(english: str, groups: dict[str, str | None]) -> str | None:
    values: dict[str, str] = {}
    if (n := groups.get("n")) is not None:
        count = int(n) if n.isdigit() else _WORD_TO_NUMBER.get(n.lower())
        if not count:
            return None
        values["n"] = str(count)
    if (name := groups.get("name")) is not None:
        words = name.lower().split()
        if not words or len(words) > 3 or any(w in _NOT_A_NAME or _CASE_SUFFIX.search(w) for w in words):
            return None
        values["name"] = name.strip()
    if (keys := groups.get("keys")) is not None:
        values["keys"] = keys.strip()
    if (text := groups.get("text")) is not None:
        values["text"] = text
    return english.format(**values)


def to_english(text: str) -> str | None:
    """The English instant phrase a Tamil or Tanglish request means, or None."""
    if not isinstance(text, str) or len(text) > 200:
        return None
    s = normalize(text)
    if not s:
        return None
    for english, rx in _COMPILED:
        if m := rx.match(s):
            return _fill(english, m.groupdict())
    return None
