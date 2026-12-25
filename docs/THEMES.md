# Themes

ROMarr's web UI, desktop apps and Android app can wear any of a gallery of
themes, and you can make your own and share it. Open **Settings → Themes**
(or **More themes…** under Appearance in the sidebar).

- **Apply** switches this browser to the theme. The choice is per browser,
  like the Dark/Light/Warm buttons and the accent swatches it sits alongside.
- **Edit a copy** opens the editor with that theme's settings. The whole page
  previews your changes as you make them, and the editor tells you straight
  away if some text would be hard to read and which colour would fix it, and
  offers **Fix readability** to do it for you.
- **Import a theme** takes a file someone shared, or its pasted text.
- **Share** shows the theme's text with **Copy**, **Download** and **Submit to
  the gallery**. Copy works everywhere, including the Android app, which
  cannot save downloaded files.

Themes you save or import are kept in ROMarr's settings, so they follow you to
every browser that signs in. Pressing Dark, Light or Warm in the sidebar leaves
a theme; an accent swatch picked on top of a theme keeps it.

## Global seasonal default

Until you pick your own mode, accent or theme in a browser, ROMarr automatically
rotates through a set of seasonal themes driven by your device's local calendar,
timezone and locale — completely offline, with no network requests or location
tracking:

- **Global holidays:** **Christmas Hearth** (December 18–26), **New Year Midnight**
  (December 30–January 2) and **Harvest Moon** (October 24–November 1).
- **Regional festivals:** **Lunar Lantern** during Lunar New Year in East and
  Southeast Asia, **Sakura Bloom** during cherry blossom season (March 20–April 15)
  in East Asia, and **Diwali Diya** during Diwali in South Asia and regions where
  Diwali is observed.
- **Hemisphere seasons:** **Winter Solstice**, **Spring Equinox**, **Summer Solstice**
  and **Autumn Harvest** follow meteorological seasons and invert automatically
  between the Northern and Southern Hemispheres.

Anyone who already chose their own theme keeps it untouched. Under **Settings →
Themes**, you can override your hemisphere (**Auto**, **Northern** or **Southern**),
pin any seasonal theme year-round, or switch back to **Use seasonal default** at
any time.

## The gallery

| Theme | Kind | What it looks like |
| --- | --- | --- |
| Dark | Dark | ROMarr's own dark mode: cool charcoal with an amber accent. |
| Light | Light | ROMarr's own light mode: bright and crisp for daytime. |
| Warm | Warm | Warm paper with almost no blue, for late nights. |
| Amber Terminal | Dark, Monospace, Scanlines | Amber phosphor on black glass, like an old terminal at night. |
| Arcade Neon | Dark | Late-night arcade: deep purple with hot pink and cyan. |
| Aurora Glass | Dark, Rounded, Frosted glass, Colour glow | Frosted panels floating on a purple and cyan glow, inspired by glassy media-server skins. |
| Cassette Deck | Dark, Monospace, Bevelled, Scanlines | Bevelled gunmetal panels and green readout text, after the classic desktop music player. |
| Cinema Night | Dark | Deep black and a cool cinema blue, in the style of the classic home media server. |
| Console Channel | Light, Rounded, Dots | Clean white and sky blue, after the friendly menus of family game consoles. |
| Desktop 95 | Light, Bevelled | Silver bevelled windows on a teal desktop, the way PCs looked in the nineties. |
| Fjord | Dark | Cool arctic blue-grey with frosty accents. |
| Graphite | Dark | Black, white and grey only, so nothing competes with the cover art. |
| High Contrast | Dark | Black, white and yellow with strong borders, for low vision. |
| Midnight | Dark | True black for OLED screens, so dark pixels switch off. |
| Mint | Light | A soft light mode with a cool green tint. |
| Modern Deck | Dark | Charcoal and bright orange, after the sleek modern skin of the classic player. |
| Neon Sunset | Dark, Rounded, Neon glow, Grid | Synth-pop purple and hot pink over a glowing grid. |
| Paperback | Light, Serif | Cream paper, dark ink and an oxblood accent, set in a book typeface. |
| Pocket Green | Light | Four shades of green, like an old handheld's screen. |
| Spectrum Analyzer | Dark, Monospace, Neon glow, Grid | Black glass and neon bars from green to red, like a music visualizer. |
| Velvet Lounge | Dark, Frosted glass, Colour glow | Plum velvet and rose under a soft glow, like a late-night screening room. |
| Autumn Harvest | Dark, Serif, Colour glow | Seasonal: warm amber foliage, roasted chestnut panels and spiced cider highlights. |
| Christmas Hearth | Dark, Rounded, Frosted glass, Colour glow | Seasonal (Dec 18–26): deep evergreen pine, candlelit hearth gold and crimson berry accents. |
| Diwali Diya | Dark, Rounded, Colour glow | Seasonal (South Asia, Diwali): deep royal indigo lit by warm marigold and brass diya gold. |
| Harvest Moon | Dark, Neon glow | Seasonal (Oct 24–Nov 1): midnight plum twilight with jack-o'-lantern ember and ghostly mint highlights. |
| Lunar Lantern | Dark, Serif, Colour glow | Seasonal (East & SE Asia, Lunar New Year): auspicious lacquer crimson and imperial lantern gold. |
| New Year Midnight | Dark, Rounded, Frosted glass, Colour glow | Seasonal (Dec 30–Jan 2): celebratory midnight indigo with champagne gold and firework sky highlights. |
| Sakura Bloom | Light, Rounded, Colour glow | Seasonal (East Asia, Mar 20–Apr 15): soft blossom petals, warm parchment cards and petal-rose accents. |
| Spring Equinox | Light, Rounded, Dots | Seasonal: sunlit meadow cream, botanical sage and crisp morning sky highlights. |
| Summer Solstice | Light, Rounded, Colour glow | Seasonal: bright coastal sand, sunlit turquoise surf and golden horizon warmth. |
| Winter Solstice | Dark, Frosted glass, Colour glow | Seasonal: deep arctic midnight, frosted slate glass and crisp glacier ice accents. |

