"""Generate streaming-intent examples for Slack from templates.

Writes data/{train,valid,test_template}.jsonl. Test uses people, channels and messages that never appear in
training, so it measures whether the model copies and segments new text instead of memorising it.

Every label must be decidable from the words heard so far: `check_prefix_consistency` fails the run if two
examples share a prefix but disagree on the action for its last word.
"""
from __future__ import annotations

import json
import random
import re
import sys
from pathlib import Path

from grammar import END, HOLD, Example, compile_markup, resolve_person, run

# Sidebar buttons and what people call them. "^" marks the deciding word when it is not the last one.
NAV_OBJECTS = {
    "Threads": ["threads", "my threads", "the threads^ view", "thread^ view"],
    "Activity": ["activity", "my activity", "the activity^ tab", "notifications", "my notifications", "mentions",
                 "my mentions", "alerts", "my alerts"],
    "Later": ["later", "the later^ list", "saved^ items", "my saved^ items", "my saved^ messages", "saved",
              "my saved^ stuff", "bookmarks", "my bookmarks", "the bookmarks"],
    "DMs": ["DMs", "my DMs", "direct^ messages", "my direct^ messages", "private^ messages", "my private^ messages"],
    "Home": ["home", "the home^ screen", "home^ view"],
    "Drafts & sent": ["drafts", "my drafts", "sent^ messages", "my sent^ messages", "unsent^ messages",
                      "the drafts^ folder", "outbox", "my outbox"],
    "Huddles": ["huddles", "the huddles", "huddle", "a huddle"],
    "Directories": ["the directory", "directory", "the people^ directory", "the member^ list", "the people^ list"],
    "History": ["history", "my history", "recently^ viewed", "what I viewed recently", "my recent^ conversations"],
    "New message": ["a new message", "new message", "a blank message"],
}
NAV_VERBS = ["open", "show", "show me", "go to", "check", "take me to", "pull up", "bring up", "jump to",
             "switch to", "I want to see", "let's see", "let me see", "can you open", "open up"]
NAV_FIXED = {  # phrases that are not verb + object
    "Back": ["go back>", "back one", "take me back>", "previous page", "back a page", "the previous screen",
             "take me back to the previous page", "go back to the last page", "go back to where I was"],
    "Forward": ["go forward>", "forward one", "next page"],
    "Home": ["go home", "head home"],
}
NAV = list(NAV_OBJECTS) + ["Back", "Forward"]
# A phrase ending in ">" may still continue ("go back to general"): its click lands on the next word.
NAV_EXTRA = ["More", "Search"]  # on screen, never asked for in these templates

PEOPLE_TRAIN = ["Ragnar Hansen", "Anna Berg", "Jonas Lie", "Ingrid Dahl", "Lars Moen", "Sara Khan", "Tom Riis",
                "Maja Holm", "Erik Strand", "Nora Vik", "Kari Lund", "Ola Nygaard", "Emma Solberg", "Henrik Aas",
                "Sofie Brekke", "Martin Lunde", "Julie Haug", "Mats Eide", "Ida Fossum", "Amir Rahimi", "Leah Cohen",
                "Marco Rossi", "Yuki Tanaka", "Chloe Martin", "Daniel Park", "Fatima Ali", "Oskar Berg", "Hanne Moe"]
PEOPLE_TEST = ["Sindre Bakke", "Thea Lindqvist", "Victor Olsen", "Priya Nair", "Eirik Holt", "Mia Sandberg",
               "Lukas Weber", "Aisha Diallo", "Bjorn Tveit", "Elin Ruud"]
CHANNELS_TRAIN = ["general", "dev", "random", "design", "sales", "support", "marketing", "ops", "product updates",
                  "release notes", "customer success", "frontend", "backend", "hiring", "announcements", "data team"]
CHANNELS_TEST = ["infra", "growth", "mobile app", "finance", "security alerts", "partners"]

