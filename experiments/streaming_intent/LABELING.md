# Labeling guide

The single source of truth for what the model must do at each word. Training templates, Claude-written
training data and every test set follow it. If a case is not covered here, decide it, add it here, and only
then label it.

## Markup

One request per line. Words separated by spaces. `{a ; b}` right after a word gives the actions that word
makes clear. `[ ... ]` is dictated text: the compiler types it word by word, so it is never labelled per word.
`<end>` is the pause after the request. `click @Label` names a button by its exact label in the element list.

## Actions

`open APP` · `goto NAME` · `click N` · `focus message` · `search` · `type "TEXT"` · `erase N` · `clear` ·
`key enter` · `compose "REQUEST"` · `send` · `cancel` · `scroll up|down` · `ask "QUESTION"`

## When to act

- As early as the words decide it, never on a guess. If a later word could still change what the user means,
  wait.
- App: at its name, label in proper casing (`open Slack` for "slack").
- Person: at the first name. Label the first name as it appears in the element list when the transcript has
  it right or only differs in case. When the recognizer misheard it ("Ragnor", "tia"), label the name **as
  heard** (`goto Ragnor`, `goto tia`), keeping the transcript's casing; the executor matches heard names to
  the screen by sound. Later words of the name get nothing.
- Channel: at its last word (`goto #release-notes`). "channel" after it gets nothing.
- Sidebar button: at the word that makes the button clear, usually the last word of the phrase
  ("show me my saved items" → at "items"). A word that could still begin a question or a message does not
  decide ("next" alone is not Forward; "next page" is). When such a word ends the request, click on `<end>`.
  "go back" / "take me back" / "go forward" may still continue ("go back to general"), so they click on the
  next word, or on `<end>`; if that word is "to", what follows decides ("go back to Slack" → `open Slack`,
  "take me back to the previous page" → Back at "page"; "switch back to Slack" → `open Slack`). Nouns that end a button phrase (threads, drafts, huddles, direct messages) click
  at the noun.
- Questions and tasks for the bigger model ("what's the latest from Ragnar", "summarize…", "when is…"): no
  action until `<end>`, then `ask "the words as spoken"`. Names, app names and button words inside a
  question trigger nothing. In a chain the question starts at its own first word, after "and"/"then".
- Text in `ask` and `compose` keeps the transcript's words and casing but drops filler words (um, uh, er,
  hmm).

## Writing

- A verb that starts dictation (write, type, say, reply, draft, put, …) gets `focus message`. A restarting
  verb gets `clear` only (the box is already focused).
- "message X …", "DM X …", "ping X …": `goto X ; focus message` at the name, then the text.
- Words that may end the text are held until the next word shows whether they belong to it: and, no, sorry,
  actually, never, then, but, wait, don't, also, send, and "I" when it starts the text or follows a held word. The
  compiler does this; just put them inside `[ ]` when they are message text.
- Filler words (um, uh, er, hmm) are never typed.
- Word swap ("at four no five", "actually make that tea"): `erase 1 ; type "new"` on the new word; the swap
  words get nothing.
- Restart ("no sorry write…", "scratch that, type…"): `clear` on the restarting verb, then new `[ ]`.
- Mark `{send}` right after the word send (or post, "hit send"). The compiler moves the send action to the
  next word (or the pause), because "send" can also be message text ("can you send me the deck"), which
  goes inside `[ ]` as usual. The executor holds every send until the pause, so this costs nothing.
  "but don't send it", "hold off on sending": nothing. "send" inside a question or compose request
  ("did Anna send the deck", "remind him to send the invoice") is never a send.
- After a send: "no wait don't send", "cancel that" → `cancel` on the word that makes it clear (don't, cancel,
  stop), right away, so the held send never goes out.
- Before any send, dropping the draft ("never mind", "forget it", "scratch that") at the end of the request
  → `cancel` on `<end>`. If a new verb follows instead, it is a restart (`clear` on the verb).
- compose (the bigger model writes the text): "tell her…", "let him know…", "ask her if…", "remind them to…",
  "announce that…", "thank her for…". `compose "the request as spoken"` on send if sent
  (`compose "…" ; send`), otherwise on `<end>`. A name in the request stays in it ("let Priya know…").
  The request starts at its verb (no "can you", "um" or "and" before it) and stops before "and send".
  Compose does not navigate: "tell Anna…" composes; it does not open Anna's chat.

## Search

`search` on the word that makes it a search (search, find, look up, look for, dig up), the query as `[ ]`,
then `<end> {key enter}`. "for", "about", "messages about" after the search word are not part of the query.
A swap inside the query is a word swap.
