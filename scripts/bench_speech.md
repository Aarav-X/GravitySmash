# Compare speech backends on the same commands

Run in Freefall's Python environment. The default checks the scorer on 12
English, Russian and Mandarin prompt triplets using the answer key. It does
not synthesize audio or load a model. The phrases are starter fixtures for
contributors to review, not a validated language benchmark.

```sh
python scripts/bench_speech.py
python scripts/bench_speech.py --manifest references.jsonl --results a.jsonl --results b.jsonl
python scripts/bench_speech.py --manifest references.jsonl --local parakeet:v3 --endpoint 40
```

For the last example, only models already installed through Freefall can run.
Missing engines are marked not installed. If a model fails to initialize,
only that backend reports initialization_error. Other saved results and
local backends are still scored. This script never installs a model.
Use saved results for other engines. It does not call an external provider
or require a microphone.

## Make a manifest

Start with [the prompt set](../tests/fixtures/bench/speech-prompts.jsonl).
Keep each recording in a separate row. Give variants unique IDs. For each,
supply a path relative to the manifest, the SHA-256 of the WAV bytes, and
the duration in milliseconds. Use the same audio hashes across backends.
Only use audio you have permission to process. Keep local audio and
transcripts outside the repository.

A reference row before adding the audio digest looks like this:

```json
{"id":"open-2","language":"en","text":"Open the second result.","slots":[["open"],["second","2nd"]],"condition":"clean","wav":"audio/2.wav","duration_ms":1500,"last_voiced_ms":1180}
```

Add the field `sha256` with 64 lowercase hex characters. Use PCM16 WAVs.
Each inner slot list contains acceptable phrases. A slot matches a sequence
of normalized units. The slot check catches errors in ordinals, names and
negation but cannot prove semantic equivalence. Use empty text, an empty
slot list and `"silence": true` for silence controls. Give each result
file a distinct name and one JSON object per line containing the same
`id` and `sha256`, recognized `text` and optional `elapsed_ms`. For a
failed call supply `"error": true` instead of text.

## Reading the report

- Scores are grouped by language and condition. Normalization uses NFKC,
  case folding and punctuation removal. English and Russian use words.
  Chinese uses characters after removing whitespace. The pooled error
  rate divides total edit distance by total reference units for observed
  transcripts only. Each group labels this observed-only WER or observed-only
  CER next to planned and observed counts. One correct transcript plus a
  missing row and an outage gives 0% observed-only WER at 1/3 coverage.
  With no observed transcripts, the error rate is null. It can exceed
  100%. Empty text on a speech trial counts as deletions. Missing results,
  outages, silence and false starts are reported separately.
- Compare all-slot hits against the planned slot count, including failures.
  Compare recognition latency only at similar coverage. Local runs warm the
  model once. The real-time factor is elapsed time divided by audio length.
- `--endpoint` feeds each recording and three seconds of silence into
  Freefall's EnergyVAD using the selected chunk size. It reports every end
  time. If the independently labeled `last_voiced_ms` is supplied, a negative
  first-end difference shows an early cut. This does not imply a downstream
  action was taken.
- Exit 1 indicates missing results, transcription errors or an unavailable
  model. Exit 2 indicates invalid data or arguments. Differences in quality
  are observations, not CI failures. Raw recognized text is omitted.