MESSAGES_TRAIN = [
    "I'll look into it right away", "sounds good", "thanks I'll check it out", "can you share the doc",
    "I'm on my way", "let's do it tomorrow", "good catch thanks", "I'll have it ready by lunch", "no problem",
    "no worries take your time", "sorry for the delay", "and one more thing the build is green", "great work everyone",
    "I'm running a few minutes late", "can we move the meeting", "looks good to me", "I'll call you later",
    "the deploy is done", "did you see the email from the client", "yes that works for me", "I'll review it today",
    "then we can ship it", "actually I think it's fine", "could you take a look when you have time",
    "happy to help", "I'm not sure but I'll ask", "wait for my signal", "but only if it's urgent", "on it",
    "perfect see you then", "let me know if you need anything", "the numbers look better than last week",
    "I pushed a fix", "don't worry about it", "I'll be in the office tomorrow", "nice one",
    "can you ping me when it's done", "the client loved it", "we need to talk about the budget", "agreed",
    "I'm out sick today", "lunch at twelve", "ok thanks", "will do", "good morning everyone",
    "I'll join the call in five", "that's a great idea", "I can't make it today sorry", "the test is flaky again",
    "can you review my pull request", "almost done", "thank you so much", "I left a comment on the design",
]
MESSAGES_TEST = [
    "I'll get back to you this afternoon", "sure thing", "the server is back up", "sorry I missed your call",
    "let's catch up after standup", "no rush on this", "the invoice is paid", "can you share the slides",
    "I fixed the typo and pushed it", "then we're all set", "can't wait to see it", "it's merged",
    "I'm stuck on the login bug", "don't forget the demo at three", "actually let's skip it today",
    "great thanks for the quick answer", "I need ten more minutes", "the release is out", "be right there",
    "who owns the billing page",
]
CLAUSES_TRAIN = [
    "the build is green", "I pushed the fix", "the site is back up", "the server went down", "I'll be back later",
    "I'm heading home", "let me check with the team", "can you look at the logs", "I'll check it later",
    "it looks good", "we're all set", "the tests pass now", "I updated the doc", "the client called",
    "I'll ping you after lunch", "we can talk tomorrow", "I'm in a meeting", "I'll bring the charger",
    "the demo is at three", "I need more time", "it's on the shared drive", "I moved the file", "we shipped it",
    "the bug is back", "traffic is bad", "I'm almost there", "the numbers are up", "sales are down this week",
    "I'll back you up", "I'll look into it", "check the calendar", "it's in the thread", "the link is broken",
    "my laptop died", "I'll be online in ten", "we got the contract", "let's keep it short", "I owe you one",
    "it makes sense", "it works on my machine", "I'm free after four", "show me the draft first",
    "the meeting ran late", "I'll pick up lunch", "keep me posted", "the deploy is done", "I fixed the login bug",
    "I left early", "back in five", "we're down to two bugs", "turn it up a notch", "look at the second slide",
    "I'm working from home today", "the page loads faster now", "we should check the budget",
    "I'll send the deck tonight", "can you send me the notes", "send me a link when it's ready",
    "I already sent the invoice", "did you send the contract", "I can send the numbers after lunch",
]
CLAUSES_TEST = [
    "the backup finished", "I'll pick it up later", "the wifi is down again", "show them the new version",
    "I'm back home", "the price went up", "I looked at the draft", "check your inbox", "we'll wrap up at five",
    "the train is late", "I printed the slides", "she is out today", "the order shipped", "I'm heading back",
    "it's all done", "please send me the slides", "I sent you the draft",
]
JOINS = ["and", "but", "then", "so", "and also", "because", "and then"]
LEADS = ["and also", "actually", "don't forget", "no", "but", "then", "wait", "sorry", "also", "and",
         "actually no", "oh and", "I actually", "and I", "but I", "please don't", "no I", "actually I",
         "sorry I", "but don't", "then I"]
SLOTS = {
    "time": ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"],
    "day": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "tomorrow", "today"],
}
SLOT_MESSAGES = [("see you at {}", "time"), ("let's meet at {}", "time"), ("call me at {}", "time"),
                 ("the meeting is on {}", "day"), ("let's move it to {}", "day"), ("I'll be back at {}", "time"),
                 ("can we do it {}", "day"), ("the deadline is {}", "day"), ("lunch at {}", "time")]
