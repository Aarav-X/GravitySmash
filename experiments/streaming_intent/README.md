# Streaming intent: a small local model that acts while you talk

Proof of concept for Freefall's Live mode without a realtime API. A small model on the Mac reads the voice
transcript one word at a time and, after every word, writes the actions that word made clear, or waits.
"Open Slack, go to Ragnar, no I meant Anna, write I'll look into it right away and send" opens Slack at
"Slack", jumps to Ragnar at "Ragnar", switches to Anna at "Anna", types the message word by word and sends at
"send". Nothing here touches a real app: it is text in, text out, scored by a simulator.

## Question

Can a fine-tuned Qwen3 0.6B or 1.7B (4-bit, MLX) do this accurately, quickly enough to keep up with speech?

Pass criteria, agreed before training:

| Metric | Target |
|---|---|
| Actions correct (`action_accuracy`) | 95% or more |
| Sends at a word where the user did not say send (`unexpected_sends`) | 0 |
| Requests with a correction, cancel or "don't send" that end right (`corrections_handled`) | 90% or more |

## Results

M4 Pro, 64 GB. One epoch over 4,000 examples: 0.6B 13.5 min, 1.7B about 35 min. Untrained baseline: the
same model with instructions and three worked examples in the prompt.

Hand-written requests (70, phrased unlike the training templates):

| | Untrained 0.6B | Untrained 1.7B | Trained 0.6B | Trained 1.7B | Target |
|---|---|---|---|---|---|
| Actions correct | 11% | 12% | 91% | 90% | 95% |
| Requests fully right | 10% | 11% | 89% | 89% | |
| Unexpected sends | 0 | 1 | 0 | 0 | 0 |
| Corrections handled | 17% | 0% | 100% (18) | 100% (18) | 90% |
| ms per word, median / p95 | | | 15 / 58 | 15 / 143 | |

Template test (400, people, channels and messages never seen in training):

| | Trained 0.6B | Trained 1.7B | Target |
|---|---|---|---|
| Actions correct | 97% | 98% | 95% |
| Requests fully right | 87% | 95% | |
| Unexpected sends | 0 | 1 | 0 |
| Corrections handled | 87% | 94% | 90% |
| ms per word, median / p95 | 9 / 50 | 14 / 120 | |

Neither model passes every criterion yet. What fails:

- **New phrasings** (both models fail the same ones): "message Priya can we…" (text right after the name),
  "look up", "show me my mentions", "open my saved stuff". The templates never use them, so this is a data
  gap, not model size: the 1.7B is no better on the hand-written set.
- **Held words dropped**: "and also bring", "don't forget", "and pushed it" lose the held word. Training has
  too few messages with these words in the middle.
- **Dictated words that look like commands**: "the server is back up" scrolls up (0.6B).
- **Clicks on the wrong element** when the name differs from the request ("notifications" for Activity).
- **One send at the wrong word** (1.7B): "I fixed the typo and pushed it but don't send it" sent at "pushed".
  The executor still holds every send until the user stops talking and asks for confirmation, but the model
  must not do this.

Reading: the 0.6B is as good as the 1.7B on new phrasings, twice as fast at the slow end, and made no bad
sends. The gap to the target is training data, so the next round should broaden the data before trying a
bigger model.

## Round 2: broader data, fresh test, training that shares the Mac

Changes: 6,000 examples; text right after a name ("message Priya can we…"); sidebar buttons as verb ×
synonym; messages built from clauses joined or led by held words, including command-like words (back up,
home, later); misheard names (12%), lowercase transcripts (10%), numbers as digits; more search, question and
compose phrasings. `natural_test_v2.txt` (98 requests) was written by a separate agent that never saw the
generator, so it is the fair measure. Training ran at low priority with `--duty 0.5` (54 min instead of 14).

| 0.6B | Round 1 | Round 2 | Target |
|---|---|---|---|
| Fresh test: actions correct | 64% | 77% | 95% |
| Fresh test: requests fully right | 49% | 74% | |
| Fresh test: corrections handled | 67% | 76% | 90% |
| Template test: actions / requests | 97% / 87% | 98% / 96% | 95% |
| Template test: corrections handled | 87% | 94% | 90% |
| Unexpected sends, all sets | 0 | 0 | 0 |
| ms per word, median / p95 (fresh test) | | 11 / 60 | |

