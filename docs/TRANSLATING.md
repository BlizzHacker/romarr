# Translating ROMarr

ROMarr's web UI reads one flat JSON file per language in
`romarr/locales/`, named by the language code (`de.json` is German).
The English source catalog is `romarr/locales/en.json`. Its keys and values
are the exact English strings. This file is a translation template, not a
runtime language dictionary.

```json
{
  "_language": "Deutsch",
  "Games": "Spiele",
  "Interactive Search": "Interaktive Suche"
}
```

- Keep the English keys unchanged. `_language` is the native language name
  shown in Settings > General > Language. Other underscore keys are metadata.
- Missing translations display English; omit an untranslated key instead of
  committing an empty value. Technical terms can keep their English spelling.
- Settings > General > Language overrides the browser; English is the final
  fallback.

## Find and add missing strings

```sh
python scripts/i18n_coverage.py --locale de --page settings
python scripts/i18n_coverage.py --locale de --page general --missing
python scripts/i18n_coverage.py --locale de --page clients --json
python -m pytest tests/test_i18n.py tests/test_i18n_dom.py tests/test_i18n_coverage.py
```

Use a renderer slug such as `general`, `clients`, or `libraries`; `settings`
combines the current Settings navigation pages. The report considers literal
`t()` calls, common Settings field helpers, and static text and accessibility
attributes in page-renderer source. It is an approximate checklist, **not** a
live-browser completeness score: shared helpers, conditional states, nested
HTML, dynamic messages and proper names may need manual review. The report
counts a value equal to the English key as a fallback. The German Settings
report lists a small set of exact invariant names and technical literals
separately, with the reason for each. CI checks the registered catalogs and
guards measured German Settings coverage against regressions.

To add a supported string, first check it in the rendered UI. Add the exact
English text as both key and value in `en.json`, then add the localized value
with the same key to the target locale. The DOM already localizes supported
controls, labels and help text, including `placeholder`, `title` and
`aria-label`. Use an existing `t()` or `data-i18n` pattern for an unmarked
surface; never localize game names or dynamic records. Leave
`data-no-i18n` content alone, and preserve meaningful placeholders.

To add a language, copy the template to `<code>.json`, set `_language` to its
native name, translate the common navigation and controls, and remove
untranslated entries. Check the result in a browser and run the tests above.

## Optional community translation hosting

No hosted project is linked yet. Use **one** provider and send translation
changes through a reviewed pull request. Leave the English template
maintainer-owned and preserve every locale's native `_language` value.

- **Weblate:** create a component using the Git repository and integration
  branch, format **JSON file**, mask `romarr/locales/*.json`, monolingual base
  file `romarr/locales/en.json`. Review the preview to ensure generated
  changes retain locale filenames and metadata. [Weblate JSON setup](https://docs.weblate.org/en/latest/formats/json.html)
- **Crowdin:** use the following map as a starting point. Set English as the
  source language, use the existing runtime language codes (map variants
  explicitly where needed), and skip untranslated strings in exports.
  [Crowdin file maps](https://support.crowdin.com/developer/configuration-file/)

```yaml
files:
  - source: /romarr/locales/en.json
    translation: /romarr/locales/%two_letters_code%.json
```

Before enabling synchronization, review how the provider handles untranslated
strings, language aliases and the metadata field. Never commit credentials,
enable direct writes to `main`, or publish a provider integration from an
unreviewed export.

The All Capabilities page also uses the locale files for its labels, filters, and guidance. Run the coverage checks against the current source rather than relying on a fixed translation count.