COMPOSE_TRAIN = ["I'm running ten minutes late", "the build is broken", "I'll review the PR tonight",
                 "we should move the meeting to Friday", "thanks for the help yesterday", "I can't join today",
                 "the client approved the design", "I need the numbers by noon", "the bug is fixed",
                 "lunch is on me", "I'll be offline this afternoon", "we're ready to launch"]
COMPOSE_TEST = ["the demo went well", "I'm stuck in traffic", "the report is ready for review",
                "we reached our target this month"]
QUESTIONS_TRAIN = ["what did {p} say about the budget", "summarize this channel", "summarize this thread",
                   "when is {p} free this week", "who is working on the login bug", "what's the latest on the launch",
                   "what are the open questions here", "can you check if {p} replied", "what did I miss today",
                   "how many people reacted to the announcement", "is there anything urgent for me"]
QUESTIONS_TRAIN += ["summarize the last hour", "summarize what {p} said", "catch me up on this channel",
                    "what's going on here", "give me the highlights from today", "did anyone mention the deadline",
                    "what is {p} working on", "list the action items from this thread", "how did the demo go",
                    "who's on call", "explain this thread to me", "prepare an agenda for tomorrow",
                    "translate the last message", "do I have anything due today", "summarize the discussion about pricing",
                    "what's the status of the migration", "remind me what {p} asked for",
                    "what's the latest from {p}", "when is the next release", "is {p} back from vacation",
                    "what did {p} post in dev", "when is the next standup", "what's new since yesterday",
                    "which threads am I in", "who went home early", "how far back does this channel go",
                    "did {p} check the numbers", "what should I look at first", "did {p} send the contract",
                    "who sent the invoice", "has anyone sent the slides", "what did {p} send me today"]
REMINDERS_TRAIN = ["review the PR", "bring the charger", "book the room", "update the doc", "check the logs",
                   "invite the client", "pay the invoice", "fill in the timesheet", "send the invoice",
                   "send me the report"]
REMINDERS_TEST = ["sign the contract", "call the client back", "send the slides"]
ASK_IF_TRAIN = ["the design is ready", "she can join the call", "the room is free", "we can move the meeting",
                "the PR is merged", "the numbers are in", "he has time today", "they got my email",
                "she can send the slides", "they sent the invoice"]
ASK_IF_TEST = ["the invoice went out", "the demo is still on"]
QUESTIONS_TEST = ["what was decided about the pricing", "when did {p} last post here", "give me a quick recap",
                  "who asked me something today"]
APPS = ["Slack"] * 6 + ["Safari", "Finder", "Mail", "Notes", "Calendar", "Spotify", "Chrome", "Figma", "Linear",
                         "Notion", "Terminal", "Xcode", "Messages", "Music", "Zoom", "Photos"]
PRONOUNS = ["him", "her", "them"]
ALL_FIRST_NAMES = {p.split()[0].lower() for p in PEOPLE_TRAIN + PEOPLE_TEST}
FORBIDDEN_IN_TEXT = {"post", "hit", "cancel", "stop", "mind", "find", "search", "write", "type", "say",
                     "reply", "go", "open", "scroll", "tell"}


COMPOSE_VERBS = {"let", "tell", "ask", "remind", "announce", "thank"}


def mishear(name: str, r: random.Random) -> str:
    vowels = "aeiouy"
    i = r.randrange(len(name))
    op = r.choice(["vowel", "drop", "double", "sound", "tail"])
    if op == "vowel" and name[i].lower() in vowels:
        ch = r.choice([v for v in vowels if v != name[i].lower()])
        return name[:i] + (ch.upper() if i == 0 else ch) + name[i + 1:]
    if op == "drop" and len(name) > 3 and i > 0:
        return name[:i] + name[i + 1:]
    if op == "double" and i > 0 and name[i].lower() not in vowels:
        return name[:i] + name[i] + name[i:]
    if op == "sound":
        for a, b in [("k", "c"), ("c", "k"), ("y", "i"), ("i", "y"), ("j", "y"), ("ph", "f"), ("th", "t"),
                     ("v", "w"), ("w", "v"), ("ar", "or"), ("a", "e"), ("e", "a"), ("o", "u")]:
            if a in name[1:]:
                return name[0] + name[1:].replace(a, b, 1)
    if op == "tail":
        return name + r.choice(["h", "e", "s", "n"])
    return mishear(name, r)