Cinema Night, Aurora Glass, Graphite and Velvet Lounge take their cue from
popular community skins for home media servers; Cassette Deck, Modern Deck and
Spectrum Analyzer from classic desktop music-player skins. They are original
colour sets, with no artwork, logos or names taken from those projects.

## Make and submit a theme in five minutes

You never need to write JSON by hand.

1. In ROMarr, open **Settings → Themes** and press **Edit a copy** on the
   theme closest to what you want (or **New theme**).
2. Give it a name, then change colours, the font, the look and the texture.
   The whole page shows your theme as you go.
3. If ROMarr lists a readability problem, press **Fix readability**. **Share**
   stays greyed out until the theme passes every check, so you cannot submit
   one that will be turned away.
4. Press **Save theme**, then **Share → Submit to the gallery**. A GitHub form
   opens with your theme already filled in. Add a screenshot if you like, tick
   the two boxes and submit.
5. Within a minute or two a check replies on your submission: either "passes
   every check" with the file a maintainer adds, or exactly what to change.
   Edit the submission and it checks again.

## The format

A theme is a small JSON file. A complete starter, with every field, is
[`docs/theme-template.json`](theme-template.json). This is one of the shipped
themes:

```json
{
  "romarr_theme": 1,
  "id": "aurora-glass",
  "name": "Aurora Glass",
  "author": "ROMarr",
  "description": "Frosted panels floating on a purple and cyan glow, inspired by glassy media-server skins.",
  "base": "dark",
  "radius": "round",
  "font": "rounded",
  "style": "glass",
  "texture": "glow",
  "colors": {
    "bg": "#0c0f20",
    "surface": "#161a33",
    "surface-2": "#1d2242",
    "surface-3": "#283056",
    "rail": "#0a0c1b",
    "rail-2": "#1b2040",
    "line": "#2b3360",
    "line-soft": "#1d2344",
    "fg": "#eef0ff",
    "fg-2": "#bcc2e6",
    "dim": "#8c93bd",
    "ok": "#4ee08a",
    "warn": "#fbc53d",
    "bad": "#ff7a85",
    "info": "#5cc8ff",
    "art": "#070914",
    "accent": "#b46cf0"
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
| `font` | no | `system` (the default), `rounded`, `serif` or `mono`. |
| `style` | no | The look: `flat` (the default), `bevel`, `glass` or `neon`. |
| `texture` | no | The page background: `none` (the default), `glow`, `grid`, `dots` or `scanlines`. |
| `colors` | yes | One `#rrggbb` colour for every token below. `#rgb` is accepted and expanded. |

