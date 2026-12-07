# Translating ROMarr

ROMarr's web UI reads its strings from one JSON file per language in
`romarr/locales/`, named by the language code (`de.json` is German).

Each key is the English text exactly as the UI shows it, and its value is the
translation:

```json
{
  "_language": "Deutsch",
  "Games": "Spiele",
  "Interactive Search": "Interaktive Suche"
}
```

- `_language` is the language's own name, shown in Settings > General >
  Language. Other keys that start with `_` are notes and are ignored.
- A string with no translation stays in English, so a partial file is fine.
- The language is picked in this order: Settings > General > Language, then
  the browser's language, then English.

## What is translated so far

The sidebar, the page titles, the language picker and the Save button. The
rest of the UI is still English text in `romarr/ui.py`; moving a string to a
translation means wrapping it in `t('...')` there and adding its key to each
language file.

## Adding a language

1. Copy `romarr/locales/de.json` to `romarr/locales/<code>.json`, where
   `<code>` is a two- or three-letter language code such as `fr` or `pt-br`.
2. Set `_language` and translate the values. Keep the keys as they are.
3. Run `python -m pytest tests/test_i18n.py`. It checks that every key is a
   string the UI really shows.