def first(person: str) -> str:
    return person.split()[0]


def channel_tag(name: str) -> str:
    return "#" + name.replace(" ", "-")


class Builder:
    def __init__(self, rng: random.Random, people, channels, messages, clauses, compose, reminders, ask_if,
                 questions):
        self.r = rng
        self.people, self.channels, self.messages, self.clauses = people, channels, messages, clauses
        self.compose_pool, self.reminders, self.ask_if, self.questions = compose, reminders, ask_if, questions
        self.extra_people: list[str] = []  # people a terminal intent jumped to
        self.heard: dict[str, str] = {}  # misheard name -> the person's first name
        for m in messages + clauses + compose + reminders + ask_if:
            bad = FORBIDDEN_IN_TEXT & set(m.lower().split())
            assert not bad, f"text {m!r} contains command words {bad}"

    def message(self, plain_start: bool = False) -> str:
        """Text to dictate. plain_start: the first word is not one that waits (for text right after a name)."""
        r = self.r
        x = r.random()
        if x < 0.4:
            text = r.choice(self.messages)
        elif x < 0.65:
            a, b = r.sample(self.clauses, 2)
            text = f"{a} {r.choice(JOINS)} {b}"
        elif x < 0.82 and not plain_start:
            text = f"{r.choice(LEADS)} {r.choice(self.clauses)}"
        else:
            text = r.choice(self.clauses)
        if plain_start and (text.split()[0].lower() in HOLD or text.split()[0].lower() in COMPOSE_VERBS):
            return self.message(plain_start)
        return text

    def spoken_name(self, name: str) -> tuple[str, str]:
        """(as heard, label). Usually right, sometimes lowercase, sometimes misheard: a misheard name is labelled
        as heard and the executor matches it to the screen by sound (LABELING.md)."""
        r = self.r
        label = name
        if r.random() < 0.12:
            for _ in range(10):
                bad = mishear(name, r)
                if bad.lower() not in ALL_FIRST_NAMES:
                    self.heard[bad] = name
                    name = label = bad
                    break
        return (name.lower() if r.random() < 0.08 else name), label

    def filler(self, p=0.08) -> str:
        return self.r.choice(["um ", "uh ", "er "]) if self.r.random() < p else ""

    def dictated(self, text: str) -> str:
        words = text.split()
        if len(words) > 2 and self.r.random() < 0.06:
            words.insert(self.r.randrange(1, len(words)), self.r.choice(["um", "uh"]))
        return "[" + " ".join(words) + "]"

    # ---- intents that can be chained: each returns (markup, tags, referenced people, referenced channels)
    def open_app(self):
        app = self.r.choice(APPS)
        verb = self.r.choice(["open", "switch to", "go to", "bring up", "pull up", "launch", "go back to",
                              "get me back to", "switch back to", "can you open", "open the"])
        markup, tags = f"{verb} {app} {{open {app}}}", set()
        if self.r.random() < 0.12:
            other = self.r.choice([a for a in set(APPS) if a != app])
            marker = self.r.choice(["no", "no I meant", "sorry", "actually", "I mean", "no wait"])
            markup += f" {marker} {other} {{open {other}}}"
            tags.add("correction")
        return markup, tags, [], []

    def target(self):
        if self.r.random() < 0.65:
            person = self.r.choice(self.people)
            spoken = person if self.r.random() < 0.25 else first(person)
            words = spoken.split()
            words[0], heard = self.spoken_name(words[0])
            label = f"goto {heard}"
            return words, label, [person], []
        channel = self.r.choice(self.channels)
        return channel.split(), f"goto {channel_tag(channel)}", [], [channel]

    def goto(self):
        words, label, people, channels = self.target()
        is_channel = bool(channels)
        if is_channel:
            pre = self.r.choice(["go to", "open", "go to the", "open the", "switch to", "jump to"])
            post = " channel" if pre.endswith("the") or self.r.random() < 0.3 else ""
            # A multi-word channel is decided at its last word; a person at the first name.
            markup = f"{pre} {' '.join(words)} {{{label}}}{post}"
        else:
            pre = self.r.choice(["go to the chat with", "open my DM with", "go to", "open the chat with",
                                 "jump to", "switch to", "open the conversation with", "message", "DM"])
            extra = " ; focus message" if pre in ("message", "DM") else ""
            rest = " " + " ".join(words[1:]) if len(words) > 1 else ""
            markup = f"{pre} {words[0]} {{{label}{extra}}}{rest}"
        tags = set()
        if self.r.random() < 0.3:
            words2, label2, p2, c2 = self.target()
            while label2 == label:
                words2, label2, p2, c2 = self.target()
            marker = self.r.choice(["no I meant", "no", "sorry I meant", "actually", "no wait", "I mean", "sorry",
                                    "no no", "um no I meant", "wait no", "no not " + " ".join(words),
                                    "wait not " + words[0]])
            if c2:
                markup += f" {marker} {' '.join(words2)} {{{label2}}}"
            else:
                rest2 = " " + " ".join(words2[1:]) if len(words2) > 1 else ""
                markup += f" {marker} {words2[0]} {{{label2}}}{rest2}"
            people, channels = people + p2, channels + c2
            tags.add("correction")
        return markup, tags, people, channels

    def click(self):
        r = self.r
        name = r.choice(NAV)
        fixed = NAV_FIXED.get(name, [])
        if name not in NAV_OBJECTS or (fixed and r.random() < 0.3):
            text = r.choice(fixed)
        else:
            text = f"{r.choice(NAV_VERBS)} {r.choice(NAV_OBJECTS[name])}"
        if text.endswith(">"):
            return f"{text[:-1]} {{defer:click @{name}}}", set(), [], []
        phrase = text.split()
        marked = [i for i, w in enumerate(phrase) if w.endswith("^")]
        trigger = marked[0] if marked else len(phrase) - 1
        phrase = [w.rstrip("^") for w in phrase]
        phrase[trigger] += f" {{click @{name}}}"
        return " ".join(phrase), set(), [], []

    def scroll(self):
        d = self.r.choice(["up", "down"])
        verb = self.r.choice(["scroll", "scroll", "go", "scroll back"])
        tail = self.r.choice(["", "", " a bit", " a little"])
        return f"{verb} {d} {{scroll {d}}}{tail}", set(), [], []

    # ---- terminal intents
    def write(self):
        r = self.r
        tags = {"write"}
        verb = r.choice(["write {focus message}", "type {focus message}", "say {focus message}",
                         "reply {focus message}", "write {focus message} to PRON", "write {focus message} to PRON that",
                         "send PRON a message saying {focus message}", "reply {focus message} with",
                         "write {focus message} back", "draft {focus message}", "put {focus message}",
                         "draft {focus message} a message saying"]).replace("PRON", r.choice(PRONOUNS))
        if "send" in verb:
            tags.add("negative_send")
        kind = r.random()
        if kind < 0.2:  # replace one word: "see you at five no six"
            template, slot = r.choice(SLOT_MESSAGES)
            a, b = r.sample(SLOTS[slot], 2)
            if slot == "time" and r.random() < 0.3:  # recognizers often write numbers as digits
                a, b = str(SLOTS["time"].index(a) + 1), str(SLOTS["time"].index(b) + 1)
            marker = r.choice(["no", "sorry", "no sorry", "actually", "no wait"])
            body = f"{self.dictated(template.format(a))} {marker} {b} {{erase 1 ; type \"{b}\"}}"
            tags.add("correction")
        elif kind < 0.32:  # start over: "... no sorry write ..."
            m1, m2 = self.message(), self.message()
            marker = r.choice(["no sorry", "actually", "no wait", "sorry", "no", "scratch that"])
            again = r.choice(["write", "type", "say", "draft"])
            body = f"{self.dictated(m1)} {marker} {again} {{clear}} {self.dictated(m2)}"
            tags.add("correction")
        else:
            body = self.dictated(self.message())
        return self.ending(f"{verb} {body}", tags), tags

    def ending(self, markup: str, tags: set) -> str:
        r = self.r
        ending = r.random()
        if ending < 0.55:
            markup += " " + r.choice(["and send {send}", "and send {send} it", "send {send} it", "then send {send}",
                                      "and hit send {send}", "and send {send} that", "and post {send} it",
                                      "and post {send} that"])
            tags.add("send")
            if r.random() < 0.15:
                markup += " " + r.choice(["no wait don't send {cancel}", "no stop {cancel}", "wait don't {cancel}",
                                          "actually cancel {cancel} that", "no don't send {cancel} it"])
                tags.add("cancel")
        elif ending < 0.65:
            markup += " " + r.choice(["but don't send it yet", "but don't send it", "and don't send it",
                                      "but hold off on sending"])
            tags.add("negative_send")
        elif ending < 0.72:
            markup += " " + r.choice(["never mind", "forget it", "scratch that"]) + " <end> {cancel}"
            tags.add("cancel")
        return markup

    def message_direct(self):
        """Text right after the name: "message Priya can we move it", "DM Jonas are you free"."""
        r = self.r
        person = r.choice(self.people)
        self.extra_people.append(person)
        name, heard = self.spoken_name(first(person))
        last = " " + person.split()[1] if r.random() < 0.15 else ""
        pre = r.choice(["message", "DM", "ping", "message", "quick message to", "send a DM to"])
        text = self.message(plain_start=r.random() < 0.7)
        markup = f"{pre} {name} {{goto {heard} ; focus message}}{last} {self.dictated(text)}"
        tags = {"write", "direct"}
        return self.ending(markup, tags), tags

    def compose(self):
        r = self.r
        pron = r.choice(PRONOUNS)
        x = r.random()
        if x < 0.2:
            request = f"remind {pron} to {r.choice(self.reminders)}"
        elif x < 0.4:
            request = f"ask {pron} {r.choice(['if', 'whether'])} {r.choice(self.ask_if)}"
        else:
            lead = r.choice(["tell PRON", "let PRON know", "tell PRON that", "let PRON know that",
                             "announce that"]).replace("PRON", pron)
            request = f"{lead} {r.choice(self.compose_pool)}"
        if r.random() < 0.6:
            send = r.choice(["and send it", "and send", "then send it"])
            head, tail = send.split("send", 1)
            return f"{request} {head}send {{compose \"{request}\" ; send}}{tail}", {"compose", "send"}
        return f"{request} <end> {{compose \"{request}\"}}", {"compose"}

    def search(self):
        r = self.r
        query = r.choice(["budget report", "release notes", "invoice", "the design review", "onboarding doc",
                          "login bug", "Q3 numbers", "standup notes", "pricing", "holiday schedule", "API keys",
                          "the client call", "roadmap", "offsite plans"])
        lead = r.choice(["search {search} for", "search {search}", "look for {search}", "find {search}", "dig up {search}",
                         "search {search} Slack for", "look up {search}", "do a search {search} for",
                         "search {search} for messages about", "can you search {search} for",
                         "search {search} messages about", "hunt {search} for"])
        swap = ""
        if r.random() < 0.15:
            new = r.choice(["forecast", "budget", "invoice", "notes", "plan", "deck", "report", "policy"])
            if new != query.split()[-1]:
                swap = f" {r.choice(['sorry', 'no', 'I mean', 'actually'])} {new} {{erase 1 ; type \"{new}\"}}"
        return f"{lead} {self.dictated(query)}{swap} <end> {{key enter}}", {"search"}

    def ask(self):
        q = self.r.choice(self.questions).replace("{p}", first(self.r.choice(self.people)))
        return f"{q} <end> {{ask \"{q}\"}}", {"ask"}

    def example(self) -> Example:
        r = self.r
        parts, tags, people, channels = [], set(), [], []
        self.heard = {}
        n_chain = r.choices([0, 1, 2, 3], [0.15, 0.45, 0.3, 0.1])[0]
        if r.random() < 0.5 and n_chain:
            m, t, p, c = self.open_app()
            parts.append(m); tags |= t
            n_chain -= 1
        for _ in range(n_chain):
            m, t, p, c = r.choices([self.goto, self.click, self.scroll], [0.65, 0.2, 0.15])[0]()
            parts.append(m); tags |= t; people += p; channels += c
        self.extra_people = []
        terminal = r.choices([None, self.write, self.message_direct, self.compose, self.search, self.ask],
                             [0.12, 0.38, 0.14, 0.12, 0.1, 0.14])[0]
        if terminal is None and not parts:
            terminal = self.write
        if terminal:
            m, t = terminal()
            parts.append(m); tags |= t
        markup = ""
        for i, part in enumerate(parts):
            if i:
                markup += " " + r.choice(["and", "and then", "then", "", "", "and also"]) + " "
            markup += self.filler() + part
        markup = " ".join(markup.split())
        markup = re.sub(r"\{defer:[^}]*\} (?=to )", "", markup)  # "go back to X": X decides
        markup = re.sub(r"\{defer:([^}]*)\} (\S+)", r"\2 {\1}", markup)  # act on the word after
        markup = re.sub(r"\{defer:([^}]*)\}$", r"<end> {\1}", markup)
        if r.random() < 0.1:  # some recognizers write everything in lowercase
            markup = re.sub(r"(\{[^}]*\})|([^{]+)", lambda m: m.group(1) or m.group(2).lower(), markup)
        people += self.extra_people
        elements = self.elements(people, channels)
        if any(resolve_person(bad, elements) != real for bad, real in self.heard.items()):
            return self.example()  # this mishearing would not find the right person on this screen; redraw
        ids = {name: i for i, _, name in elements}
        for name in NAV:
            markup = markup.replace(f"click @{name}}}", f"click {ids[name]}}}")
        words, gold = compile_markup(markup)
        if len(parts) > 1:
            tags.add("multi")
        return Example(elements, words, gold, tags)

    def elements(self, people, channels):
        r = self.r
        nav = list(NAV) + NAV_EXTRA
        chans = set(channels) | set(r.sample(self.channels, r.randint(3, min(7, len(self.channels)))))
        folks = set(people) | set(r.sample(self.people, r.randint(3, 7)))
        # Keep first names unique so "goto Anna" is unambiguous.
        by_first = {}
        for p in sorted(folks, key=lambda p: (p not in people, p)):
            by_first.setdefault(first(p), p)
        items = [("button", n) for n in nav] + [("button", "Message box")] + \
                [("link", channel_tag(c)) for c in chans] + [("link", p) for p in by_first.values()]
        r.shuffle(items)
        return [(i + 1, role, name) for i, (role, name) in enumerate(items)]


