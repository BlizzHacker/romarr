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

## What is translated

Twenty-four languages ship, each with the same 480 strings: German, Spanish,
French, Portuguese, Italian, Dutch, Danish, Swedish, Norwegian (Bokmål),
Finnish, Polish, Czech, Hungarian, Romanian, Greek, Russian, Ukrainian,
Turkish, Japanese, Chinese, Korean, Vietnamese, Indonesian and Hindi. They
cover the sidebar, page titles, buttons, form labels, table headers,
menus, help lines, empty states, toasts, and the placeholder, tooltip and
screen-reader text of controls.

Pages are written in English. The browser swaps any of those elements whose
whole text is a key in the language file, as pages render, so adding a string
needs no change to `romarr/ui.py`: add its exact English text as a key. Data
such as game names, table cells and tiles is never matched, and anything
inside an element marked `data-no-i18n` is left alone. A string built from
pieces (a count, a name) is not translated until the page renders it as one
whole string.

## Adding a language

1. Copy `romarr/locales/de.json` to `romarr/locales/<code>.json`, where
   `<code>` is a two- or three-letter language code such as `fr` or `pt-br`.
2. Set `_language` and translate the values. Keep the keys as they are.
3. Run `python -m pytest tests/test_i18n.py`. It checks that every key is a
   string the UI really shows.
