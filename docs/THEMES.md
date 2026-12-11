# Themes

ROMarr's web UI, desktop app and Android app can wear any of a gallery of
themes, and you can make your own and share it. Open **Settings → Themes**
(or **More themes…** under Appearance in the sidebar).

- **Apply** switches this browser to the theme. The choice is per browser,
  like the Dark/Light/Warm buttons and the accent swatches it sits alongside.
- **Edit a copy** opens the editor with that theme's colours. The whole page
  previews your changes as you make them, and the editor tells you straight
  away if some text would be hard to read.
- **Import a theme** takes a file someone shared, or its pasted text.
- **Download** saves any theme as a file you can share.

Themes you save or import are kept in ROMarr's settings, so they follow you to
every browser that signs in. Pressing Dark, Light or Warm in the sidebar leaves
a theme; an accent swatch picked on top of a theme keeps it.

## The format

A theme is a small JSON file. This is the whole of one:

```json
{
  "romarr_theme": 1,
  "id": "midnight",
  "name": "Midnight",
  "author": "ROMarr",
  "description": "True black for OLED screens, so dark pixels switch off.",
  "base": "dark",
  "radius": "default",
  "colors": {
    "bg": "#000000",
    "surface": "#0c0d10",
    "surface-2": "#14161b",
    "surface-3": "#1e2128",
    "rail": "#000000",
    "rail-2": "#121419",
    "line": "#1f232b",
    "line-soft": "#15181e",
    "fg": "#eceef3",
    "fg-2": "#b9bfcc",
    "dim": "#8b92a1",
    "ok": "#3ecf6d",
    "warn": "#f0a92c",
    "bad": "#f4645f",
    "info": "#5aa2e8",
    "art": "#050608",
    "accent": "#5aa2f0"
  }
}
```

| Field | Required | What it is |
| --- | --- | --- |
| `romarr_theme` | yes | The format version. Always `1` for now. |
| `id` | yes | 2–40 lowercase letters, digits or hyphens. A shipped theme's file is named `<id>.json`. |
| `name` | yes | Up to 40 characters, shown in the gallery. |
| `author` | no | Up to 40 characters: your name or handle. |
| `description` | no | Up to 160 characters. |
| `base` | yes | `dark`, `light` or `sepia`: which built-in mode supplies the shadows and tells the browser whether scrollbars and form controls should be dark or light. |
| `radius` | no | `sharp`, `default` or `round` corners. |
| `colors` | yes | One `#rrggbb` colour for every token below. `#rgb` is accepted and expanded. |

### Colour tokens

| Token | Used for |
| --- | --- |
| `bg` | The page background |
| `surface` | Cards and panels |
| `surface-2` | Raised cards, inputs and hover rows |
| `surface-3` | Badges, scrollbars and pressed controls |
| `rail` | The sidebar |
| `rail-2` | Sidebar hover |
| `line` | Borders |
| `line-soft` | Faint dividers |
| `fg` | Main text |
| `fg-2` | Secondary text and sidebar links |
| `dim` | Muted text, hints and labels |
| `ok` | Success |
| `warn` | Warnings |
| `bad` | Errors |
| `info` | Information |
| `art` | Behind game cover art while it loads |
| `accent` | Buttons, links, the active page. ROMarr works out readable link text and button labels from it, so any accent works. |

## What a theme can and cannot do

A theme is data, not a stylesheet. It changes colours and corner roundness and
nothing else: no CSS, no fonts, no images, no URLs and no script. ROMarr
refuses any field it does not know, any colour that is not a plain hex value,
and names containing `< > { } \ ` ;`. It checks every value again in the
browser before painting it. So a theme you import from a stranger can look
unusual, but it cannot run code, load anything from the internet or hide part
of a page.

It also has to stay readable. These pairs must clear WCAG contrast:

| Text | On | Needs |
| --- | --- | --- |
| `fg` | `bg`, `surface`, `surface-2`, `rail` | 4.5:1 |
| `fg-2` | `surface`, `rail` | 4.5:1 |
| `dim`, `ok`, `warn`, `bad`, `info` | `surface` | 3:1 |

And `base` must match: a `dark` base needs a background darker than its text,
`light` and `sepia` the other way round.

## Sharing a theme with everyone

Themes in [`romarr/themes`](../romarr/themes) ship with ROMarr, credited to
their author. There are two ways to add yours:

1. **Without Git:** open a
   [theme submission](https://github.com/BlizzHacker/romarr/issues/new?template=theme_submission.yml),
   paste the downloaded file and add a screenshot.
2. **As a pull request:** add your file as `romarr/themes/<id>.json` and check
   it locally:

   ```bash
   python scripts/validate_theme.py romarr/themes/<id>.json
   ```

   `--write` rewrites a valid file into the canonical form the app's Download
   button produces. The **themes** check runs the same validator on every pull
   request that touches `romarr/themes`, and the full test suite checks the
   gallery again.

Please submit only themes you made or have the right to share. Shipped themes
are part of ROMarr and fall under its MIT license.