def to_json(ex: Example) -> str:
    return json.dumps({"elements": ex.elements, "words": ex.words, "gold": ex.gold, "tags": sorted(ex.tags)})


def from_json(line: str) -> Example:
    d = json.loads(line)
    return Example([tuple(e) for e in d["elements"]], d["words"], d["gold"], set(d["tags"]))


def check(examples: list[Example], extra: list[Example] = ()) -> list[Example]:
    """Fail if template labels depend on future words; return the `extra` examples that agree with them."""
    seen: dict[tuple, tuple] = {}
    _check_into(seen, examples, strict=True)
    return _check_into(seen, extra, strict=False)


def _check_into(seen: dict, examples, strict: bool) -> list[Example]:
    kept = []
    for ex in examples:
        if not strict:  # Claude-written: keep only if every prefix agrees with what is already there
            names = {str(i): n for i, _, n in ex.elements}
            keys = [(tuple(ex.words[: i + 1]),
                     tuple(a if not a.startswith("click ") else "click " + names[a.split()[1]] for a in acts))
                    for i, acts in enumerate(ex.gold)]
            if any(k in seen and seen[k][0] != label for k, label in keys):
                continue
            kept.append(ex)
        names = {str(i): n for i, _, n in ex.elements}
        state = run(ex.gold, ex.elements)
        assert state.invalid == 0, f"gold has an invalid action: {ex.words} {ex.gold}"
        assert ex.words[-1] == END
        for i, actions in enumerate(ex.gold):
            key = tuple(ex.words[: i + 1])
            label = tuple(a if not a.startswith("click ") else "click " + names[a.split()[1]] for a in actions)
            if key in seen and seen[key][0] != label:
                raise SystemExit(f"labels depend on future words:\n  {' '.join(key)}\n  {seen[key][0]} vs {label}\n"
                                 f"  from: {' '.join(seen[key][1])}\n  and:  {' '.join(ex.words)}")
            seen.setdefault(key, (label, ex.words))
    return kept


