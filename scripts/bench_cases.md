# Reproducible button cases

Run these from a checkout with Freefall's Python environment active.
All data is generated locally. The destination must not already exist.

```sh
python scripts/bench_cases.py build .scratch/buttons --seed 11
python scripts/bench_cases.py validate .scratch/buttons
python scripts/bench_cases.py export .scratch/buttons --split regression > .scratch/regression.json
python scripts/bench_cases.py validate .scratch/regression.json
```

The generator draws three labeled controls. It creates 60 layouts, then
changes button order and instruction language independently. Each family
has two images and four questions. The target is unique, absent or ambiguous.
One seed gives 144 development cases, 48 regression cases and 48 holdout
cases. Compare configurations on identical file hashes. These are synthetic
variants, not 240 independent observations. The public seed provides no
protection against training contamination.

- `manifest.json` records seed, format, source, license, renderer and SHA-256
  digests. The root JSON files use stable key order.
- `cases.json` contains task text, pixel dimensions, visual controls and
  content-addressed JPEG references. Send only the task and JPEG to a
  vision model. Keep family, split and geometry on the scoring side.
- `answers.json` maps case IDs to a zero-based control index or the expected
  abstention. Bounds include the top and left and exclude bottom and right.
- `validate` checks the manifest, frames, geometry, label agreement, IDs and
  separation of families and images between splits. It re-renders frames,
  so use the same Pillow version and JPEG build. Digest checks establish
  consistency, not authorship. Use data from a trusted source.
- `validate` on a standalone JSON list checks dimensions, non-overlapping
  controls, IDs and target references for a scorer handoff. A hand-written
  task has no generator oracle, so this does not validate its meaning.
- `export` gives the local scorer a list of cases including answers, omitting
  image files and bookkeeping. Never use that list as a model prompt.

To add an English button label to the generator, add a short distinct word
to `WORDS` and build into a new directory. Check that the text fits. For a
new layout keep its variants in one split and test that at least one
incorrect label and overlapping rectangle are rejected. Bump the format
version if the scoring semantics change. Generated packs belong outside the
top-level benchmark report directory. No screen, provider or key is used.