(The round 1 template test numbers are on the old template test; the old hand-written set now scores 100%,
but it shaped this round's data, so it no longer counts.)

What still fails on the fresh test (25 requests):

- **Phrasings no template produced** (about half): button names like "main page", "where people mentioned
  me", "browse all the channels"; "draft …" as a write verb; "dig up" for search; "forget it" to cancel;
  "announce that…"; "actually make that tea". On a button it does not know, the model usually hands the
  request to the bigger model (`ask`) instead of guessing, which is the safe failure.
- **Held words right after a name** (4): "DM Ragnar sorry I missed your call". Left out of the data on
  purpose because "message Priya sorry…" can also start a correction; the next word decides, so it can be
  taught.
- **Questions acted on too early** (2): "what's the latest from Ragnar" jumps to Ragnar; "when is the next
  all hands" presses Forward at "next". Reversible, but wrong.
- **Misheard names** (2): "tia" went to Anna, "yonas" to Ragnar. Better solved outside the model: let it
  write the name it heard and match it to the screen by sound.

Reading: templates written by one author have run out of variety. The next lever is paraphrases written by a
bigger model (Claude) on top of the templates, plus sound-based name matching in the executor.

## Rounds 3–4: the improvement loop reaches the target

`LOOP.md` holds the loop rules and `LABELING.md` the labeling contract. Each round adds requests written by
Haiku through the Claude subscription (`gen_claude.py`, at most 300 calls, no paid API). Those requests are
kept only when they agree with the templates. The round then trains and is scored on three sets, each
written by a separate agent that never saw the generator: practice (failures read and fixed), scoring (score
only), and a final check (scored once, at the end). Training ran at `--batch 8 --duty 0.75`, about 820
tokens/s, roughly two thirds of full speed, and the Mac stayed usable. Results per round are in
`results/ledger.md`.

| 0.6B | Round 2 | Round 3 | Round 4 | Final check (round 4) | Target |
|---|---|---|---|---|---|
| Actions correct | 77% | 93% | 96% | 98% | 95% |
| Requests fully right | 71% | 95% | 94% | 98% | |
| Corrections handled | 62% | 97% | 93% | 100% (15) | 90% |
| Unexpected sends | 0 | 1 | 0 | 0 | 0 |
| ms per word, median / p95 | 22 / 57 | 22 / 58 | 22 / 58 | 21 / 59 | |

The numbers in the first three columns come from the scoring set (120 requests). The final check has 100
requests.

What moved it:

- **Round 3:** 3.4k Claude-written requests, misheard names written as heard and matched to the screen by
  sound (`resolve_person`), and "I" held at the start of dictation.
- **Round 4:** the round 3 send came from "send" inside dictated text ("I'll send the report…"). Now the send
  acts one word after "send"/"post", or when the user stops talking, so dictated "send" is just text. The
  round also added held leads such as "I actually", "go back to X", swaps inside search queries and 3.6k
  more Claude-written requests.

## How it works

- `grammar.py`: the action language, the compiler from annotated requests to the gold action at every word,
  the stream format, and a simulator that runs actions and compares end states.
- `gen_data.py`: template generator for Slack requests (chains, corrections, dictation, compose, search,
  questions). Test examples use people, channels and messages never seen in training. It refuses to write data
  where two requests share a prefix but disagree on the action, since no model could learn that.
- `natural_test.txt`: 70 hand-written requests phrased unlike the templates. The main measure of generalisation.
- `train.py`: LoRA on all blocks (rank 16, scale 20, lr 5e-5; 2e-4 diverged), loss only on action tokens.
- `evaluate.py`: feeds words one at a time over one key-value cache, the model acting on its own earlier
  output (never the gold), as it would live. Reports accuracy, end-state success, unexpected sends, corrections
  and milliseconds per word.

Rules the labels follow:

- Act at the first word that decides the action: the app name, the person's first name, the last word of a
  channel name.
- Type dictated text word by word, but hold words that may end it (and, no, sorry, actually, never, then, but,
  wait, don't) until the next word shows whether they belong to the message. Never type filler words.
- `send` one word after "send" (or post), or when the user stops talking, so "send" inside dictated text stays
  text. The executor still holds every send until the user stops talking, so "no wait, don't send" can take it
  back. The full contract is in `LABELING.md`.

## Run it

```bash
cd experiments/streaming_intent
uv run python gen_claude.py 5 --calls 300 --focus focus/round5.txt   # claude_data/round5.jsonl (subscription)
./run_round.sh 5 practice/round5.txt                   # data, throttled training, practice/score/template evals
uv run python ledger.py 5 "what changed"               # appends to results/ledger.md, prints TARGET MET or not
# echo 0.3 > throttle while training runs to slow it; 0 pauses
uv run python evaluate.py mlx-community/Qwen3-0.6B-4bit --adapter adapters/0.6B-r4 --set natural_v2
uv run python evaluate.py mlx-community/Qwen3-0.6B-4bit --fewshot 3 --set natural   # untrained baseline
```

`capture_elements.py <bundle id> out.json` reads an app's buttons and fields once through Accessibility,
read-only, for real element lists. It needs the Accessibility permission for the app it runs from.

## Limits of this test

- Element lists are realistic but made up; Slack's real list was not captured (no Accessibility permission
  in the session that ran this).
- Words arrive clean and final. Real speech recognition revises its last words and makes mistakes.
- The first hand-written set was written by the same author as the templates; the second by a separate agent.
  Both are typed text, easier than real speech.
- Only Slack. Only the actions above; anything else is handed to the bigger model with `ask`.