def drop_draft_at_pause(markup: str) -> str:
    """Older Claude-written lines cancel a never-sent draft on "mind"/"it"/"that"; LABELING.md now says <end>."""
    if "{send" in markup or "; send}" in markup:
        return markup
    return re.sub(r"(never mind|forget it|scratch that) \{cancel\}\s*(<end>)?\s*$", r"\1 <end> {cancel}", markup)


def compose_navigates(words: list[str], gold: list[list[str]]) -> bool:
    """True if a person named inside a compose request also got a goto (LABELING.md: compose does not navigate)."""
    requests = [a[len('compose "'):-1].lower().split() for acts in gold for a in acts if a.startswith("compose ")]
    return any(a.startswith("goto ") and w.lower() in req for w, acts in zip(words, gold) for a in acts
               for req in requests)


def load_claude() -> list[Example]:
    """Claude-written requests, normalised to the current LABELING.md; lines that break it are dropped."""
    out = []
    for path in sorted((Path(__file__).parent / "claude_data").glob("round*.jsonl")):
        for line in path.read_text().splitlines():
            d = json.loads(line)
            markup = re.sub(r"[,.?!]", "", drop_draft_at_pause(d["markup"]))  # transcripts carry no punctuation
            markup = re.sub(r'((?:ask|compose) ")([^"]*)"',  # no filler words inside ask / compose text
                            lambda m: m.group(1) + " ".join(w for w in m.group(2).split()
                                                            if w.lower() not in {"um", "uh", "er", "hmm"}) + '"',
                            markup)
            words, gold = compile_markup(markup)
            if compose_navigates(words, gold):
                continue
            out.append(Example([tuple(e) for e in d["elements"]], words, gold, {"claude"}))
    return out


