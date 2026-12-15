# Mac app localization

The packaged app uses the system language and falls back to English. Edit the English-keyed interface strings in [Localizable.xcstrings](Resources/Localizable.xcstrings) and macOS permission prompts in [InfoPlist.xcstrings](Resources/InfoPlist.xcstrings). Keep the English permission descriptions in sync with Freefall-Info.plist.

The Command Line Tools build has no Xcode resource phase. Before signing, `scripts/bundle.sh` runs `scripts/localize.py` to write native string tables in the app’s language directories. It uses the Python standard library and handles flat string units. Variations and unsupported formatting fail the build. A bare `swift build` produces unbundled binaries with English defaults.

## Adding text

- SwiftUI string literals use the default table. Use `String(localized:)` for a string built before it reaches a view. Add its key and both translations to the catalog manually.
- Give ambiguous labels separate keys with English defaults. The approval button uses `confirmation.now` and the task heading uses `Now`.
- Keep argument types and positions intact. To move the countdown before the action, use `%2$lld` for the number and `%1$@` for the action.
- Interpolate port numbers as `String(port)` with a `%@` placeholder. Numeric interpolation can insert a thousands separator.
- Translate the display value only. Keep consent identifiers, provider names used as picker tags, settings keys, executable commands and protocol values stable. User and model text remain in their original language.
- To ship another language, include it in both catalogs, the build and screenshot language lists, and the coverage tests.

## Review and verification

Review the entries marked **Safety review** first. In each language, check who receives data, whether sharing is active or conditional, and how Private mode limits capture. The countdown shows time left to confirm. A timeout declines the action. Check immediate approval, cancellation and pressing Esc twice. Verify that Dry-run and Guide cannot be mistaken for modes that act.

The offline tests check literal lookups in Swift source against the catalog. If a lookup uses a runtime key, cover its possible values explicitly, as the tests do for settings panes and step statuses. The Swift tests also check how Foundation renders port numbers in different locales.

From the repository root, run the offline checks and build on macOS.

```sh
python3 -m pytest tests/test_app_localization.py
app/scripts/test.sh
FREEFALL_CONFIG=debug app/scripts/bundle.sh
```

On a Mac set up for UI review, the existing shot script accepts a language argument. It uses separate preview bundles and writes the images under `.scratch/ui/<language>/`.

```sh
app/scripts/ui-shots.sh windows en
app/scripts/ui-shots.sh windows zh-Hans
app/scripts/ui-shots.sh windows zh-Hant
```

Inspect the popover, onboarding, disclosure, settings and history in both appearances. Check confirmation labels with the overlay demo and verify English fallback in the packaged app with an unsupported preferred language.