`font`, `style` and `texture` need ROMarr 1.30 or newer. Leave them out (or at
their default) and the theme also opens in older releases; the app and the
validator write them only when they are not the default.

### Fonts, looks and textures

| Word | What it does |
| --- | --- |
| `rounded` | A rounded system font where the device has one (Apple devices); elsewhere the normal font. |
| `serif` | A book typeface: Iowan Old Style, Palatino or Georgia, whichever the device has. |
| `mono` | A monospaced font, like a terminal or an old player's readout. |
| `bevel` | Raised buttons and panels and sunken inputs, like a nineties desktop. |
| `glass` | Panels let a blurred hint of the background through. Pairs well with `glow`. |
| `neon` | The accent glows around buttons, the current page and cards. |
| `glow` | Soft light from the accent (top left) and the info colour (bottom right). |
| `grid` | A faint accent-coloured grid with a glow along the bottom. |
| `dots` | A faint dot pattern. |
| `scanlines` | Thin dark lines, like a CRT screen. |

Fonts are the device's own, so nothing is downloaded and a theme looks right
offline. Every effect respects the device's settings: with **reduce
transparency** on, glass panels are solid; with **increase contrast** on,
textures are hidden and glass is solid; and on touch screens the background
scrolls with the page instead of staying fixed, which keeps phones smooth.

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
| `info` | Information, and the second colour of the `glow` texture |
| `art` | Behind game cover art while it loads |
| `accent` | Buttons, links, the active page, and the `glow`, `grid` and `neon` effects. ROMarr works out readable link text and button labels from it, so any accent works. |

## What a theme can and cannot do

A theme is data, not a stylesheet. It changes colours, corner roundness and
the three words above, and nothing else: no CSS, no font files, no images, no
URLs and no script. ROMarr refuses any field it does not know, any word not on
its list, any colour that is not a plain hex value, and names containing
`< > { } \ ` ;`. It checks every value again in the browser before painting
it. So a theme you import from a stranger can look unusual, but it cannot run
code, load anything from the internet or hide part of a page.

It also has to stay readable. These pairs must clear WCAG contrast:

| Text | On | Needs |
| --- | --- | --- |
| `fg` | `bg`, `surface`, `surface-2`, `rail` | 4.5:1 |
| `fg-2` | `surface`, `rail` | 4.5:1 |
| `dim`, `ok`, `warn`, `bad`, `info` | `surface` | 3:1 |

When a pair falls short, the message names a colour that passes, for example
`dim on surface is 1.21:1; it needs 3:1 to stay readable (try #5f5f5f for dim)`.
**Fix readability** in the app and `--fix` in the validator apply those
suggestions: same hue, only as much lighter or darker as it takes.

And `base` must match: a `dark` base needs a background darker than its text,
`light` and `sepia` the other way round.

## Sharing a theme with everyone

Themes in [`romarr/themes`](../romarr/themes) ship with ROMarr, credited to
their author. There are two ways to add yours:

1. **Without Git:** in ROMarr press **Share → Submit to the gallery** on your
   theme (the steps above), or paste a theme file into the empty
   [theme submission](https://github.com/BlizzHacker/romarr/issues/new?template=theme_submission.yml)
   form. A check replies on the submission with the result.
2. **As a pull request:** add your file as `romarr/themes/<id>.json` and check
   it locally:

   ```bash
   python scripts/validate_theme.py romarr/themes/<id>.json
   python scripts/validate_theme.py --fix romarr/themes/<id>.json
   python scripts/validate_theme.py --preview previews romarr/themes/<id>.json
   ```

   `--write` rewrites a valid file into the canonical form the app writes;
   `--fix` also moves unreadable colours to their nearest readable shade;
   `--preview` draws an SVG picture of ROMarr in the theme. The **themes**
   check runs the same validator on every pull request that touches
   `romarr/themes` and attaches those pictures to the run, and the full test
   suite checks the gallery again.

Please submit only themes you made or have the right to share, and keep them
original: no logos, artwork or names copied from other apps. Shipped themes
are part of ROMarr and fall under its MIT license.