def main(n_train=6000, n_valid=200, n_test=400, seed=7):
    out = Path(__file__).parent / "data"
    out.mkdir(exist_ok=True)
    train_b = Builder(random.Random(seed), PEOPLE_TRAIN, CHANNELS_TRAIN, MESSAGES_TRAIN, CLAUSES_TRAIN, COMPOSE_TRAIN,
                      REMINDERS_TRAIN, ASK_IF_TRAIN, QUESTIONS_TRAIN)
    train = [train_b.example() for _ in range(n_train + n_valid)]
    test_b = Builder(random.Random(seed + 1), PEOPLE_TEST, CHANNELS_TEST, MESSAGES_TEST, CLAUSES_TEST, COMPOSE_TEST,
                     REMINDERS_TEST, ASK_IF_TEST, QUESTIONS_TEST)
    test = [test_b.example() for _ in range(n_test)]
    claude = load_claude()
    kept = check(train + test, claude)
    print(f"Claude-written: kept {len(kept)} of {len(claude)} (the rest disagree with template labels)")
    random.Random(seed).shuffle(train_rows := train[:n_train] + kept)
    for name, rows in (("train", train_rows), ("valid", train[n_train:]), ("test_template", test)):
        (out / f"{name}.jsonl").write_text("".join(to_json(e) + "\n" for e in rows))
    words = sum(len(e.words) for e in train)
    print(f"wrote {len(train_rows)} train, {n_valid} valid, {n_test} test examples ({words / len(train):.1f} words each)")


if __name__ == "__main__":
    main(*map(int, sys.argv[1:]))
