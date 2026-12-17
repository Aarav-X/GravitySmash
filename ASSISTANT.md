# Freefall on Apple Silicon

Open **local/Freefall.app** in Finder. The app starts Qwen in the background when installed and enabled. **app/build/Freefall.app** is a shortcut to this same bundle. macOS may ask for microphone, screen recording or Accessibility access for the ad-hoc signed build.

Use push-to-talk (Control-Space by default), speak and release. Choose **Drive** to bring the app forward. Background deliberately avoids stealing focus. Private mode only allows actions inside the shared application. Dry-run and Guide never launch anything.

## Everyday commands

| Say | Result |
| --- | --- |
| Chat, open GPT | ChatGPT |
| Chat, open Claude | Claude |
| Open the browser | Firefox |
| Open Blackboard | Durham Blackboard in Firefox |
| Open Gmail | Google Mail account 0 in Firefox |
| Open Kitty | kitty, including Nix installations |
| Open the calendar | Calendar |
| Open DaVinci | DaVinci Resolve |
| Open up the music folder | Finder opens the music directory configured in aliases.json |
| Chat, stop | Cancel the active task |

The Spark build uses Firefox for HTTPS links. A browser-restricted session refuses a different target. Opening a URL does not sign you in. For songs, choose the file in Finder. The assistant does not modify, copy or index your music.

## Make it yours

Open **local/config/aliases.json**. Add a key inside the appropriate object and save. For example, add `"uni": "https://blackboard.durham.ac.uk/"` to `websites` to say “open uni”. Add `"check uni": "open Blackboard"` to `phrases` for an exact command. Folder values start with `~/` or `/`. Use application bundle names without .app in **applications.json** before adding nicknames. Phrase targets must be a single existing instant command. No shell or script expansion is supported. Invalid changes retain the last valid configuration in the running brain.

**settings.json** controls routing, the classifier timeout, first-turn reasoning and timings. The three files reload on the next command. Native matches bypass both planners. Qwen only considers short paraphrases naming one registered app. It can select open or pass. Other tasks use the configured planner. A unique current accessibility button can be pressed directly in a shared app. Ambiguous targets go to the planner.

## Manage from the freefall folder

```sh
./scripts/assistant app
./scripts/assistant status
./scripts/assistant validate
./scripts/assistant models list
./scripts/assistant stop
./scripts/assistant start
./scripts/assistant models remove qwen3-4b
./scripts/assistant setup
./scripts/assistant build
./scripts/assistant run --text "Chat, open Gmail"
```

The last command uses CLI dry-run. Setup downloads and verifies Qwen3-4B Q4_K_M and llama.cpp b8500. Build creates the Mac app using the checkout's Swift toolchain. The existing editable Python installation in .venv is required. To build with another compatible Spark model run `FREEFALL_SPARK_MODEL=another-model ./scripts/assistant build`. No Spark server changes are made.

The app starts its own brain on 127.0.0.1 port 18765. Freefall starts its own Whisper server on 127.0.0.1 port 18178 with the /v1/audio/transcriptions endpoint. Setup copies and verifies the installed OpenWhispr server and Whisper base model into local/. OpenWhispr remains independent on port 8178.

The app reuses an existing Spark forward on port 8002 or runs a noninteractive SSH connection to the configured spark host, forwarding only 127.0.0.1 port 8002 to the same port on Spark. SSH requires a trusted host key and working noninteractive authentication. The supervisor retries exited processes and closes only the ones it started when the brain exits. Check local/logs/services.log for startup issues. The Spark itself must be reachable with the inference service running. Only the OpenAI-compatible key is read from the checkout's .env for this profile. The local classifier listens on port 18179 and stays warm after the app closes until stopped or the Mac restarts. To prevent Qwen starting with Freefall, set classifier to false in settings.json and stop the service.

The Spark receives planner requests and screen context through the tunnel. Native shortcuts do not upload frames to a planner. The app still needs local frames for safety. **local/logs/timings.jsonl** contains timing numbers and route labels only. Existing Freefall history, CLI diagnostics and task storage are separate and may contain text. macOS still manages app preferences and privacy permissions.

To remove the installation, quit the local app and run `./scripts/assistant uninstall`. This stops the managed model server and removes the generated app, runtime data including the local brain database, logs, cache, model and engine. It preserves config and user modules. Run setup and build to restore it. Externally managed Whisper and SSH processes and original music files stay in place.

## Speech feedback and caching

At startup Freefall warms its own Whisper server once with one second of generated silence. The result is discarded. The duration goes to local/logs/services.log. The voice timing in timings.jsonl measures the wait after releasing push-to-talk, which may be short if transcription started during a pause.

The companion shows recognition, launch or Spark planning progress. If a previous task still owns control, say “Chat, stop” or press Escape twice before retrying. Known mishearings can be added as exact prefixes or phrases. For example, “Your chair, open Blackboard” maps to the same Firefox shortcut as “Yo Chat, open Blackboard”.

The optional local classifier remembers up to 64 successful app-opening interpretations in memory, keyed by a hash of the request. Configuration reload or restart clears them. Every action still passes through the safety gate. Screenshots, click positions and previous action results are never reused by this cache.
