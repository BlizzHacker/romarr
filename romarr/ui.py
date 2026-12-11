"""The web UI.

Deliberately shaped like Radarr, Sonarr and Lidarr rather than like something
new. Anyone running an *arr stack already knows where things live -- Library,
Wanted, Activity, Settings, System, in that order down a dark rail on the left
-- and an *arr for games that invented its own arrangement would make its users
learn a layout for no benefit.

Where the concepts differ, the difference is real rather than cosmetic:

  * a Quality Profile has no meaning for a cartridge dump. There is no bitrate;
    what actually distinguishes two dumps of the same game is region, revision
    and whether it is a hack or a beta. So Profiles here rank regions.
  * Movies/Series/Artists become Games, and the Calendar has no equivalent at
    all -- a ROM has no air date -- so it is not in the nav rather than being
    present and permanently empty.

One file, no build step, no framework. This runs in a 512MB container beside a
download client and a database.
"""

from html import escape
import json
import os
import struct
import zlib
from functools import lru_cache

from . import ui_themes

CSS = """
*{box-sizing:border-box;margin:0;padding:0}

/* ---- the theme -----------------------------------------------------------
   One accent, three modes. Every colour below is a token because a mode has to
   be nothing but a block of overrides -- a literal left anywhere in the sheet
   is a patch that stays dark when the operator asks for light, and that is how
   half-themed apps happen.

   Only three tokens are written from script: --accent, and the two that cannot
   be derived in CSS. A colour the user picked has no guaranteed contrast, and
   deciding whether it needs black or white on top of it, or how far to walk it
   before it is legible as link text, is luminance maths CSS has no way to do.
   Everything else here is derived with color-mix so a new accent costs one
   custom-property write rather than a stylesheet. */
/* Forgiving :is() keeps the original theme usable without :has() support. */
:is(:root,
html:not(.sidebar-ready):has(#fallback-mode-dark:checked)){
  color-scheme:dark;
  --bg:#12141a; --surface:#1a1d25; --surface-2:#212734; --surface-3:#2b3240;
  --rail:#0d0f14; --rail-2:#1a1f2a;
  --line:#282e3a; --line-soft:#1f2530;
  --fg:#e8eaf0; --fg-2:#b4bbca; --dim:#89909f;
  --ok:#3ecf6d; --warn:#f0a92c; --bad:#f4645f; --info:#5aa2e8;
  --shadow-1:0 1px 2px rgba(0,0,0,.45);
  --shadow-2:0 2px 6px rgba(0,0,0,.35),0 14px 30px -16px rgba(0,0,0,.8);
  --shadow-3:0 30px 70px -24px rgba(0,0,0,.85);
  --edge:inset 0 1px 0 rgba(255,255,255,.045);
  --art:#0b0d11;
}
:is(:root[data-theme="light"],
html:not(.sidebar-ready):has(#fallback-mode-light:checked)){
  color-scheme:light;
  --bg:#eef1f6; --surface:#fff; --surface-2:#f5f7fb; --surface-3:#e7ebf2;
  --rail:#fff; --rail-2:#eef1f7;
  --line:#dce2ec; --line-soft:#eaeef5;
  --fg:#161b24; --fg-2:#404859; --dim:#697083;
  --ok:#12a150; --warn:#b8760a; --bad:#d43b37; --info:#2b6fbd;
  --shadow-1:0 1px 2px rgba(16,24,40,.06);
  --shadow-2:0 1px 3px rgba(16,24,40,.09),0 14px 30px -18px rgba(16,24,40,.32);
  --shadow-3:0 34px 70px -26px rgba(16,24,40,.38);
  --edge:inset 0 1px 0 rgba(255,255,255,.9);
  --art:#e3e8f0;
}
/* Easy on the eyes: warm paper, almost no blue, and a deliberately narrow
   contrast range. It is a light mode you can sit in after midnight -- pure
   white at 2am is the thing being avoided, so the surfaces stay dimmer than
   light mode and the ink stays browner than black. */
:is(:root[data-theme="sepia"],
html:not(.sidebar-ready):has(#fallback-mode-sepia:checked)){
  color-scheme:light;
  --bg:#e6dbcb; --surface:#f3ebde; --surface-2:#ece2d2; --surface-3:#dfd2bd;
  --rail:#e0d4c0; --rail-2:#d5c6ae;
  --line:#d2c3ab; --line-soft:#ded0ba;
  --fg:#3d362c; --fg-2:#5e5446; --dim:#8a7f6e;
  --ok:#4f8f56; --warn:#a8742a; --bad:#b5544c; --info:#4c7a9e;
  --shadow-1:0 1px 2px rgba(74,58,36,.09);
  --shadow-2:0 1px 3px rgba(74,58,36,.10),0 12px 26px -16px rgba(74,58,36,.30);
  --shadow-3:0 28px 60px -24px rgba(74,58,36,.36);
  --edge:inset 0 1px 0 rgba(255,255,255,.5);
  --art:#d9cbb4;
}

/* Derived once, here, so no rule below ever names a colour twice. Declared
   after the modes on purpose: these read whatever the mode set, lazily. */
:root{
  --accent:#f2a33c; --accent-text:#f2a33c; --accent-ink:#141414;
  --accent-soft:color-mix(in srgb,var(--accent) 15%,transparent);
  --accent-softer:color-mix(in srgb,var(--accent) 8%,transparent);
  --accent-line:color-mix(in srgb,var(--accent) 42%,transparent);
  --accent-hi:color-mix(in srgb,var(--accent) 86%,#fff);
  --ring:0 0 0 3px color-mix(in srgb,var(--accent) 26%,transparent);
  --panel:var(--surface);
  --r-sm:7px; --r-md:11px; --r-lg:15px; --r-pill:999px;
  --t:.15s cubic-bezier(.4,0,.2,1);
}

html{-webkit-text-size-adjust:100%}
body{background:var(--bg);color:var(--fg);
  font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,
    "Helvetica Neue",Arial,sans-serif;
  -webkit-font-smoothing:antialiased;-moz-osx-font-smoothing:grayscale}
a{color:var(--accent-text);text-decoration:none}
a:hover{text-decoration:underline;text-underline-offset:2px}
::selection{background:var(--accent-soft);color:var(--fg)}
:focus-visible{outline:2px solid var(--accent-text);outline-offset:2px}
*{scrollbar-width:thin;scrollbar-color:var(--surface-3) transparent}
::-webkit-scrollbar{width:11px;height:11px}
::-webkit-scrollbar-track{background:transparent}
::-webkit-scrollbar-thumb{background:var(--surface-3);border-radius:var(--r-pill);
  border:3px solid transparent;background-clip:padding-box}
::-webkit-scrollbar-thumb:hover{background:var(--dim);background-clip:padding-box}

/* ---- rail ---- */
#rail{position:fixed;left:0;top:0;bottom:0;width:222px;background:var(--rail);
  border-right:1px solid var(--line);z-index:20;
  display:flex;flex-direction:column;overflow:hidden}
/* No gap: the brand is one word split into two nodes so that "arr" can
   carry the accent colour, and a flex gap renders it as "ROM arr". */
#brand{display:flex;align-items:center;gap:0;padding:17px 18px 16px;
  font-size:20px;font-weight:700;letter-spacing:-.025em;
  border-bottom:1px solid var(--line-soft);flex:none;overflow:hidden;
  white-space:nowrap}
#brand span{color:var(--accent-text)}
.brand-icon{width:30px;height:27px;margin-right:9px;flex:none;display:block}
#navwrap{flex:1;overflow-y:auto;padding:6px 0 10px}
.navgroup{padding:8px 0 2px}
.navhead{padding:6px 20px;font-size:10.5px;font-weight:600;
  text-transform:uppercase;letter-spacing:.1em;color:var(--dim);opacity:.8}
.nav{display:flex;align-items:center;gap:10px;margin:1px 10px;
  padding:8px 11px;color:var(--fg-2);cursor:pointer;font-size:13.5px;
  border-radius:var(--r-sm);position:relative;
  transition:background var(--t),color var(--t)}
.nav:hover{background:var(--rail-2);color:var(--fg)}
.nav.on{background:var(--accent-soft);color:var(--accent-text);font-weight:600}
/* The active marker is a rounded bar rather than *arr's flat 3px border, and
   it lives on a pseudo-element so the row can keep its own radius. */
.nav.on::before{content:"";position:absolute;left:-6px;top:7px;bottom:7px;
  width:3px;border-radius:var(--r-pill);background:var(--accent)}
.nav .ct{margin-left:auto;font-size:10.5px;font-weight:600;
  background:var(--surface-3);color:var(--dim);padding:1px 7px;
  border-radius:var(--r-pill)}
/* A zero is written as "" rather than "0", which left an empty pill sitting
   in the rail claiming to be a number. */
.nav .ct:empty{display:none}
.nav.on .ct{background:var(--accent);color:var(--accent-ink)}

/* ---- the theme control ----
   In the rail rather than under Settings: it is a comfort control, and a
   comfort control you have to navigate to is one you change once and then
   live with. */
#railfoot{flex:none;border-top:1px solid var(--line-soft);padding:12px 12px 14px;
  background:var(--rail)}
.thm-lbl{font-size:10.5px;font-weight:600;text-transform:uppercase;
  letter-spacing:.1em;color:var(--dim);opacity:.8;margin:0 0 8px 2px}
.thm-modes{display:flex;gap:3px;background:var(--surface-2);padding:3px;
  border-radius:var(--r-sm);margin-bottom:10px}
/* Longhand, not the `font` shorthand: `inherit` is not a family name, so
   `font:600 11px/1.3 inherit` is invalid and the browser drops the whole
   declaration -- a button silently keeps the UA's own font instead. */
.thm{flex:1;padding:5px 4px;font-family:inherit;font-size:11px;
  font-weight:600;line-height:1.3;color:var(--dim);
  background:transparent;border:0;border-radius:5px;cursor:pointer;
  transition:background var(--t),color var(--t)}
.thm:hover{color:var(--fg)}
.thm.on{background:var(--surface);color:var(--fg);box-shadow:var(--shadow-1)}
.thm-accents{display:flex;flex-wrap:wrap;gap:6px}
.sw{width:19px;height:19px;padding:0;border-radius:var(--r-pill);
  border:1px solid rgba(128,128,128,.35);background:var(--sw,var(--accent));
  cursor:pointer;position:relative;transition:transform var(--t)}
.sw:hover{transform:scale(1.14)}
.sw.on{box-shadow:0 0 0 2px var(--rail),0 0 0 4px var(--accent-text)}
.sw.pick{display:grid;place-items:center;overflow:hidden;
  background:conic-gradient(#f2635f,#f2a33c,#7bd88f,#2dd4bf,#5aa2f0,#c084fc,#f2635f)}
.sw.pick input{position:absolute;inset:-4px;width:calc(100% + 8px);
  height:calc(100% + 8px);opacity:0;cursor:pointer;border:0;padding:0}

/* ---- main ---- */
#main{margin-left:222px;min-height:100vh}
#top{position:sticky;top:0;display:flex;align-items:center;gap:14px;
  padding:13px 26px;z-index:10;border-bottom:1px solid var(--line);
  background:color-mix(in srgb,var(--bg) 80%,transparent);
  -webkit-backdrop-filter:saturate(1.6) blur(12px);
  backdrop-filter:saturate(1.6) blur(12px)}
/* Align both desktop header dividers at 60px; preserve mobile drawer sizing. */
@media(min-width:821px){
  #brand,#top{height:60px;min-height:60px;padding-top:0;padding-bottom:0}
  #top{border-bottom-color:var(--line-soft)}
}
#top h1{font-size:17px;font-weight:650;letter-spacing:-.02em;white-space:nowrap}
#top input{flex:1;max-width:420px;padding:8px 13px;background:var(--surface);
  color:var(--fg);border:1px solid var(--line);border-radius:var(--r-sm);
  outline:none;transition:border-color var(--t),box-shadow var(--t)}
#top input:focus{border-color:var(--accent-line);box-shadow:var(--ring)}
.page{padding:20px 24px 44px;max-width:1280px}

/* ---- plugin catalogue ---------------------------------------------------
   A card grid rather than a table. A plugin is a thing you decide to trust,
   and that decision needs the description and the permissions in view at the
   same time -- a table row makes you read across five columns to assemble
   what one card says at a glance. */
.cat-bar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;
  padding:0 0 14px;border-bottom:1px solid var(--line-soft);margin-bottom:16px}
.cat-bar input{flex:1;min-width:220px;padding:9px 13px;background:var(--bg);
  color:var(--fg);border:1px solid var(--line);border-radius:var(--r-sm);
  outline:none;transition:border-color var(--t),box-shadow var(--t)}
.cat-bar input:focus{border-color:var(--accent-line);box-shadow:var(--ring)}
.chip{padding:5px 12px;border-radius:var(--r-pill);border:1px solid var(--line);
  background:var(--bg);color:var(--dim);cursor:pointer;font-size:12px;
  white-space:nowrap;transition:all var(--t)}
.chip:hover{border-color:var(--accent-line);color:var(--fg)}
.chip.on{background:var(--accent);border-color:var(--accent);
  color:var(--accent-ink);font-weight:600}
.chip .n{opacity:.65;margin-left:5px}

/* The scroll the catalogue needs once it is more than a screenful. Bounded
   so the page header and the add-your-own panel stay put while it moves. */
.cat-scroll{max-height:calc(100vh - 340px);min-height:220px;overflow-y:auto;
  padding-right:6px;margin-right:-6px}

.pgrid{display:grid;gap:12px;
  grid-template-columns:repeat(auto-fill,minmax(320px,1fr))}
.pd-head{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:6px 0 12px}
.pd-head h2{margin:0;font-size:22px}
.pd-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:16px;margin:12px 0}
.pd-box{background:var(--bg);border:1px solid var(--line);border-radius:var(--r-md);padding:16px}
.pd-box h3{margin:0 0 10px;font-size:16px}
.pd-box ol,.pd-box ul{margin:6px 0 0 18px;line-height:1.6}
.pd-field{margin:0 0 14px}
.pd-field label{display:block;font-weight:600;margin-bottom:4px}
.pd-field input[type=text],.pd-field input[type=number],.pd-field input[type=password],.pd-field textarea{width:100%;font-size:15px}
.pd-field textarea{min-height:70px}
.pd-field .help{margin-top:4px}
.pd-readme{line-height:1.6;max-width:960px;overflow-wrap:break-word}
.pd-table code{white-space:nowrap}
.pd-readme h3,.pd-readme h4,.pd-readme h5,.pd-readme h6{margin:16px 0 6px}
.pd-code,.pd-out{white-space:pre-wrap;background:var(--surface);border:1px solid var(--line-soft);border-radius:var(--r-sm);padding:10px;overflow:auto;font-size:13px}
.pd-out{max-height:420px}
.pd-table{border-collapse:collapse;margin:8px 0;font-size:14px}
.pd-table td,.pd-table th{border:1px solid var(--line);padding:5px 9px;text-align:left;vertical-align:top}
.pcard{background:var(--bg);border:1px solid var(--line);
  border-radius:var(--r-md);padding:15px 16px;display:flex;
  flex-direction:column;gap:9px;
  transition:border-color var(--t),transform var(--t),box-shadow var(--t)}
.pcard:hover{border-color:var(--accent-line);transform:translateY(-2px);
  box-shadow:var(--shadow-2)}
.pcard.installed{border-left:3px solid var(--ok)}
/* ---- themes page ---- */
.thm-pack{display:flex;align-items:center;gap:8px;margin:-4px 2px 10px;font-size:11.5px}
#theme-pack-name{font-weight:600;color:var(--fg);flex:1;min-width:0;overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap}
#theme-gallery-link{margin-left:auto;white-space:nowrap}
.theme-card.on{border-color:var(--accent-line);box-shadow:var(--ring)}
/* The preview paints with the theme's own colours through --tp-* properties,
   scoped to this box, so the gallery can show every theme at once without
   any of them touching the page around it. */
.theme-prev{display:flex;height:92px;border-radius:var(--r-sm);overflow:hidden;
  border:1px solid var(--tp-line);background:var(--tp-bg)}
.tp-rail{width:28%;background:var(--tp-rail);padding:8px 6px;display:flex;
  flex-direction:column;gap:6px;border-right:1px solid var(--tp-line)}
.tp-rail i{display:block;height:7px;border-radius:4px;background:var(--tp-fg-2);opacity:.45}
.tp-rail i.on{background:var(--tp-accent);opacity:1}
.tp-main{flex:1;padding:10px}
.tp-card{background:var(--tp-surface);border:1px solid var(--tp-line);border-radius:6px;
  padding:8px;display:flex;flex-direction:column;gap:5px;height:100%}
.tp-card span{display:block;height:6px;width:85%;border-radius:3px;background:var(--tp-fg-2);opacity:.7}
.tp-card span.short{width:60%;background:var(--tp-dim)}
.tp-row{display:flex;gap:5px;margin-top:auto;align-items:center}
.tp-row em{display:block;width:34px;height:12px;border-radius:4px;background:var(--tp-accent)}
.tp-row u{display:block;width:8px;height:8px;border-radius:50%;background:var(--tp-ok)}
.tp-row u.bad{background:var(--tp-bad)}
.theme-ed-meta{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));
  gap:10px;margin:6px 0 14px}
.theme-ed-meta label{display:flex;flex-direction:column;gap:4px;font-size:12px;
  font-weight:600;color:var(--fg-2)}
.theme-ed-meta label.wide{grid-column:1/-1}
.theme-ed-colours{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:8px}
.theme-ed-col{display:flex;align-items:center;gap:9px;padding:6px 8px;
  border:1px solid var(--line-soft);border-radius:var(--r-sm);background:var(--surface-2)}
.theme-ed-col input[type=color]{width:34px;height:28px;padding:0;border:1px solid var(--line);
  border-radius:6px;background:none;cursor:pointer;flex:none}
.theme-ed-col span{display:flex;flex-direction:column;font-size:12.5px;line-height:1.3}
.theme-ed-col small{color:var(--dim);font-size:11px;font-family:monospace}
.theme-problems{margin:10px 0 0 18px;color:var(--bad);font-size:12.5px;line-height:1.5}
.pcard h4{font-size:14px;font-weight:650;display:flex;align-items:center;
  gap:8px;margin:0;letter-spacing:-.01em}
.pcard .by{color:var(--dim);font-size:11px;font-weight:400}
.pcard .desc{color:var(--fg-2);font-size:12.5px;line-height:1.5;flex:1}
.pcard .meta{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.pcard .foot{display:flex;gap:8px;align-items:center;
  border-top:1px solid var(--line-soft);padding-top:10px;margin-top:2px}
.pcard .net{color:var(--dim);font-size:11px;margin-left:auto;text-align:right}
.card .pcard p.help{margin:6px 0 0}
.dot-ok{width:7px;height:7px;border-radius:50%;background:var(--ok);
  display:inline-block;flex:none}
.dot-off{width:7px;height:7px;border-radius:50%;background:var(--surface-3);
  display:inline-block;flex:none}

.panels{display:grid;gap:14px;grid-template-columns:1fr 1fr;margin-top:16px}
@media(max-width:900px){.panels{grid-template-columns:1fr}}
/* A callout, not a card: bordered on one edge so it reads as an aside even
   when it is the third one on the page. */
.panel-note{background:color-mix(in srgb,var(--info) 11%,transparent);
  border:1px solid color-mix(in srgb,var(--info) 32%,transparent);
  border-left:3px solid var(--info);border-radius:var(--r-sm);
  padding:11px 13px;color:var(--fg-2);font-size:12px;line-height:1.55;
  margin-top:10px}
.panel-warn{background:color-mix(in srgb,var(--bad) 11%,transparent);
  border-color:color-mix(in srgb,var(--bad) 32%,transparent);
  border-left-color:var(--bad)}
/* Used by Friends and Discover for an inline block of prose. It had no rule
   at all, so it rendered as loose text in the middle of a card. */
.panel{background:var(--bg);border:1px solid var(--line-soft);
  border-radius:var(--r-md);padding:12px 14px;color:var(--fg-2);
  font-size:12.5px;line-height:1.6}
.field{display:flex;flex-direction:column;gap:5px;margin-bottom:10px}
.field label{font-size:10.5px;font-weight:600;text-transform:uppercase;
  letter-spacing:.07em;color:var(--dim)}
.field input,.field textarea{padding:9px 12px;background:var(--bg);
  color:var(--fg);border:1px solid var(--line);border-radius:var(--r-sm);
  outline:none;font-family:inherit;font-size:13px;line-height:1.5;
  transition:border-color var(--t),box-shadow var(--t)}
.field input:focus,.field textarea:focus{border-color:var(--accent-line);
  box-shadow:var(--ring)}
.field textarea{resize:vertical;min-height:58px}
.field input:disabled{color:var(--dim);background:var(--surface-2);
  cursor:not-allowed}
.empty-cat{text-align:center;padding:48px 20px;color:var(--dim)}
.empty-cat b{display:block;color:var(--fg);margin-bottom:6px;font-size:15px}
.hide{display:none !important}

/* ---- shared ---- */
.btn{padding:8px 16px;background:var(--accent);color:var(--accent-ink);
  font-weight:600;border:0;border-radius:var(--r-sm);cursor:pointer;
  font-size:13px;line-height:1.35;
  transition:filter var(--t),box-shadow var(--t),transform var(--t)}
.btn:hover:where(:not(:disabled)){filter:brightness(1.07);box-shadow:var(--shadow-1)}
.btn:active{transform:translateY(1px)}
.btn:disabled{opacity:.55;cursor:default;filter:none;transform:none}
.btn.ghost{background:var(--surface);color:var(--fg);
  border:1px solid var(--line);box-shadow:var(--edge)}
.btn.ghost:hover:where(:not(:disabled)){background:var(--surface-2);border-color:var(--accent-line);
  filter:none}
.btn.ghost.accent-label{color:var(--accent-text);font-weight:700}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.card{background:var(--surface);border:1px solid var(--line);
  border-radius:var(--r-lg);padding:16px 18px;margin-bottom:14px;
  box-shadow:var(--shadow-1),var(--edge)}
/* The accent tick. It is the one place the operator's chosen colour appears
   on every page, which is what makes the choice feel like it took. */
.card h3{font-size:14px;font-weight:650;letter-spacing:-.01em;
  margin-bottom:10px;color:var(--fg);display:flex;align-items:center;gap:9px}
.card h3::before{content:"";flex:none;width:3px;height:14px;border-radius:2px;
  background:var(--accent)}
.card p.help{color:var(--dim);font-size:12px;line-height:1.45;margin:-4px 0 12px;max-width:74ch}
.help{color:var(--dim);font-size:12px;line-height:1.5;max-width:74ch}
details.disclosure{border:1px solid var(--line-soft);border-radius:var(--r-md);
  background:var(--bg);padding:10px 12px;margin:10px 0}
details.disclosure>summary{cursor:pointer;font-size:12.5px;font-weight:600;
  color:var(--fg);list-style:none;display:flex;align-items:center;gap:8px}
details.disclosure>summary::-webkit-details-marker{display:none}
details.disclosure>summary::before{content:"▸";font-size:11px;color:var(--accent-text);transition:transform var(--t)}
details.disclosure[open]>summary::before{transform:rotate(90deg)}
details.disclosure[open]>summary{margin-bottom:10px;padding-bottom:8px;border-bottom:1px solid var(--line-soft)}
.compact-bar{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.compact-bar input,.compact-bar select{width:auto;min-width:140px;flex:1;padding:7px 10px;font-size:12.5px}
.compact-list{display:flex;flex-direction:column;gap:8px}
.compact-item{background:var(--bg);border:1px solid var(--line-soft);border-radius:var(--r-md);padding:10px 12px}
.compact-item:hover{border-color:var(--line)}
table{width:100%;border-collapse:collapse}
th,td{text-align:left;padding:10px 12px;border-bottom:1px solid var(--line-soft);
  vertical-align:top;font-size:13px}
th{color:var(--dim);font-size:10.5px;font-weight:600;text-transform:uppercase;
  letter-spacing:.07em;background:var(--surface-2)}
thead th:first-child{border-top-left-radius:var(--r-sm)}
thead th:last-child{border-top-right-radius:var(--r-sm)}
tbody tr{transition:background var(--t)}
tbody tr:hover td{background:var(--surface-2)}
tbody tr:last-child td{border-bottom:0}
/* Queue and History put a table straight on the page with no card around it,
   so the table has to carry its own chrome there. */
#page>table{background:var(--surface);border:1px solid var(--line);
  border-radius:var(--r-lg);box-shadow:var(--shadow-1),var(--edge);
  overflow:hidden}
.mini{padding:4px 12px;font-size:12px;border:1px solid var(--line);
  background:var(--surface);color:var(--fg);border-radius:var(--r-sm);
  cursor:pointer;margin-left:6px;transition:all var(--t)}
.mini:hover{border-color:var(--accent-line)}
.mini.accent{background:var(--accent);color:var(--accent-ink);
  border-color:var(--accent)}
.okt{color:var(--ok);font-size:12px}
.pill{font-size:11px;padding:2px 10px;border-radius:var(--r-pill);
  border:1px solid var(--line);background:var(--surface-2);color:var(--fg-2);
  display:inline-block;white-space:nowrap;font-weight:500}
.pill.grabbed{color:var(--info);border-color:color-mix(in srgb,var(--info) 45%,transparent);
  background:color-mix(in srgb,var(--info) 13%,transparent)}
.pill.imported{color:var(--ok);border-color:color-mix(in srgb,var(--ok) 45%,transparent);
  background:color-mix(in srgb,var(--ok) 13%,transparent)}
.pill.failed{color:var(--bad);border-color:color-mix(in srgb,var(--bad) 45%,transparent);
  background:color-mix(in srgb,var(--bad) 13%,transparent)}
.pill.queued{color:var(--warn);border-color:color-mix(in srgb,var(--warn) 45%,transparent);
  background:color-mix(in srgb,var(--warn) 13%,transparent)}
/* An empty page is a state, not an accident. Given a dashed enclosure it
   reads as "there is a place for things here and it is empty" rather than as
   a page that failed to load. */
.empty{color:var(--dim);padding:40px 20px;text-align:center;font-size:13px;
  background:var(--surface-2);border:1px dashed var(--line);
  border-radius:var(--r-lg)}
label{display:block;font-size:12.5px;color:var(--dim);margin-bottom:5px}
/* `input:not([type])` is in here because most of this UI writes a bare
   <input>, and an attribute selector does not match an attribute that is not
   written -- which is how half the fields kept the browser default box. */
input:not([type]),input[type=text],input[type=number],input[type=password],
input[type=search],select,textarea{
  width:100%;padding:9px 12px;background:var(--bg);color:var(--fg);
  border:1px solid var(--line);border-radius:var(--r-sm);outline:none;
  font-size:13px;font-family:inherit;
  transition:border-color var(--t),box-shadow var(--t)}
input:focus,select:focus,textarea:focus{border-color:var(--accent-line);
  box-shadow:var(--ring)}
.field{margin-bottom:14px;max-width:420px}
.rp-selector{position:relative;display:inline-block;width:100%}
.rp-selector input.rp-input{box-sizing:border-box;width:100%;min-height:38px;
  padding:9px 34px 9px 36px;border:1px solid var(--line);border-radius:var(--r-sm);
  background:var(--bg);color:var(--fg);font:inherit;font-size:13px;outline:none;
  cursor:pointer;transition:border-color var(--t),box-shadow var(--t)}
.rp-selector input.rp-input:focus{border-color:var(--accent-line);box-shadow:var(--ring);cursor:text}
.rp-selector input.rp-input::placeholder{color:var(--dim);opacity:1}
.rp-selector .rp-search-icon{position:absolute;left:11px;top:50%;width:16px;height:16px;
  transform:translateY(-50%);color:var(--dim);pointer-events:none}
.rp-selector .rp-arrow-icon{position:absolute;right:11px;top:50%;width:14px;height:14px;
  transform:translateY(-50%);color:var(--dim);pointer-events:none;transition:transform .15s ease}
.rp-selector.open .rp-arrow-icon{transform:translateY(-50%) rotate(180deg)}
.rp-dropdown{position:absolute;top:calc(100% + 4px);left:0;right:0;min-width:200px;
  background:var(--surface);border:1px solid var(--line);border-radius:var(--r-sm);
  box-shadow:var(--shadow-2);max-height:240px;overflow-y:auto;z-index:1000;display:none}
.rp-selector.open .rp-dropdown{display:block}
.rp-opt{padding:7px 12px;font-size:13px;color:var(--fg);cursor:pointer;
  display:flex;align-items:center;justify-content:space-between;user-select:none}
.rp-opt:hover,.rp-opt.focused{background:var(--surface-2);color:var(--fg)}
.rp-opt.selected{font-weight:600;color:var(--accent-text)}
.rp-opt.disabled{color:var(--dim);cursor:default}
.rp-divider{height:1px;background:var(--line);margin:4px 0}
.rp-no-match{padding:9px 12px;font-size:12px;color:var(--dim);text-align:center}
table .rp-selector input.rp-input{min-height:30px;padding:5px 28px 5px 28px;font-size:11.5px}
table .rp-selector .rp-search-icon{left:8px;width:13px;height:13px}
table .rp-selector .rp-arrow-icon{right:8px;width:12px;height:12px}
.check{display:flex;align-items:center;gap:9px;margin-bottom:11px;
  color:var(--fg);font-size:13px;cursor:pointer}
.check input{width:16px;height:16px;accent-color:var(--accent);flex:none}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(158px,1fr));
  gap:16px}
.tile{background:var(--surface);border:1px solid var(--line);
  border-radius:var(--r-md);overflow:hidden;box-shadow:var(--shadow-1);
  transition:transform var(--t),box-shadow var(--t),border-color var(--t)}
.tile:hover{transform:translateY(-3px);box-shadow:var(--shadow-2);
  border-color:var(--accent-line)}
/* background-color only: the cover comes in as an inline background-image and
   a shorthand here would be overridden by it, taking the placeholder with it. */
.tile .art{aspect-ratio:3/4;background-color:var(--art);background-position:center;
  background-size:cover;background-repeat:no-repeat;display:block}
.tile .nm{padding:10px 10px 2px;font-size:12.5px;line-height:1.35;
  font-weight:500}
.tile .pf{padding:2px 10px 10px;font-size:11px;color:var(--dim)}
/* A month, seven columns wide. Squares carry a count, so an empty month is
   visibly empty rather than indistinguishable from a month that failed to
   load -- the failure mode the old Calendar page had permanently. */
.cal{display:grid;grid-template-columns:repeat(7,1fr);gap:5px}
.cal .dow{font-size:10.5px;color:var(--dim);text-align:center;padding:2px 0;
  text-transform:uppercase;letter-spacing:.06em}
.cal button{background:var(--bg);border:1px solid var(--line-soft);
  border-radius:var(--r-sm);padding:6px 4px;min-height:52px;cursor:pointer;
  display:flex;flex-direction:column;align-items:center;justify-content:center;
  gap:2px;color:var(--fg-2);font-size:12px;transition:border-color var(--t)}
.cal button:hover{border-color:var(--accent-line)}
.cal button.on{border-color:var(--accent);background:var(--surface);
  color:var(--fg)}
.cal button.none{opacity:.42;cursor:default}
.cal button.pad{background:none;border:none;cursor:default;min-height:0}
.cal button b{font-size:11px;font-weight:650;color:var(--accent)}
/* Stat blocks, as tiles rather than a row of loose numbers. */
.st{display:grid;grid-template-columns:repeat(auto-fill,minmax(140px,1fr));
  gap:10px}
.st div{min-width:0;background:var(--bg);border:1px solid var(--line-soft);
  border-radius:var(--r-md);padding:12px 14px}
.st b{display:block;font-size:22px;font-weight:650;letter-spacing:-.02em;
  line-height:1.2}
.st span{font-size:11.5px;color:var(--dim)}
.dot{width:8px;height:8px;border-radius:50%;display:inline-block;
  margin-right:7px;background:var(--surface-3)}
.dot.up{background:var(--ok);box-shadow:0 0 0 3px color-mix(in srgb,var(--ok) 22%,transparent)}
.dot.down{background:var(--bad);box-shadow:0 0 0 3px color-mix(in srgb,var(--bad) 22%,transparent)}
.dot.warn{background:var(--warn);box-shadow:0 0 0 3px color-mix(in srgb,var(--warn) 22%,transparent)}
.tabs{display:flex;gap:4px;border-bottom:1px solid var(--line);
  margin-bottom:18px}
.tab{padding:9px 15px;cursor:pointer;color:var(--dim);font-size:13px;
  font-weight:500;border-bottom:2px solid transparent;margin-bottom:-1px;
  border-radius:var(--r-sm) var(--r-sm) 0 0;transition:all var(--t)}
.tab:hover{color:var(--fg);background:var(--surface-2)}
.tab.on{color:var(--accent-text);border-bottom-color:var(--accent)}
.modal{position:fixed;inset:0;background:color-mix(in srgb,#000 55%,transparent);
  -webkit-backdrop-filter:blur(3px);backdrop-filter:blur(3px);z-index:60;
  display:flex;align-items:flex-start;justify-content:center;
  padding:60px 20px;overflow-y:auto;animation:fade .16s ease}
.modal .box{background:var(--surface);border:1px solid var(--line);
  border-radius:var(--r-lg);width:100%;max-width:520px;padding:22px 24px;
  box-shadow:var(--shadow-3);animation:rise .2s cubic-bezier(.2,.8,.3,1)}
.modal h3{font-size:16px;font-weight:650;letter-spacing:-.01em;margin-bottom:4px}
.modal .sub{color:var(--dim);font-size:12.5px;margin-bottom:18px}
.modal .foot{display:flex;gap:8px;margin-top:20px;align-items:center;
  flex-wrap:wrap}
.modal .foot .sp{margin-left:auto}
@keyframes fade{from{opacity:0}}
@keyframes rise{from{opacity:0;transform:translateY(10px) scale(.985)}}
.btn.danger{background:transparent;color:var(--bad);
  border:1px solid color-mix(in srgb,var(--bad) 50%,transparent)}
.btn.danger:hover{background:color-mix(in srgb,var(--bad) 12%,transparent);
  filter:none}
.pick{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.pick button{padding:14px;background:var(--bg);border:1px solid var(--line);
  color:var(--fg);border-radius:var(--r-md);cursor:pointer;text-align:left;
  font-family:inherit;font-size:13px;font-weight:600;line-height:1.4;
  transition:all var(--t)}
.pick button[aria-pressed=true]{border-color:var(--accent);background:var(--accent-softer)}
.pick button:hover{border-color:var(--accent-line);background:var(--surface-2);
  transform:translateY(-1px)}
.pick small{display:block;color:var(--dim);font-size:11px;margin-top:3px;
  font-weight:400}
.rowact{display:flex;gap:6px;justify-content:flex-end}
.rowact button{padding:4px 11px;font-size:12px;background:transparent;
  color:var(--dim);border:1px solid var(--line);border-radius:var(--r-sm);
  cursor:pointer;transition:all var(--t)}
.rowact button:hover{color:var(--accent-text);border-color:var(--accent-line);
  background:var(--accent-softer)}
.testline{font-size:12.5px;margin-top:10px;white-space:pre-line}
.testline.ok{color:var(--ok)}.testline.bad{color:var(--bad)}.testline.warn{color:var(--warn)}
details.adv{margin-top:10px}details.adv>summary{cursor:pointer;color:var(--dim);font-size:12.5px}
.hy-steps{margin:8px 0 12px 18px;padding:0;font-size:13px;line-height:1.6}
.hy-out{margin-top:10px;padding:10px 12px;border:1px solid var(--line);border-radius:var(--r-md);font-size:12.5px}
.hy-out .ln{white-space:pre-line;margin:2px 0}.hy-out .ln.ok{color:var(--ok)}
.hy-out .ln.bad{color:var(--bad)}.hy-out .ln.warn{color:var(--warn)}
.toast{position:fixed;right:22px;bottom:22px;background:var(--surface);
  border:1px solid var(--line);border-left:3px solid var(--accent);
  border-radius:var(--r-md);padding:13px 17px;max-width:380px;z-index:98;
  font-size:13px;color:var(--fg);box-shadow:var(--shadow-2);
  animation:toastin .22s cubic-bezier(.2,.8,.3,1)}
@keyframes toastin{from{opacity:0;transform:translateY(10px)}}
details summary{list-style:none}
details summary::-webkit-details-marker{display:none}
details summary::before{content:"\\25B8 ";color:var(--accent-text)}
details[open] summary::before{content:"\\25BE "}
code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
  font-size:.92em;background:var(--surface-2);padding:1px 5px;
  border-radius:4px;color:var(--fg-2)}

/* Narrow, not collapsed. Every nav entry here is a word -- there is no icon
   set to fall back on -- so the old 56px rail hid the labels and left a
   column of blank clickable boxes. It gives up width instead. */
@media(max-width:820px){
  #rail{width:168px}
  #main{margin-left:168px}
  #brand{font-size:17px;padding:14px 13px 13px}
  .navhead{padding:5px 14px}
  .nav{padding:7px 9px;margin:1px 7px;font-size:13px;gap:6px}
  .nav.on::before{left:-5px}
  #top{padding:11px 14px}
  .page{padding:16px 14px 40px}
  #railfoot{padding:10px 9px 12px}
  .thm{font-size:10px;padding:5px 2px}
  .sw{width:17px;height:17px}
  .grid{grid-template-columns:repeat(auto-fill,minmax(126px,1fr));gap:12px}
  .pgrid{grid-template-columns:1fr}
  .panels{grid-template-columns:1fr}
}
@media(max-width:540px){
  #rail{width:138px}
  #main{margin-left:138px}
  #brand{font-size:15px;padding:13px 10px 12px}
  .nav{padding:7px 8px;margin:1px 5px;font-size:12.5px}
  .thm-modes{flex-direction:column;gap:2px}
  .thm-accents{justify-content:center;gap:5px}
  .page{padding:14px 12px 36px}
  .card{padding:15px 14px}
  th,td{padding:8px 8px}
}
@media(prefers-reduced-motion:reduce){
  *,*::before,*::after{transition:none !important;animation:none !important}
}
/* ---- responsive category navigation ---- */
#rail{width:222px;min-height:0}
#navwrap{flex:1 1 auto;min-height:0;overscroll-behavior:contain}
.navgroup{padding:6px 0 2px}
.navhead{display:flex;align-items:center;gap:9px;width:calc(100% - 20px);
  min-height:40px;margin:1px 10px;padding:8px 11px;border-radius:7px;
  font-family:inherit;font-weight:650;font-size:13px;line-height:1.3;
  letter-spacing:normal;text-transform:none;
  color:var(--fg-2);opacity:1;cursor:pointer}
.navhead:hover{background:var(--rail-2);color:var(--fg)}
.navhead.active-parent{background:color-mix(in srgb,var(--accent) 14%,var(--rail-2));
  color:var(--accent-text);box-shadow:inset 3px 0 0 var(--accent)}
#rail summary::before{content:none}
.group-icon{width:19px;flex:none;text-align:center;color:var(--dim)}
.settings-glyph{display:block;width:16px;height:16px;margin:auto;stroke:currentColor}
.active-parent .group-icon{color:var(--accent-text)}
.group-title{flex:1}
.navlinks{margin-left:36px;padding:3px 0 5px;border-left:1px solid var(--line-soft)}
.navgroup:not([open]) .navlinks{display:none}
.navlinks .nav{margin:1px 10px 1px 9px;padding:7px 9px;min-height:34px;
  font-size:13px;text-decoration:none}
.navlinks .nav.on::before{left:-11px;top:4px;bottom:4px;width:4px}
.parent-count{font-size:10.5px;padding:1px 7px;border-radius:var(--r-pill);
  background:var(--surface-3);color:var(--dim)}
.navgroup[open] .parent-count,.parent-count:empty{display:none!important}
#sidebar-menu,#sidebar-close,#sidebar-scrim{display:none}
#sidebar-menu,#sidebar-close{flex:none;border:1px solid var(--line);
  border-radius:7px;background:var(--surface);color:var(--accent-text);cursor:pointer}
#sidebar-menu{padding:6px 10px;font-size:18px;line-height:1.2}
#sidebar-close{position:absolute;right:12px;top:14px;width:32px;height:32px;
  align-items:center;justify-content:center;font-size:22px;line-height:1}
#railfoot{min-height:0;max-height:55vh;max-height:55dvh;overflow-y:auto;
  overscroll-behavior:contain}
@media(min-width:701px) and (max-width:820px){#main{margin-left:222px}}
@media(max-width:700px){
  #rail{width:min(82vw,270px);z-index:70;bottom:auto;
    top:var(--sidebar-visual-top,0px);height:100vh;height:var(--sidebar-visual-height,100dvh);
    transform:translateX(-105%);visibility:hidden;
    transition:transform .2s ease}
  #rail.drawer-open{transform:none;visibility:visible}
  #main{margin-left:0}
  #sidebar-menu{display:block}
  html.sidebar-ready #sidebar-close{display:flex}
  #brand{font-size:20px;padding:17px 50px 16px 18px}
  #sidebar-scrim:not([hidden]){display:block;position:fixed;inset:0;z-index:69;
    background:rgba(0,0,0,.6);touch-action:none}
  html.sidebar-drawer-open,html.sidebar-drawer-open body{overflow:hidden}
  #railfoot{padding-bottom:max(12px,env(safe-area-inset-bottom,0px))}
  #top{gap:10px}
  #top input{min-width:0}
}
[hidden]{display:none!important}

/* Appearance is independently expandable and remains reachable on short screens. */
#railfoot{padding:0}
#appearance-toggle{display:flex;align-items:center;gap:9px;position:sticky;top:0;
  z-index:1;background:var(--rail);min-height:44px;padding:12px 15px;
  color:var(--fg-2);font-size:12.5px;font-weight:650;cursor:pointer}
#appearance-panel{padding:10px 12px 14px;border-top:1px solid var(--line-soft)}
.appearance-chevron{margin-left:auto;width:12px;height:12px;fill:none;
  stroke:currentColor;stroke-width:1.5}
#appearance-details[open] .appearance-chevron{transform:rotate(180deg)}
#rail .thm-modes{flex-direction:row}
#rail .thm-accents{justify-content:space-between;gap:5px}
#rail .sw{width:22px;height:22px;flex:none;margin:0}
#rail .sw.pick{display:block}
.thm-fallback,.sw-fallback{display:none}
html:not(.sidebar-ready) .thm[data-theme-set],
html:not(.sidebar-ready) .sw[data-accent],
html:not(.sidebar-ready) .sw.pick{display:none!important}
html:not(.sidebar-ready) .thm-fallback{display:block;position:relative;text-align:center;margin:0}
html:not(.sidebar-ready) .sw-fallback{display:block;position:relative}
.thm-fallback input,.sw-fallback input{position:absolute;width:1px;height:1px;opacity:0}
.thm-fallback:focus-within,.sw-fallback:focus-within{outline:2px solid var(--accent-text);outline-offset:2px}
.thm-fallback:has(input:checked){background:var(--surface);color:var(--fg);box-shadow:var(--shadow-1)}
.sw-fallback:has(input:checked){box-shadow:0 0 0 2px var(--rail),0 0 0 4px var(--accent-text)}
html:not(.sidebar-ready) .navgroup[open]>.navhead{
  background:var(--accent-soft);color:var(--accent-text);box-shadow:inset 3px 0 0 var(--accent)}
#sidebar-native-toggle,#sidebar-menu-native,#sidebar-native-scrim{display:none}
@media(max-width:700px){
  html:not(.sidebar-ready) #sidebar-menu{display:none}
  html:not(.sidebar-ready) #sidebar-native-toggle{display:block;position:fixed;
    width:1px;height:1px;opacity:0}
  html:not(.sidebar-ready) #sidebar-menu-native{display:block;padding:6px 10px;
    cursor:pointer;border:1px solid var(--line);border-radius:7px;
    background:var(--surface);color:var(--accent-text)}
  #sidebar-native-toggle:focus-visible ~ #main #sidebar-menu-native{
    outline:2px solid var(--accent-text);outline-offset:2px}
  html:not(.sidebar-ready) #sidebar-native-toggle:checked ~ #rail{
    visibility:visible;transform:none}
  html:not(.sidebar-ready) #sidebar-native-toggle:checked ~ #sidebar-native-scrim{
    display:block;position:fixed;inset:0;z-index:69;background:rgba(0,0,0,.6);
    touch-action:none;cursor:pointer}
}
html:not(.sidebar-ready){--accent-text:var(--fg)}
html:not(.sidebar-ready):has(#fallback-accent-0:checked){--accent:#f2a33c;}
html:not(.sidebar-ready):has(#fallback-accent-1:checked){--accent:#f2635f;}
html:not(.sidebar-ready):has(#fallback-accent-2:checked){--accent:#c084fc;}
html:not(.sidebar-ready):has(#fallback-accent-3:checked){--accent:#5aa2f0;}
html:not(.sidebar-ready):has(#fallback-accent-4:checked){--accent:#2dd4bf;}
html:not(.sidebar-ready):has(#fallback-accent-5:checked){--accent:#7bd88f;}
/* System → Update */
.update-overview{container-type:inline-size}
:is(.update-head,.status-connections-head){display:grid;grid-template-columns:minmax(0,1fr) max-content max-content;align-items:center;column-gap:8px}
:is(#up-advanced-toggle,#status-advanced-toggle){grid-area:1/3}
:is(#up-advanced-toggle,#status-advanced-toggle){inline-size:8.5rem;white-space:nowrap;padding-inline:10px}
:is(#up-advanced-toggle,#status-advanced-toggle)[aria-expanded=true]{background:var(--surface-2);border-color:var(--accent-line);color:var(--accent-text)}
#up-check-indicator{display:flex;align-items:center;justify-content:center;width:1em}
#up-check-indicator .update-check-icon[data-state="warning"]{color:var(--bad)}
#up-msg p{margin:0;overflow-wrap:anywhere}
#up-msg:has(>.update-check-status-text){position:absolute}
.update-lxc-controls{display:flex;align-items:center;flex-wrap:wrap;gap:8px}
.update-lxc-controls select{max-width:100%}
.update-channel-picker{position:relative;min-width:0;flex:1 1 14rem}
.update-channel-picker[hidden],.update-channel-picker [hidden],.update-lxc-controls select[hidden]{display:none}
.update-channel-trigger{display:flex;align-items:center;justify-content:space-between;gap:10px;width:100%;text-align:start}
.update-channel-trigger::after{content:'▾'}
.update-channel-options{position:absolute;inset:calc(100% + 4px) 0 auto;z-index:2;
  display:grid;gap:2px;padding:4px;max-height:min(18rem,50vh);overflow:auto;border:1px solid var(--line);
  border-radius:var(--r-sm);background:var(--surface-2)}
.update-channel-option{display:block;width:100%;padding:8px 12px;text-align:start;color:var(--fg);
  background:transparent;border:0;border-radius:var(--r-sm);font:inherit;cursor:pointer}
.update-channel-option:hover:not(:disabled){background:var(--surface)}
.update-channel-option[aria-pressed=true]{font-weight:700}
.update-channel-option:disabled{color:var(--dim);cursor:default}
.update-channel-option:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}
.update-lxc-action{display:flex;align-items:center;flex-wrap:wrap;gap:16px;min-width:0;margin-inline-start:auto}
.update-lxc-action .btn{white-space:nowrap}
.update-lxc-action :is(.btn,#up-lxc-installing)[hidden]{display:none}
#up-lxc-installing{display:inline-flex;align-items:center;gap:6px}
.update-install-dialog{color:var(--fg);background:var(--surface);border:1px solid var(--line);
  border-radius:var(--r-md);padding:20px;max-width:min(360px,calc(100% - 32px));width:100%;margin:auto}
.update-install-dialog::backdrop{background:rgba(0,0,0,.6)}
.update-install-dialog h2{display:flex;align-items:center;gap:12px;margin:0;font-size:20px}
.update-progress-dots{display:inline-block;inline-size:1.3em;text-align:start}
.update-progress-dots::after{content:'...'}
@media(prefers-reduced-motion:no-preference){
  .update-progress-dots::after{animation:update-progress-dots 1.5s step-end infinite}
}
@keyframes update-progress-dots{0%{content:'.'}33.333%{content:'..'}66.667%{content:'...'}}
.update-install-dialog .btn{margin-top:16px}
.update-install-dialog [hidden]{display:none}
.update-install-dialog [data-switch-note]{margin:8px 0 0;overflow-wrap:anywhere}
.update-install-actions{display:flex;justify-content:flex-end;gap:8px}
.update-install-actions .btn{margin-top:12px}
:is(.update-head,.status-connections-head) h2{margin:0;font-size:24px;line-height:1.2;overflow-wrap:anywhere}
.card .update-head p.help{margin:6px 0 0;line-height:1.45}
#up-update-actions{grid-column:1/-1}
#up-update-heading{display:flex;align-items:baseline;flex-wrap:wrap;gap:4px 12px}
.update-restart-note{color:var(--fg-2);font-size:.8125rem}
.update-install-spinner{align-self:center}
#up-update-actions:has(#up-apply:not(:disabled)),
.update-head:has(#update-heading[data-installing]) #up-update-actions{grid-area:1/2;align-self:center;justify-content:flex-end;margin-top:0}
#up-poll-msg:not(:empty){grid-column:1/-1}
.update-heading-group{display:grid;gap:6px;min-width:0}
#up-msg:empty,#up-lxc-status:empty,#up-lxc-result:empty,#up-channel-saved:empty{display:none}
#up-channel-saved{color:var(--ok);white-space:nowrap}
.update-heading-group:has([data-primary-error]:not(:empty))>div:is(#up-msg,#up-poll-msg,#up-lxc-status):not([data-primary-error]){display:none}
.update-heading-group:has(:is(#up-msg,#up-poll-msg,#up-lxc-status,#up-lxc-result)>h2) #up-update-heading{display:none}
#up-lxc-status p{margin:0;overflow-wrap:anywhere}
.update-heading-group #up-poll-msg:not(:empty){margin:0}
.update-heading-group #up-poll-msg:empty{display:none}
#up-poll-msg p{margin:0;overflow-wrap:anywhere}
#up-update-actions{justify-self:end;margin-top:4px}
#up-poll-msg:not(:empty){margin-top:4px}
.update-check-row{display:flex;align-items:center;align-self:center;justify-content:flex-end;gap:10px;min-width:0;max-width:100%}
.update-head>.update-check-row{grid-area:1/2}
.update-head:has(#up-apply:not(:disabled),#update-heading[data-installing]) .update-check-row,
.update-check-row:has(#up-lxc-update:not([hidden])) :is(#up-check-indicator,#up-check-button),
#up-lxc-update[hidden]{display:none}
.update-check-row .btn{white-space:nowrap}
#up-lxc-section h4{margin-bottom:10px}
.update-check-label{color:var(--fg-2);font:inherit;font-size:12px;font-weight:400;white-space:nowrap}
.update-check-label.detail{white-space:normal;overflow-wrap:anywhere}
@media(max-width:380px){
  .update-check-row{gap:6px}
  .update-check-row .btn{padding-inline:12px}
}
@container (max-width:30rem){
  :is(.update-head,.status-connections-head){row-gap:8px}
  .update-head>.update-heading-group,.status-connections-head>h2{grid-column:1/-1}
  .update-head>.update-check-row,
  .update-head:has(#up-apply:not(:disabled),#update-heading[data-installing]) #up-update-actions{grid-area:2/2}
  :is(#up-advanced-toggle,#status-advanced-toggle){grid-area:2/3}
}
@container (max-width:18rem){
  .update-head{grid-template-columns:minmax(0,1fr)}
  .update-head>.update-check-row,
  .update-head:has(#up-apply:not(:disabled),#update-heading[data-installing]) #up-update-actions{grid-area:2/1;justify-content:flex-end}
  #up-advanced-toggle{grid-area:3/1;justify-self:end}
}
#up-update-actions:empty{display:none}
#up-plugin-msg{position:relative}
.update-check-row .btn,.update-advanced-controls .btn,#up-lxc-check{flex-shrink:0}
#up-plugin-status-slot:empty,#up-plugin-status-slot:has(#up-plugin-msg:empty),#up-release-message:empty,#up-pr-catalogue-message:empty,#up-pr-inspection-message:empty{display:none}
.update-advanced-controls [role=status]{min-width:0;overflow-wrap:anywhere}
.update-advanced-controls [role=status] p,#up-plugin-msg p p{margin:0}
.update-check-status-text{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
#up-lxc-check-status .update-check-status,#up-plugin-msg .update-check-status{display:flex;align-items:center;gap:6px;margin:0;line-height:1.25;overflow-wrap:anywhere}
.update-check-icon{flex:none;width:1em;height:1em;text-align:center;font-size:14px;font-weight:700;line-height:1}
.update-check-icon[data-state="current"]{color:var(--ok)}
.update-check-icon[data-state="available"]{color:var(--info)}
.update-check-icon[data-state="warning"]{color:var(--warn)}
#up-plugin-msg .update-check-icon[data-state="info"]{color:var(--warn)}
.update-check-icon[data-state="checking"]{
  box-sizing:border-box;border:2px solid var(--warn);border-right-color:transparent;border-radius:50%;
  animation:update-check-spin .8s linear infinite
}
@keyframes update-check-spin{to{transform:rotate(360deg)}}
@media(prefers-reduced-motion:reduce){.update-check-icon[data-state="checking"]{animation:none}}
#up-msg:empty:empty,#up-plugin-msg:empty,#up-advanced-message:empty{display:none}
.update-action-error{color:var(--warn)}
:is(.update-comparison,.status-metrics,.status-playback-metrics){display:grid;grid-template-columns:repeat(4,minmax(0,1fr));margin-top:12px;border:1px solid var(--line);border-radius:var(--r-sm);background:var(--surface-2)}
:is(.update-comparison,.status-metrics,.status-playback-metrics)>div{display:grid;align-content:start;gap:3px;padding:8px 12px;overflow-wrap:anywhere}
:is(.update-comparison,.status-metrics,.status-playback-metrics)>div+div{border-left:1px solid var(--line)}
:is(.update-comparison,.status-metrics,.status-playback-metrics)>div>span{font-size:11px;line-height:1.25;color:var(--fg-2)}
:is(.update-comparison,.status-metrics,.status-playback-metrics) :is(strong,b){min-width:0;font-size:14px;line-height:1.25}

/* System → Status */
.status-overview h3,.status-connections h3{margin-bottom:8px}
.status-overview .status-metrics{margin:8px 0}
@media(min-width:621px){
  .status-overview .status-metrics{grid-template-columns:repeat(3,minmax(0,1fr))}
  .status-metrics>div:nth-child(3n+1){border-left:0}
  .status-metrics>div:nth-child(n+4){border-top:1px solid var(--line)}
}
.status-overview p.help{margin:0 0 8px}
.status-overview p.help:last-child{margin-bottom:0}
.status-connections{container-type:inline-size}
.status-connections table{display:table;width:100%;table-layout:fixed}
.status-connections td{padding:7px 8px;vertical-align:top;overflow-wrap:anywhere}
.status-connections td:nth-child(1){width:32%}
.status-connections td:nth-child(2){width:21%;white-space:nowrap;overflow-wrap:normal}
@container(max-width:36rem){
  .status-connections table,.status-connections tbody{display:block;width:100%}
  .status-connections tr{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:3px 8px;padding:6px 0}
  .status-connections tr+tr{border-top:1px solid var(--line)}
  .status-connections td:nth-child(n){width:auto;min-width:0;padding:0;border:0}
  .status-connections td:nth-child(2){text-align:end}
  .status-connections td:nth-child(3){grid-column:1/-1}
}
.status-connections-head{margin-bottom:8px}
.status-advanced>.status-section{margin:0;border:0;
  border-radius:0;background:transparent;box-shadow:none;overflow-wrap:anywhere}
.status-section h4{margin:12px 0 6px}
.status-platform-list{display:grid;gap:4px;margin:0;padding:0;list-style:none}
.status-platform-list li{overflow-wrap:anywhere}
.status-platform-list li span{color:var(--fg-2)}
.status-section .status-pairing-heading{margin-top:12px;padding-top:12px;border-top:1px solid var(--line)}
@media(max-width:480px) and (orientation:portrait){
  .status-section .status-pairing-heading{margin-top:8px;padding-top:8px}
}

.status-section .status-playback-metrics{margin:0 0 8px}
.status-section label+input{margin-bottom:8px}
.status-section .testline:not(:empty){margin-top:8px}
.status-section .row{flex-wrap:wrap;gap:8px}
.status-section .testline:empty{display:none}
.status-section .row :is(button,select,input){min-width:0;max-width:100%}
.status-section .row button{white-space:normal}
.status-action-group{display:grid}
.status-action-group+.status-action-group{margin-top:12px}
.status-action-group h4{margin:0 0 4px}
.status-action-group>.row select{width:auto}
.status-export-select:focus{border-color:var(--line);box-shadow:var(--edge)}
.status-export-select:focus-visible{outline:1px solid var(--accent-line);outline-offset:2px}
.btn.ghost.status-export-select[data-selection-complete]{background:var(--surface);border-color:var(--line);box-shadow:var(--edge);outline-color:var(--line)}
.status-webhook-form{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:end;margin:0 0 10px}
.status-webhook-form>div:first-child{flex:0 1 27rem;min-width:0;width:100%}
.status-webhook-form label{display:block;margin:0 0 4px}
.status-webhook-form #ggr-base{margin:0}


@media(max-width:480px) and (orientation:portrait){
  #page .status-connections,#page .status-overview{padding-block:10px;margin-bottom:8px}
  .status-connections-head{margin-bottom:4px}
  .status-connections p.help{margin-bottom:6px}
  .status-connections td{padding-block:5px}
  .status-overview .status-metrics{margin-block:6px}
  .status-metrics>div{padding-block:5px}
  .status-section h4{margin-block:8px 4px}
  .status-section .row{row-gap:5px}
  .status-section #ggr-base{margin:0 0 5px}
  .status-section .row:has(#ggr-build){margin-bottom:6px}

}
.update-comparison.has-build-dates{grid-template-columns:repeat(4,minmax(0,1fr))}
.update-comparison .update-build-revision{white-space:nowrap;font-size:.85em}
.update-comparison .update-build-clock{white-space:nowrap}
@media(max-width:420px){.update-comparison .update-build-separator{visibility:hidden}}
.update-comparison .update-newer{color:var(--warn)}
.update-install time{display:inline-block}
.card p.update-install{margin:8px 0 0;padding-inline-start:13px;line-height:1.4;overflow-wrap:anywhere}
#page p.help.update-install{font-size:12px}
@media(max-width:370px){#page p.help.update-install{font-size:11px}}
#page:has(>:is(.update-overview,.status-connections)){max-width:1200px}
.update-installation-card{container-type:inline-size}
@media(min-width:821px){.update-installation-card{padding-bottom:10px}}
.update-settings{display:table;width:100%;table-layout:fixed}
.update-settings th,.update-settings td{padding:.55rem .75rem;line-height:1.4;vertical-align:middle;overflow-wrap:anywhere}
.update-settings thead th:first-child{width:31%}
.update-settings thead th:nth-child(2){width:14%}
.update-settings tr>:nth-child(2){text-align:center}
.update-settings tbody th{font-size:.8125rem;font-weight:550;color:var(--fg);text-transform:none;letter-spacing:normal;background:transparent}
.update-settings tbody td:last-child{color:var(--fg-2)}
.update-settings tbody tr:hover td{background:transparent}
.update-settings tbody tr:last-child>*{border-bottom:0}
.update-package-mobile,.update-pause-mobile{display:none}
@container (max-width:34rem){
  .update-settings tr>:nth-child(3){display:none}
  .update-package-mobile,.update-pause-mobile{display:block;margin-top:4px;font-weight:400}
  .update-settings thead th:first-child{width:auto}
  .update-settings thead th:nth-child(2){width:28%}
  .update-settings th,.update-settings td{padding-inline:.5rem}
  .update-settings tbody td:nth-child(2){color:var(--fg)}
}
#page :is(.update-advanced,.status-advanced){margin:0 0 16px;padding:0;background:var(--surface);border-color:var(--line)}
#page :is(.update-advanced,.status-advanced)[hidden]{display:none}
#page :is(.update-advanced,.status-advanced)>h3{margin:0;padding:13px 20px}
:is(.update-advanced-section,.status-advanced>.status-section){border-top:1px solid var(--line);padding:14px 20px}
:is(.update-advanced-section,.status-section) h3{margin-bottom:6px}
.card :is(.update-advanced-section,.status-section) p.help,.update-plugins>p.help{margin:0 0 10px}
.card .status-section p.help{max-width:none;text-wrap:pretty}
#up-advanced-message:not(:empty){margin:0 0 8px}
#up-advanced-message p{margin:0}
.update-release-pages{display:flex;align-items:center;justify-content:flex-start;flex-wrap:wrap;gap:8px;margin-top:8px}
:is(#up-releases-range,#up-pr-range){color:var(--fg-2);font-variant-numeric:tabular-nums;white-space:nowrap}
.update-advanced [hidden]{display:none}
.update-advanced-controls{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:8px}
.update-advanced-feedback{min-width:0;overflow-wrap:anywhere}
.update-advanced-feedback [role=status]:not(:empty){margin:0 0 8px}
.update-advanced-feedback p{margin:0}
.update-advanced select,.update-advanced code{max-width:100%;overflow-wrap:anywhere}
.update-advanced-controls select{min-width:0;max-width:100%}
.update-advanced-controls input{width:8rem;max-width:100%}
.update-pr-lookup{display:grid;gap:6px;margin-block:12px 8px}
.update-pr-lookup .update-advanced-controls{margin:0}
#up-pr-inspection-message{min-width:0;padding-block:6px;overflow-wrap:anywhere}
#up-pr-inspection-message p{margin:0}
.update-advanced-result{overflow-wrap:anywhere}
.update-advanced-result:not(:empty){margin-top:10px}
.update-result-box{background:var(--surface-2);border:1px solid var(--line);border-radius:var(--r-sm);padding:8px 12px;margin:8px 0;min-width:0}
.update-result-box:empty{display:none}
#up-release-box{margin:8px 0}
#up-pr-catalogue-message .update-check-icon:not([data-state]){color:var(--warn)}
.update-pr-table tbody{cursor:default}
.update-pr-table th:last-child{width:42%}
:is(#up-release-list,#up-pr-choices) .update-expanded-row td{padding:0 0 8px}
:is(#up-release-list,#up-pr-choices) .update-expanded-row .update-plugin-details-box{max-width:none;margin:0;text-align:start}
.update-pr-table .update-pr-card{margin:0;background:transparent;border:0;padding:0}
.update-pr-card{display:grid;grid-template-columns:minmax(0,1fr);gap:6px;padding:12px}
.update-pr-card h4{margin:0 0 4px}
.update-pr-card ul{padding-inline-start:1.4em}
.update-pr-install{padding-block-start:8px}
.update-pr-install summary.btn{display:inline-flex;align-items:center;gap:6px;max-width:100%}
.update-pr-confirmation{display:grid;justify-items:start;gap:8px;margin-block-start:10px}
.update-pr-confirmation .update-advanced-controls{margin:0}
.update-action-status{min-width:0;flex:1 1 10rem;overflow-wrap:anywhere}
.update-action-status:empty{display:none}
.update-status-inline{display:flex;align-items:center;gap:6px}
.update-status-inline p{margin:0}
#up-lxc-retry-message{margin:8px 0 0;align-items:baseline;color:var(--warn)}
.update-plugin-header #up-plugin-msg .update-check-status{justify-content:flex-end}
.update-release-items,.update-pr-checks{padding-inline-start:20px;margin:8px 0}
.update-release-items li,.update-pr-checks li{margin:4px 0}
.update-pr-details{margin:8px 0}
.update-pr-details summary{cursor:pointer}
.update-plugin-header{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:8px}
.update-plugin-header .update-check-row{margin-inline-start:auto}
.update-plugin-header #up-plugin-status-slot{text-align:end}
#up-plugin-progress:empty{display:none}
.update-plugin-header h3{margin:0;min-width:0}
.update-plugin-header .btn{flex:none;white-space:nowrap}
.update-plugin-header #up-plugin-status-slot{min-width:0;overflow-wrap:anywhere}
.update-plugin-header #up-plugin-msg p{margin:0}
.update-plugins{container-type:inline-size}
#up-plugin-progress .update-check-icon{display:inline-block;vertical-align:middle}
:is(#up-check-indicator,#up-plugin-progress) .update-check-icon[data-state="checking"]{border-color:currentColor;border-right-color:transparent}
.update-plugin-table th:last-child{width:42%}
.update-plugin-table tbody tr:hover td{background:transparent}
.update-plugin-table :is(th,td):not(:first-child){text-align:center}
.update-plugin-table td{vertical-align:middle;overflow-wrap:anywhere}
.update-plugin-details-box{max-width:26rem;margin:8px auto 0;padding:10px 12px;background:var(--surface-2);border:1px solid var(--line);border-radius:var(--r-sm);text-align:start}
.update-heading-group:has(#up-msg>:not(.update-check-status-text),#up-poll-msg:not(:empty),#up-lxc-status:not(:empty)) #up-lxc-result{display:none}
.update-plugin-details-list{display:grid;gap:8px;margin:0}
.update-plugin-details-list dt{color:var(--fg-2);font-size:.8rem}
.update-plugin-details-list dd{margin:2px 0 0;overflow-wrap:anywhere}
@media(max-width:620px){
  .update-plugin-table table,.update-plugin-table tbody{display:block;width:100%}
}
.update-plugin-table{min-width:0}
.update-plugin-table table{table-layout:fixed;width:100%}
.update-plugin-status,.update-release-channel{font-size:.875rem}
.update-release-clock{white-space:nowrap}
#up-release-list .update-plugin-details-box :is(.update-release-items,.help){margin:0 0 8px}
.update-plugin-version-label{display:inline-block;max-width:100%}
.update-plugin-status-label{display:inline-flex;align-items:center;gap:5px}

/* The plugin card adapts to its own width, including split-screen windows. */
@container (max-width:42rem){
  .update-plugins .update-plugin-table :is(table,tbody){display:block;width:100%}
  .update-plugins .update-plugin-table thead{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
  .update-plugins .update-plugin-table tbody tr{
    display:grid;grid-template-columns:minmax(0,1fr) minmax(0,max-content) auto;gap:2px 12px;
    align-items:center;padding:8px 0
  }
  .update-plugins .update-plugin-table tbody tr:not(:last-child){border-bottom:1px solid var(--line)}
  .update-plugins .update-plugin-table tbody td{display:block;min-width:0;padding:2px 0;border:0;text-align:start}
  .update-plugins .update-plugin-table tbody td[data-label]::before{content:attr(data-label) ": ";color:var(--fg-2)}
  .update-plugins .update-plugin-table tbody td:nth-child(2){grid-column:1;grid-row:2}
  .update-plugins .update-plugin-table tbody td.update-plugin-status{grid-column:2;grid-row:1/3;text-align:end}
  .update-plugins .update-plugin-status-label{max-width:100%;transform:none}
  .update-plugins .update-plugin-table td.update-plugin-details-cell{grid-column:3;grid-row:1/3;text-align:end}
  .update-plugins .update-plugin-table td.update-plugin-details-cell:has(.update-plugin-details-box:not([hidden])){
    grid-column:1/-1;grid-row:3
  }
  .update-plugins .update-plugin-details-box{max-width:none;margin-inline:0}
}
@container (max-width:25rem){
  .update-plugins .update-plugin-table tbody tr{grid-template-columns:minmax(0,1fr) auto}
  .update-plugins .update-plugin-table tbody td:nth-child(-n+2){grid-column:1/-1}
  .update-plugins .update-plugin-table tbody td.update-plugin-status{grid-column:1;grid-row:3;text-align:start}
  .update-plugins .update-plugin-table td.update-plugin-details-cell{grid-column:2;grid-row:3}
  .update-plugins .update-plugin-table td.update-plugin-details-cell:has(.update-plugin-details-box:not([hidden])){grid-row:4}
}
body:has(#chat-dock-fab-wrap:not([hidden])) #page:has(.update-overview){
  padding-block-end:max(138px,calc(120px + env(safe-area-inset-bottom)))
}
@media(min-width:621px){
  .update-plugin-status-heading>span{display:inline-block}
  :is(.update-plugin-status-heading>span,.update-plugin-status-label){
    max-width:min(100%,var(--update-plugin-status-width,100%));
    transform:translateX(var(--update-plugin-status-offset,0px))
  }
  #up-release-list :is(thead,tbody){display:block}
  #up-release-list thead{background:var(--surface-2);border-radius:var(--r-sm) var(--r-sm) 0 0}
  #up-release-list thead th{background:transparent}
  #up-release-list :is(th,td){border-bottom:0}
  #up-release-list tbody tr:has(~ tr:not([hidden])){border-bottom:1px solid var(--line-soft)}
  #up-release-list tr:not(.update-expanded-row){
    display:grid;grid-template-columns:minmax(0,max-content) minmax(4px,1fr) minmax(0,max-content) minmax(4px,1fr) minmax(0,max-content) 42%;
    align-items:center;padding-inline:12px 0
  }
  #up-release-list tr:not(.update-expanded-row)>:nth-child(1){grid-column:1}
  #up-release-list tr:not(.update-expanded-row)>:nth-child(2){grid-column:3}
  #up-release-list tr:not(.update-expanded-row)>:nth-child(3){grid-column:5}
  #up-release-list tr:not(.update-expanded-row)>:nth-child(4){grid-column:6;width:auto}
  #up-release-list tr:not(.update-expanded-row)>:nth-child(-n+3){padding-inline:0;text-align:start}
  #up-release-list .update-expanded-row:not([hidden]),#up-release-list .update-expanded-row td{display:block}
}
@media(max-width:620px){
  .update-plugin-table thead{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
  .update-plugin-table tbody tr{display:grid;grid-template-columns:minmax(0,1fr);padding:8px 0}
  .update-plugin-table tbody tr:not(:last-child){border-bottom:1px solid var(--line)}
  .update-plugin-table .update-expanded-row[hidden]{display:none}
  .update-plugin-table tbody td{display:block;padding:2px 0;border:0}
  .update-plugin-table tbody td:not(.update-plugin-details-cell){text-align:start}
  .update-plugin-table tr:not(:has(.update-plugin-details-box:not([hidden]))) :is(.update-plugin-status,.update-release-channel){text-align:center}
  .update-plugin-table td[data-label]::before{content:attr(data-label) ": ";color:var(--fg-2)}
}
@media(max-width:620px){
  .update-comparison,.update-comparison.has-build-dates,.status-metrics,.status-playback-metrics{grid-template-columns:repeat(2,minmax(0,1fr))}
  :is(.update-comparison,.status-metrics,.status-playback-metrics)>div:nth-child(odd){border-left:0}
  :is(.update-comparison,.status-metrics,.status-playback-metrics)>div:nth-child(n+3){border-top:1px solid var(--line)}
  #page :is(.update-advanced,.status-advanced)>h3,.update-advanced-section{padding:12px 14px}
  .update-pr-table .update-plugin-details-cell{text-align:center}
}
"""


# Narrow screens keep the full navigation drawer and independently scroll tables.
CSS += """
#main,.page,.card,.panels>*{min-width:0}
.library-platform-choice select{min-height:40px;max-width:100%;margin-bottom:8px}
.library-platforms{max-width:100%}
.library-filters{margin-bottom:10px}
.library-filters>summary,.library-count-explainer>summary{cursor:pointer;min-height:36px;display:flex;align-items:center;gap:8px;color:var(--dim)}
.library-filters>summary::before,.library-count-explainer>summary::before{content:'▸'}
.library-filters[open]>summary::before,.library-count-explainer[open]>summary::before{content:'▾'}
@media(max-width:700px){
 .library-platform-choice select{width:100%;font-size:16px}
 .library-platforms{flex-wrap:nowrap!important;overflow-x:auto;padding-bottom:8px;scrollbar-width:thin;overscroll-behavior-x:contain}
 .library-platforms>button{flex:0 0 auto;white-space:nowrap}
 .library-filters>summary{min-height:44px}
 .library-filter-fields{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}
 .library-filter-fields select{width:100%;min-width:0}
 .library-filter-fields>.help{grid-column:1/-1}
 #lib-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
 #lib-grid .nm{white-space:normal;overflow-wrap:anywhere;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
}

@media(max-width:820px){
  table,#page>table{display:block;max-width:100%;overflow-x:auto;overscroll-behavior-x:contain}
  th,td{min-width:90px;overflow-wrap:anywhere}
  .rowact{flex-wrap:wrap}
  .card h3{flex-wrap:wrap}
  .row>*{max-width:100%;min-width:0}
  input,select,textarea{max-width:100%}
}
@media(max-width:700px){
  #top{flex-wrap:wrap}
  #top h1{min-width:0;overflow-wrap:anywhere;flex:1}
  #top #search{flex:1 1 100%;width:100%;margin-left:0}
  button,.btn,.mini,.tab,.navlinks .nav,.navhead{min-height:44px}
  input:not([type=checkbox]):not([type=radio]),select{min-height:44px;font-size:16px}
  #sidebar-close{width:44px;height:44px;top:8px;right:8px}
  .modal{padding:16px 10px;padding-bottom:max(16px,env(safe-area-inset-bottom))}
  .modal .box{padding:18px 14px;max-height:calc(100dvh - 32px);overflow:auto}
  .page{padding-bottom:max(36px,env(safe-area-inset-bottom))}
  .grid{grid-template-columns:repeat(auto-fill,minmax(130px,1fr))}
}

/* The version comparison reads as one card per version on a phone. A
   horizontally scrolling eight-column table hid the actions off-screen. */
.vtable td.vact{min-width:14rem}
.vtable td.vact .mini{white-space:nowrap}
.vtable tr[aria-current=true]{background:var(--accent-soft,rgba(142,174,210,.10))}
ul.vcand{list-style:none;margin:0 0 10px;padding:0}
ul.vcand li{padding:8px 0;border-bottom:1px solid var(--line-soft)}
@media(max-width:700px){
  table.vtable,table.vtable tbody,table.vtable tr,table.vtable td{display:block;max-width:100%;overflow:visible}
  table.vtable thead{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
  table.vtable tr{border:1px solid var(--line);border-radius:var(--r-sm);margin:0 0 12px;padding:4px 0}
  table.vtable tr[aria-current=true]{border-color:var(--accent-line);box-shadow:inset 3px 0 0 var(--accent)}
  table.vtable td{border:0;padding:6px 12px;min-width:0;display:grid;grid-template-columns:7rem minmax(0,1fr);gap:8px;white-space:normal}
  table.vtable td::before{content:attr(data-label);color:var(--dim);font-size:11px;text-transform:uppercase;letter-spacing:.04em;padding-top:2px}
  table.vtable td.vfile{display:block}
  table.vtable td.vfile::before,table.vtable td.vact::before{content:none}
  table.vtable td.vact{display:flex;flex-wrap:wrap;gap:8px;padding-top:10px;white-space:normal}
  table.vtable td.vact .mini{white-space:normal;flex:1 1 9rem;display:inline-flex;align-items:center;justify-content:center;text-align:center}
  #game-recovery .row>*{flex:1 1 9rem;text-align:center}
  table.vtable .mini,#game-recovery .btn,#game-recovery .mini{min-height:44px}
}
"""


# The accents offered as one click. Stated once, in Python, so the swatch row
# and the boot script's fallback cannot disagree about what "Amber" is.
ACCENTS = [
    ("#f2a33c", "Amber"),
    ("#f2635f", "Coral"),
    ("#c084fc", "Violet"),
    ("#5aa2f0", "Azure"),
    ("#2dd4bf", "Teal"),
    ("#7bd88f", "Fern"),
]

# Runs in <head>, before anything paints. Reading the stored choice from the
# body script instead would repaint the whole shell in front of the operator on
# every single load -- the white flash every themed app gets wrong once.
#
# The luminance maths is here rather than in CSS because CSS cannot do it. An
# accent the user picked has no guaranteed contrast against anything: navy on
# the dark mode is unreadable as link text, and white-on-yellow is unreadable
# as button text. So two colours are derived from the one that was picked --
# --accent-text, walked along its own lightness until it clears 4.5:1 against
# whatever the mode's background turned out to be, and --accent-ink, whichever
# of near-black or white sits better on the accent itself. The mode background
# is read back out of the cascade rather than restated here, because a copy of
# it in this file is a copy that drifts the first time a mode is retuned.
THEME_BOOT = r"""
(function(){
  var MODES=['dark','light','sepia'], KEY='romarr.theme', AKEY='romarr.accent',
      FALLBACK='ACCENT_FALLBACK', root=document.documentElement,
      PKEY='romarr.themePack', TOKENS=THEME_TOKENS, RADII=THEME_RADII,
      CHOICES=THEME_CHOICES;

  function store(k,v){ try{ localStorage.setItem(k,v); }catch(e){} }
  function recall(k){ try{ return localStorage.getItem(k); }catch(e){ return null; } }
  function forget(k){ try{ localStorage.removeItem(k); }catch(e){} }

  /* A theme pack is data from a stranger even after the server checked it:
     localStorage is writable by anything on this origin, so every value is
     checked again here, before it reaches a style property. Only #rrggbb
     colours for known tokens and a radius name from the fixed list survive;
     anything else and the whole pack is refused, never half applied. */
  function cleanPack(p){
    if(!p||typeof p!=='object'||MODES.indexOf(p.base)<0) return null;
    var id=String(p.id||'');
    if(!/^[a-z0-9][a-z0-9-]{1,39}$/.test(id)) return null;
    var given=p.colors||{}, colours={};
    for(var i=0;i<TOKENS.length;i++){
      var v=String(given[TOKENS[i]]||'');
      if(!/^#[0-9a-fA-F]{6}$/.test(v)) return null;
      colours[TOKENS[i]]=v.toLowerCase();
    }
    var radius=Object.prototype.hasOwnProperty.call(RADII,p.radius)?p.radius:'default';
    var out={id:id,name:String(p.name||id).slice(0,40),base:p.base,
             radius:radius,colors:colours};
    // Font, look and texture are words from fixed lists: left out means the
    // first word, anything not on the list refuses the pack like a bad colour.
    for(var f in CHOICES){
      if(!Object.prototype.hasOwnProperty.call(CHOICES,f)) continue;
      var v=p[f]===undefined?CHOICES[f][0]:p[f];
      if(CHOICES[f].indexOf(v)<0) return null;
      out[f]=v;
    }
    return out;
  }
  function paintPack(p){
    for(var i=0;i<TOKENS.length;i++)
      if(TOKENS[i]!=='accent') root.style.removeProperty('--'+TOKENS[i]);
    ['--r-sm','--r-md','--r-lg'].forEach(function(k){ root.style.removeProperty(k); });
    for(var f in CHOICES)
      if(Object.prototype.hasOwnProperty.call(CHOICES,f))
        root.setAttribute('data-theme-'+f,p?p[f]:CHOICES[f][0]);
    if(!p){ root.removeAttribute('data-theme-pack'); return; }
    for(var j=0;j<TOKENS.length;j++)
      if(TOKENS[j]!=='accent') root.style.setProperty('--'+TOKENS[j],p.colors[TOKENS[j]]);
    if(p.radius!=='default'){
      var r=RADII[p.radius];
      root.style.setProperty('--r-sm',r[0]);
      root.style.setProperty('--r-md',r[1]);
      root.style.setProperty('--r-lg',r[2]);
    }
    root.setAttribute('data-theme-pack',p.id);
  }
  function readPack(){
    try{ return cleanPack(JSON.parse(recall(PKEY)||'null')); }catch(e){ return null; }
  }

  function rgb(h){
    h=String(h||'').trim().replace('#','');
    if(h.length===3) h=h[0]+h[0]+h[1]+h[1]+h[2]+h[2];
    if(!/^[0-9a-fA-F]{6}$/.test(h)) return null;
    var n=parseInt(h,16); return [n>>16&255,n>>8&255,n&255];
  }
  function hex(c){ return '#'+c.map(function(v){
    return ('0'+Math.round(Math.max(0,Math.min(255,v))).toString(16)).slice(-2);
  }).join(''); }
  function lum(c){
    var a=c.map(function(v){ v/=255;
      return v<=.03928 ? v/12.92 : Math.pow((v+.055)/1.055,2.4); });
    return .2126*a[0]+.7152*a[1]+.0722*a[2];
  }
  function ratio(a,b){
    var x=lum(a), y=lum(b);
    return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);
  }
  function toHsl(c){
    var r=c[0]/255,g=c[1]/255,b=c[2]/255,
        mx=Math.max(r,g,b),mn=Math.min(r,g,b),d=mx-mn,h=0,s=0,l=(mx+mn)/2;
    if(d){
      s=d/(1-Math.abs(2*l-1));
      h = mx===r ? ((g-b)/d)%6 : mx===g ? (b-r)/d+2 : (r-g)/d+4;
      h*=60; if(h<0) h+=360;
    }
    return [h,s,l];
  }
  function toRgb(h,s,l){
    var c=(1-Math.abs(2*l-1))*s, x=c*(1-Math.abs((h/60)%2-1)), m=l-c/2,
        t = h<60?[c,x,0]:h<120?[x,c,0]:h<180?[0,c,x]
           :h<240?[0,x,c]:h<300?[x,0,c]:[c,0,x];
    return [(t[0]+m)*255,(t[1]+m)*255,(t[2]+m)*255];
  }
  /* The accent as *text*: same hue, walked toward whichever end of the
     lightness scale is away from the background until it is legible. */
  function legible(accent,bg){
    var c=rgb(accent), b=rgb(bg);
    if(!c||!b) return accent;
    if(ratio(c,b)>=4.5) return accent;
    var hsl=toHsl(c), up=lum(b)<.5, best=accent, score=ratio(c,b);
    for(var i=1;i<=100;i++){
      var l=up?Math.min(1,hsl[2]+i/100):Math.max(0,hsl[2]-i/100),
          t=toRgb(hsl[0],hsl[1],l), r=ratio(t,b);
      if(r>score){ score=r; best=hex(t); }
      if(r>=4.5) return hex(t);
    }
    return best;
  }
  /* And the text drawn *on* the accent: no walking, just whichever of the two
     extremes wins, because a button label has to stay a flat legible block. */
  function ink(accent){
    var c=rgb(accent); if(!c) return '#141414';
    return ratio(c,[20,20,20])>=ratio(c,[255,255,255]) ? '#141414' : '#ffffff';
  }

  function apply(mode,accent){
    root.setAttribute('data-theme',mode);
    root.style.setProperty('--accent',accent);
    // Read back rather than remember: whatever the mode block just set is the
    // background this accent actually has to survive.
    var bg=getComputedStyle(root).getPropertyValue('--bg').trim()||'#12141a';
    root.style.setProperty('--accent-text',legible(accent,bg));
    root.style.setProperty('--accent-ink',ink(accent));
    // Announced rather than pushed: this runs in <head>, so the rail's
    // controls do not exist yet and cannot be told directly. Whoever ends up
    // owning them subscribes, and then no caller of set() can leave the
    // buttons showing a mode the page is not in.
    try{ root.dispatchEvent(new CustomEvent('themechange')); }catch(e){}
  }

  var mode=recall(KEY);
  if(MODES.indexOf(mode)<0){
    // Nothing stored, so the operating system's answer is the best guess
    // available. It is a guess, not a subscription -- once a choice is stored
    // it wins, because somebody who picked light meant light.
    mode = (window.matchMedia
      && matchMedia('(prefers-color-scheme: light)').matches) ? 'light' : 'dark';
  }
  var accent=recall(AKEY);
  if(!rgb(accent)) accent=FALLBACK;
  // A chosen theme supplies the mode its colours were made for; the accent
  // stays whatever was stored, so a swatch picked on top of a theme sticks.
  var pack=readPack();
  if(pack) mode=pack.base;
  paintPack(pack);
  apply(mode,accent);

  var UKEY='romarr.uiMode';
  var uiMode=recall(UKEY)==='advanced'?'advanced':'simple';
  root.setAttribute('data-ui-mode',uiMode);

  var BKEY='romarr.bg';
  function readBg(){
    try{
      var raw=recall(BKEY);
      if(raw) return Object.assign({preset:'none',url:'',fit:'cover',opacity:22,blur:0},JSON.parse(raw));
    }catch(e){}
    return {preset:'none',url:'',fit:'cover',opacity:22,blur:0};
  }
  function applyBg(cfg){
    cfg=Object.assign({preset:'none',url:'',fit:'cover',opacity:22,blur:0},cfg||{});
    root.setAttribute('data-bg-preset',cfg.preset||'none');
    var safeUrl='';
    if(cfg.url && (/^https?:\/\//i.test(cfg.url) || /^data:image\/(png|jpeg|jpg|webp|gif);base64,/i.test(cfg.url))){
      safeUrl=cfg.url.replace(/["'()\\\r\n]/g,'');
    }
    root.style.setProperty('--bg-img',safeUrl?('url("'+safeUrl+'")'):'none');
    var fit=cfg.fit||'cover';
    root.style.setProperty('--bg-size',fit==='repeat'?'auto':(fit==='center'?'auto':fit));
    root.style.setProperty('--bg-repeat',fit==='repeat'?'repeat':'no-repeat');
    root.style.setProperty('--bg-pos','center');
    var op=Math.max(0,Math.min(85,Number(cfg.opacity)));
    if(isNaN(op)) op=22;
    root.style.setProperty('--bg-opacity',String(op/100));
    var bl=Math.max(0,Math.min(24,Number(cfg.blur)||0));
    root.style.setProperty('--bg-blur',bl+'px');
    root.setAttribute('data-bg-active',(safeUrl||(cfg.preset&&cfg.preset!=='none'))?'1':'0');
    try{ root.dispatchEvent(new CustomEvent('bgchange')); }catch(e){}
  }
  applyBg(readBg());

  window.ROMTHEME={
    modes:MODES,
    mode:function(){ return root.getAttribute('data-theme'); },
    accent:function(){ return root.style.getPropertyValue('--accent').trim()
                              || FALLBACK; },
    uiMode:function(){ return root.getAttribute('data-ui-mode')||'simple'; },
    setUiMode:function(next){
      var m=next==='advanced'?'advanced':'simple';
      root.setAttribute('data-ui-mode',m);
      store(UKEY,m);
      try{ root.dispatchEvent(new CustomEvent('uimodechange')); }catch(e){}
    },
    bg:function(){ return readBg(); },
    setBg:function(patch){
      var next=Object.assign(readBg(),patch||{});
      applyBg(next);
      try{ store(BKEY,JSON.stringify(next)); }catch(e){}
    },
    set:function(mode,accent){
      // Picking a plain mode is leaving any theme: its colours would
      // otherwise sit inline on top of the mode that was asked for.
      if(MODES.indexOf(mode)>=0){ forget(PKEY); paintPack(null); }
      var m=MODES.indexOf(mode)>=0?mode:this.mode(),
          a=rgb(accent)?accent:this.accent();
      apply(m,a); store(KEY,m); store(AKEY,a);
    },
    pack:function(){ return readPack(); },
    // Applies a theme and remembers it in this browser; null goes back to
    // the plain mode underneath. False when the pack does not validate.
    setPack:function(p){
      if(p===null){
        forget(PKEY); paintPack(null); apply(this.mode(),this.accent());
        return true;
      }
      var c=cleanPack(p);
      if(!c) return false;
      store(PKEY,JSON.stringify(c)); store(KEY,c.base); store(AKEY,c.colors.accent);
      paintPack(c); apply(c.base,c.colors.accent);
      return true;
    },
    // The editor's live preview: painted, never stored, undone by
    // endPreview() or by leaving the page.
    preview:function(p){
      var c=cleanPack(p);
      if(!c) return false;
      paintPack(c); apply(c.base,c.colors.accent);
      return true;
    },
    endPreview:function(){
      var c=readPack(), a=recall(AKEY);
      paintPack(c);
      apply(c?c.base:(MODES.indexOf(recall(KEY))>=0?recall(KEY):this.mode()),
            rgb(a)?a:FALLBACK);
    }
  };
})();
""".replace("ACCENT_FALLBACK", ACCENTS[0][0]).replace(
    "THEME_TOKENS", json.dumps(list(ui_themes.TOKENS))).replace(
    "THEME_RADII", json.dumps(ui_themes.RADII)).replace(
    "THEME_CHOICES", json.dumps(ui_themes.CHOICES))


def _theme_control_html() -> str:
    """Appearance preferences, with native radio presets when JS is disabled."""
    swatches = ''.join(
        f'<button class="sw" type="button" data-accent="{value}" '
        f'style="--sw:{value}" title="{escape(name)}" '
        f'aria-label="{escape(name)} accent" aria-pressed="false"></button>'
        for value, name in ACCENTS
    )
    fallback_swatches = ''.join(
        f'<label class="sw sw-fallback" style="--sw:{value}" '
        f'title="{escape(name)} accent">'
        f'<input id="fallback-accent-{idx}" type="radio" '
        f'name="fallback-accent" value="{value}" '
        f'aria-label="{escape(name)} accent"'
        f'{" checked" if idx == 0 else ""}></label>'
        for idx, (value, name) in enumerate(ACCENTS)
    )
    return (
        '<div id="railfoot">'
        '<details id="appearance-details">'
        '<summary id="appearance-toggle">'
        '<span class="appearance-icon" aria-hidden="true">◐</span>'
        '<span>Appearance</span>'
        '<svg class="appearance-chevron" aria-hidden="true" viewBox="0 0 24 24">'
        '<polyline points="6 15 12 9 18 15"/></svg>'
        '</summary><div id="appearance-panel">'
        '<div class="thm-lbl">Theme</div>'
        '<div class="thm-modes" role="group" aria-label="Colour mode">'
        '<button class="thm" type="button" data-theme-set="dark" '
        'aria-pressed="false">Dark</button>'
        '<button class="thm" type="button" data-theme-set="light" '
        'aria-pressed="false">Light</button>'
        '<button class="thm" type="button" data-theme-set="sepia" '
        'aria-pressed="false" title="Warm, low-blue-light mode">Warm</button>'
        '<label class="thm thm-fallback"><input type="radio" id="fallback-mode-dark" '
        'name="fallback-theme" checked>Dark</label>'
        '<label class="thm thm-fallback"><input type="radio" id="fallback-mode-light" '
        'name="fallback-theme">Light</label>'
        '<label class="thm thm-fallback"><input type="radio" id="fallback-mode-sepia" '
        'name="fallback-theme">Warm</label>'
        '</div>'
        '<div class="thm-pack"><span id="theme-pack-name" hidden></span>'
        '<a id="theme-gallery-link" href="#themes" data-page="themes">More themes…</a></div>'
        '<div class="thm-accents" role="group" aria-label="Accent colour">'
        + swatches + fallback_swatches +
        '<label class="sw pick" title="Any colour you like">'
        f'<input type="color" id="accent-pick" value="{ACCENTS[0][0]}" '
        'aria-label="Custom accent colour"></label>'
        '</div>'
        '<div class="thm-lbl" style="margin-top:12px">Background &amp; Texture</div>'
        '<div class="bg-ctrl">'
        '<select id="bg-preset" aria-label="Background texture">'
        '<option value="none">None (Solid)</option>'
        '<option value="grid">Subtle Grid</option>'
        '<option value="dots">Retro Dots</option>'
        '<option value="scanlines">Arcade Scanlines</option>'
        '<option value="mesh">Ambient Accent Glow</option>'
        '</select>'
        '<input id="bg-url" type="url" placeholder="Wallpaper image URL (https://…)" aria-label="Wallpaper URL">'
        '<div class="row" style="gap:6px;margin-top:6px">'
        '<select id="bg-fit" aria-label="Wallpaper layout" style="flex:1">'
        '<option value="cover">Cover</option>'
        '<option value="contain">Contain</option>'
        '<option value="repeat">Tile / Repeat</option>'
        '<option value="center">Center</option>'
        '</select>'
        '<button type="button" class="mini" id="bg-clear" title="Clear wallpaper">Reset</button>'
        '</div>'
        '<label class="bg-range"><span>Opacity</span><input id="bg-opacity" type="range" min="5" max="80" value="22"></label>'
        '<label class="bg-range"><span>Blur</span><input id="bg-blur" type="range" min="0" max="20" value="0"></label>'
        '</div>'
        '<button id="notes-restore" type="button" hidden>Show hidden notices</button>'
        '<button id="chat-fab-restore" type="button" hidden>Show AI Chat button</button>'
        '</div></details>'
        '<a id="github-star-link" class="nav rail-community" href="https://github.com/BlizzHacker/romarr" '
        'target="_blank" rel="noopener noreferrer" aria-describedby="github-star-goal">'
        '<span aria-hidden="true">★</span><span>Star us on GitHub</span></a>'
        '<p id="github-star-goal" class="rail-community-note">1,000+ stars helps ROMarr qualify for '
        '<a href="https://community-scripts.org/" target="_blank" rel="noopener noreferrer">Proxmox Community Scripts</a>.</p>'
        '<a id="android-beta-link" href="https://groups.google.com/g/romarr-testers" '
        'target="_blank" rel="noopener noreferrer" class="nav" '
        'style="margin:8px 10px 4px;padding:7px 10px;font-size:12px;font-weight:600;'
        'color:var(--accent-text,#3ea6ff);background:var(--accent-soft,rgba(62,166,255,0.1));'
        'border:1px solid var(--border,#333);border-radius:6px;display:flex;align-items:center;gap:7px;">'
        '<span aria-hidden="true">📲</span><span>Android Beta</span>'
        '<span style="margin-left:auto;font-size:10px;opacity:.7">Play ↗</span></a>'
        '<a id="report-issue-link" class="nav rail-community" data-page="reports" href="#reports">Report an issue or idea</a>'
        '<div id="community-links" style="display:flex;gap:6px;margin:4px 10px 6px;">'
        '<a id="discord-link" href="https://discord.gg/ywNFceuAd" '
        'target="_blank" rel="noopener noreferrer" class="nav" '
        'title="Join the ROMarr Discord" '
        'style="flex:1;min-width:0;margin:0;padding:6px 8px;font-size:11.5px;font-weight:600;'
        'color:var(--text,#eff3f8);background:var(--surface-soft,rgba(255,255,255,0.03));'
        'border:1px solid var(--border,#273341);border-radius:6px;display:flex;align-items:center;justify-content:center;gap:4px;">'
        '<span>Discord</span><span style="font-size:10px;opacity:.7">↗</span></a>'
        '<a id="opencollective-link" href="https://opencollective.com/romarr" '
        'target="_blank" rel="noopener noreferrer" class="nav" '
        'title="Support ROMarr on Open Collective" '
        'style="flex:1.25;min-width:0;margin:0;padding:6px 8px;font-size:11.5px;font-weight:600;'
        'color:var(--accent-text,#3ea6ff);background:var(--surface-soft,rgba(255,255,255,0.03));'
        'border:1px solid var(--border,#273341);border-radius:6px;display:flex;align-items:center;justify-content:center;gap:4px;">'
        '<span>Open Collective</span><span style="font-size:10px;opacity:.7">↗</span></a>'
        '</div>'
        '</div>'
    )

# The nav, in *arr order. `count` names a stat the badge reads.
NAV = [
    ('Library', [
        ('library', 'Games', 'games'),
        ('add', 'Add New', None),
        ('discover', 'Discover', None),
        ('search', 'Interactive Search', None),
        ('soundtracks', 'Soundtracks', None),
    ]),
    ('Wanted', [
        ('missing', 'Missing', 'missing'),
        ('lists', 'Lists', None),
        ('calendar', 'Calendar', None),
    ]),
    ('Activity', [
        ('queue', 'Queue', 'queued'),
        ('history', 'History', None),
        ('blocklist', 'Blocklist', None),
        ('reports', 'Reports & Help', None),
        ('switch', 'Switch Updates & DLC', 'switch_gaps'),
    ]),
    ('Hub', [
        ('hub', 'Plugins', None),
        ('emulators', 'Emulators', None),
        ('portal', 'Library & Devices', None),
        ('handheld', 'Handheld Sync', None),
        ('peers', 'Friends', None),
        ('ecosystem', 'Ecosystem', None),
        ('agents', 'AI Agents', None),
        ('assistant', 'Chat Agent', None),
    ]),
    ('Settings', [
        ('general', 'General', None),
        ('themes', 'Themes', None),
        ('media', 'Media Management', None),
        ('profiles', 'Profiles', None),
        ('indexers', 'Indexers', None),
        ('clients', 'Download Clients', None),
        ('libraries', 'Libraries', None),
        ('cloud', 'Cloud & File Hosts', None),
        ('connections', 'Connections', None),
        ('metadata', 'Metadata', None),
        ('setup', 'Setup Guide', None),
        ('getstarted', 'Get Started', None),
    ]),
    ('System', [
        ('status', 'Status', None),
        ('health', 'Health', None),
        ('stats', 'Stats', None),
        ('update', 'Update', None),
        ('platforms', 'Platforms', None),
        ('collections', 'Collections', None),
        ('manualimport', 'Manual Import', None),
        ('tasks', 'Tasks', None),
        ('logs', 'Logs', None),
    ]),
]

GROUP_ICONS = {
    "Library": "▦", "Wanted": "⌕", "Activity": "◷",
    "Hub": "⬡", "Settings": "⚙", "System": "▤",
}

SETTINGS_ICON = (
    '<svg class="settings-glyph" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
    'stroke-linejoin="round" aria-hidden="true">'
    '<path d="M12 2.5l1.6.3.6 2.1a7.5 7.5 0 0 1 1.7.9l2.1-.8 1.3 1.4-.9 2.1'
    'a7.8 7.8 0 0 1 .9 1.7l2.1.6.3 1.7-.3 1.6-2.1.6a7.5 7.5 0 0 1-.9 1.7'
    'l.9 2.1-1.3 1.3-2.1-.8a7.5 7.5 0 0 1-1.7.9l-.6 2.1-1.6.3-1.7-.3'
    '-.6-2.1a7.5 7.5 0 0 1-1.7-.9l-2.1.8-1.3-1.3.9-2.1a7.5 7.5 0 0 1-.9-1.7'
    'l-2.1-.6-.3-1.6.3-1.7 2.1-.6a7.5 7.5 0 0 1 .9-1.7l-.9-2.1 1.3-1.4'
    ' 2.1.8a7.5 7.5 0 0 1 1.7-.9l.6-2.1z"/>'
    '<circle cx="12" cy="12" r="3"/>'
    '</svg>'
)

def _nav_html() -> str:
    """Render native category disclosures and canonical route links."""
    """Native details keep sidebar categories expandable without JavaScript.

    ROMarr's go(page) and RENDER registry still require JavaScript to render pages.
    """
    out = []
    for group, items in NAV:
        ident = group.lower()
        first_page = items[0][0]
        open_attr = ' open' if group == 'Library' else ''
        out.append(
            f'<details class="navgroup" name="romarr-groups" '
            f'data-group="{ident}"{open_attr}>'
            f'<summary class="navhead" data-group="{ident}" '
            f'data-first-page="{first_page}" aria-controls="navlinks-{ident}">'
            f'<span class="group-icon" aria-hidden="true">'
            f'{SETTINGS_ICON if group == "Settings" else escape(GROUP_ICONS[group])}</span>'
            f'<span class="group-title">{escape(group)}</span>'
        )
        if group == "Activity":
            # Same count API key as Queue, not a new endpoint.
            out.append(
                '<b class="ct parent-count" data-ct="queued" '
                'aria-label="Queued downloads"></b>'
            )
        out.append(f'</summary><div class="navlinks" id="navlinks-{ident}">')
        for page, label, count in items:
            badge = f'<b class="ct" data-ct="{count}"></b>' if count else ""
            out.append(
                f'<a id="nav-{page}" class="nav" href="#{page}" data-page="{page}">'
                f'<span class="lbl">{escape(label)}</span>{badge}</a>'
            )
        out.append('</div></details>')
    return ''.join(out)


JS = r"""
const $=s=>document.querySelector(s);
const j=(url,options,requireSuccess=false)=>fetch(url,options).then(response=>{
  if(requireSuccess&&!response.ok)throw new Error('Request failed: HTTP '+response.status);
  return response.json();
});
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
// Library counts here run to six figures; grouped, they are readable at a
// glance instead of a digit-counting exercise.
const fmt=n=>Number(n||0).toLocaleString();
const fmtBytes=n=>{let v=Number(n||0),u='B';for(const next of ['KiB','MiB','GiB','TiB']){if(v<1024)break;v/=1024;u=next;}return v.toFixed(v<10&&u!=='B'?1:0)+' '+u;};
const _parseUtc=s=>{
  if(!s) return null;
  const raw=String(s).trim();
  const hasTz=/Z$|[+-]\d{2}:?\d{2}$/i.test(raw);
  const d=new Date(hasTz?raw:raw.replace(' ','T')+'Z');
  return isNaN(d.getTime())?null:d;
};
const _pad2=n=>String(n).padStart(2,'0');
const fmtDate=s=>{
  const d=_parseUtc(s);
  if(!d) return String(s||'').slice(0,10);
  return `${d.getFullYear()}-${_pad2(d.getMonth()+1)}-${_pad2(d.getDate())}`;
};
const fmtDateTime=(s,sec=false,utc=false)=>{
  const d=_parseUtc(s);
  if(!d) return String(s||'').replace('T',' ').slice(0,sec?19:16);
  if(utc) return d.toISOString().replace('T',' ').slice(0,sec?19:16)+' UTC';
  const base=`${d.getFullYear()}-${_pad2(d.getMonth()+1)}-${_pad2(d.getDate())} ${_pad2(d.getHours())}:${_pad2(d.getMinutes())}`;
  return sec?`${base}:${_pad2(d.getSeconds())}`:base;
};
let PLATFORMS=[], SETTINGS={};
const platformsAZ=()=>[...PLATFORMS].sort((a,b)=>
  a.name.localeCompare(b.name,undefined,{sensitivity:'base',numeric:true}));

function enhancePlatformSelect(sel,placeholderText){
  if(!sel||sel._rpSelector) return;
  const wrap=document.createElement('div');
  wrap.className='rp-selector';
  const searchSvg='<svg class="rp-search-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg>';
  const arrowSvg='<svg class="rp-arrow-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"></polyline></svg>';
  const input=document.createElement('input');
  input.type='text';
  input.className='rp-input';
  input.autocomplete='off';
  input.spellcheck=false;
  if(placeholderText) input.placeholder=placeholderText;
  const drop=document.createElement('div');
  drop.className='rp-dropdown';
  drop.tabIndex=-1;
  wrap.innerHTML=searchSvg+arrowSvg;
  wrap.insertBefore(input,wrap.querySelector('.rp-arrow-icon'));
  wrap.appendChild(drop);
  sel.style.display='none';
  sel.parentNode.insertBefore(wrap,sel.nextSibling);
  sel._rpSelector=wrap;

  let isOpen=false, highlightedIndex=-1, visibleOptions=[];

  function getSelectedOption(){
    return sel.options[sel.selectedIndex]||sel.options[0]||null;
  }
  function updateInputDisplay(){
    const opt=getSelectedOption();
    if(!opt||(opt.disabled&&opt.value==='')){
      input.value='';
      if(opt&&opt.text) input.placeholder=opt.text;
    }else{
      input.value=opt.text;
    }
    input.disabled=!!sel.disabled;
  }
  function render(query=''){
    drop.innerHTML='';
    highlightedIndex=-1;
    visibleOptions=[];
    const q=query.trim().toLowerCase();
    const special=[], regular=[];
    for(let i=0;i<sel.options.length;i++){
      const o=sel.options[i];
      // Keep display-only placeholders out of dropdown results.
      if(o.disabled && o.value==='') continue;
      if(o.value===''||o.disabled) special.push(o);
      else regular.push(o);
    }
    const matchesSpecial=special.filter(o=>!q||o.text.toLowerCase().includes(q));
    const matchesRegular=regular.filter(o=>!q||o.text.toLowerCase().includes(q));
    if(!matchesSpecial.length&&!matchesRegular.length){
      const noMatch=document.createElement('div');
      noMatch.className='rp-no-match';
      noMatch.textContent='No platforms match';
      drop.appendChild(noMatch);
      return;
    }
    function addOpt(o){
      const div=document.createElement('div');
      div.className='rp-opt'+(o.selected?' selected':'')+(o.disabled?' disabled':'');
      div.textContent=o.text;
      div.dataset.value=o.value;
      if(!o.disabled){
        div.onmousedown=e=>{ e.preventDefault(); selectVal(o.value); };
        visibleOptions.push({el:div,opt:o});
      }
      drop.appendChild(div);
    }
    matchesSpecial.forEach(addOpt);
    if(matchesSpecial.length&&matchesRegular.length){
      const divider=document.createElement('div');
      divider.className='rp-divider';
      drop.appendChild(divider);
    }
    matchesRegular.forEach(addOpt);
  }
  function selectVal(val){
    if(sel.value!==val){
      sel.value=val;
      sel.dispatchEvent(new Event('change',{bubbles:true}));
    }
    updateInputDisplay();
    close();
  }
  function open(){
    if(sel.disabled) return;
    isOpen=true;
    wrap.classList.add('open');
    render('');
    input.select();
  }
  function close(){
    if(!isOpen) return;
    isOpen=false;
    wrap.classList.remove('open');
    updateInputDisplay();
  }
  input.onclick=()=>{ if(isOpen) close(); else open(); };
  input.oninput=()=>{
    if(!isOpen){ isOpen=true; wrap.classList.add('open'); }
    render(input.value);
  };
  input.onkeydown=e=>{
    if(e.key==='ArrowDown'){
      e.preventDefault();
      if(!isOpen){ open(); return; }
      if(!visibleOptions.length) return;
      highlightedIndex=(highlightedIndex+1)%visibleOptions.length;
      updateHighlight();
    }else if(e.key==='ArrowUp'){
      e.preventDefault();
      if(!isOpen){ open(); return; }
      if(!visibleOptions.length) return;
      highlightedIndex=(highlightedIndex-1+visibleOptions.length)%visibleOptions.length;
      updateHighlight();
    }else if(e.key==='Enter'){
      e.preventDefault();
      if(isOpen&&visibleOptions.length){
        const target=highlightedIndex>=0?visibleOptions[highlightedIndex]:visibleOptions[0];
        if(target) selectVal(target.opt.value);
      }
    }else if(e.key==='Escape'){
      close();
    }
  };
  function updateHighlight(){
    visibleOptions.forEach((item,idx)=>{
      item.el.classList.toggle('focused',idx===highlightedIndex);
      if(idx===highlightedIndex) item.el.scrollIntoView({block:'nearest'});
    });
  }
  document.addEventListener('pointerdown',e=>{
    if(!wrap.contains(e.target)) close();
  });
  sel.addEventListener('change',updateInputDisplay);
  if(typeof window !== 'undefined' && window.MutationObserver){
    new MutationObserver(()=>{
      input.disabled=!!sel.disabled;
    }).observe(sel,{attributes:true,attributeFilter:['disabled']});
  }
  updateInputDisplay();
}

function toast(msg){
  const t=document.createElement('div');
  t.className='toast'; t.textContent=msg; document.body.append(t);
  setTimeout(()=>t.remove(),4200);
}

/* ---------------- sidebar ---------------- */
// Translations (romarr/i18n.py). A string is its own key, so t() hands
// back the English text when no translation exists.
let I18N={language:'en',languages:{en:'English'},strings:{}};
const t=s=>(I18N.strings&&I18N.strings[s])||s;
// Pages render English. Rather than wrap every template string, the
// translator swaps UI text whose whole value is a catalog key: the direct
// text of buttons, labels, headings, table headers, options, help lines,
// empty states and toasts, plus placeholder, title and aria-label. Data
// (table cells, tiles, game names) is never matched, and anything inside
// [data-no-i18n] is left alone. The English is remembered, so switching
// language, or back to English, re-translates in place.
const I18N_TEXT='button,label,th,h1,h2,h3,h4,h5,summary,option,optgroup,legend,.help,.hint,.empty,.toast,.pill,.btn,.tab,.navgroup .group-title,.navlinks .nav .lbl,[data-i18n]';
const I18N_ATTRS=['placeholder','title','aria-label'];
let I18N_SEEN=false;
function i18nNode(n){
  const raw=n.nodeValue;
  if(n.__i18nOut!==raw){n.__i18nEn=raw.trim(); if(!n.__i18nEn) return;}
  const en=n.__i18nEn, out=t(en);
  if(out===en&&n.__i18nOut===undefined) return;
  const next=raw.replace(raw.trim(),out);
  n.__i18nOut=next;
  if(next!==raw) n.nodeValue=next;
}
function i18nEl(el){
  if(el.closest('[data-no-i18n]')) return;
  if(el.matches(I18N_TEXT))
    for(const n of el.childNodes) if(n.nodeType===3) i18nNode(n);
  for(const a of I18N_ATTRS){
    if(!el.hasAttribute(a)) continue;
    const memo=el.__i18nAttr||(el.__i18nAttr={}), cur=el.getAttribute(a);
    if(!memo[a]||memo[a].out!==cur) memo[a]={en:cur.trim()};
    const next=t(memo[a].en);
    memo[a].out=next;
    if(next!==cur) el.setAttribute(a,next);
  }
  if(el.dataset.i18nPlaceholder) el.placeholder=t(el.dataset.i18nPlaceholder);
}
const I18N_QUERY=I18N_TEXT+','+I18N_ATTRS.map(a=>'['+a+']').join(',')+',[data-i18n-placeholder]';
function applyI18n(root=document){
  if(!I18N_SEEN&&!Object.keys(I18N.strings||{}).length) return;
  I18N_SEEN=true;
  const top=root.nodeType===1?root:document.body;
  if(!top) return;
  if(top.matches&&top.matches(I18N_QUERY)) i18nEl(top);
  for(const el of top.querySelectorAll(I18N_QUERY)) i18nEl(el);
  document.documentElement.lang=I18N.language||'en';
}
let I18N_OBSERVER;
function watchI18n(){
  if(I18N_OBSERVER||typeof MutationObserver==='undefined'||!document.body) return;
  I18N_OBSERVER=new MutationObserver(list=>{
    if(!I18N_SEEN) return;
    for(const m of list){
      if(m.type==='characterData'){
        const p=m.target.parentElement;
        if(p&&p.matches(I18N_TEXT)&&!p.closest('[data-no-i18n]')) i18nNode(m.target);
        continue;
      }
      for(const n of m.addedNodes){
        if(n.nodeType===1) applyI18n(n);
        else if(n.nodeType===3&&n.parentElement) i18nEl(n.parentElement);
      }
    }
  });
  I18N_OBSERVER.observe(document.body,{childList:true,subtree:true,characterData:true});
}
async function loadI18n(lang=''){
  try{
    I18N=await j('/api/v1/i18n'+(lang?'?lang='+encodeURIComponent(lang):''));
  }catch(_){return;}
  document.documentElement.lang=I18N.language||'en';
  applyI18n();
  watchI18n();
}
function sidebarSyncNav(page){
  const current = [...document.querySelectorAll('.nav[data-page]')]
    .find(link=>link.dataset.page===page);
  const parent = current ? current.closest('.navgroup') : null;
  for(const group of document.querySelectorAll('.navgroup')){
    const selected = group===parent;
    group.open = selected;
    group.classList.toggle('current-group',selected);
    const head = group.querySelector('.navhead');
    head.classList.toggle('active-parent',selected);
    head.setAttribute('aria-expanded',String(selected));
  }
  for(const link of document.querySelectorAll('.nav[data-page]')){
    const selected = link===current;
    link.classList.toggle('on',selected);
    if(selected) link.setAttribute('aria-current','page');
    else link.removeAttribute('aria-current');
  }
}
function sidebarCloseDrawer(){
  const rail=$('#rail'), menu=$('#sidebar-menu');
  const wasOpen=rail.classList.contains('drawer-open');
  const returnFocus=rail.contains(document.activeElement);
  rail.classList.remove('drawer-open');
  document.documentElement.classList.remove('sidebar-drawer-open');
  $('#sidebar-scrim').hidden=true;
  menu.setAttribute('aria-expanded','false');
  $('#main').inert=false;
  rail.removeAttribute('role');
  rail.removeAttribute('aria-modal');
  if(wasOpen && returnFocus && window.matchMedia('(max-width:700px)').matches)
    menu.focus({preventScroll:true});
}
function sidebarFitViewport(){
  const rail=$('#rail');
  if(!window.matchMedia('(max-width:700px)').matches){
    sidebarCloseDrawer();
    rail.style.removeProperty('--sidebar-visual-height');
    rail.style.removeProperty('--sidebar-visual-top');
    return;
  }
  const view=window.visualViewport;
  const height=view ? view.height : window.innerHeight;
  const top=view ? view.offsetTop : 0;
  if(Number.isFinite(height) && height>0)
    rail.style.setProperty('--sidebar-visual-height',`${Math.floor(height)}px`);
  if(Number.isFinite(top))
    rail.style.setProperty('--sidebar-visual-top',`${Math.max(0,Math.floor(top))}px`);
}
function sidebarBindNav(){
  for(const head of document.querySelectorAll('.navhead[data-group]')){
    head.addEventListener('click',event=>{
      event.preventDefault(); // Native details still work when JS is disabled.
      go(head.dataset.firstPage);
    });
  }
  for(const link of document.querySelectorAll('.nav[data-page]')){
    link.addEventListener('click',event=>{
      if(event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      go(link.dataset.page);
      sidebarCloseDrawer();
    });
  }
  const rail=$('#rail'), menu=$('#sidebar-menu');
  menu.addEventListener('click',()=>{
    if(!window.matchMedia('(max-width:700px)').matches) return;
    if(rail.classList.contains('drawer-open')) return sidebarCloseDrawer();
    sidebarFitViewport();
    rail.classList.add('drawer-open');
    document.documentElement.classList.add('sidebar-drawer-open');
    rail.setAttribute('role','dialog');
    rail.setAttribute('aria-modal','true');
    $('#sidebar-scrim').hidden=false;
    menu.setAttribute('aria-expanded','true');
    // Focus the active category before making its opener's ancestor inert.
    const first=rail.querySelector('.navgroup[open] .navhead') || $('#sidebar-close');
    first.focus({preventScroll:true});
    $('#main').inert=true;
  });
  $('#sidebar-close').addEventListener('click',sidebarCloseDrawer);
  $('#sidebar-scrim').addEventListener('click',sidebarCloseDrawer);
  document.addEventListener('keydown',event=>{
    if(!rail.classList.contains('drawer-open')) return;
    if(event.key==='Escape'){
      event.preventDefault();
      sidebarCloseDrawer();
      menu.focus({preventScroll:true});
    }else if(event.key==='Tab'){
      const focusable=[...rail.querySelectorAll(
        'summary, a[href], button, input, select, textarea, [tabindex]:not([tabindex="-1"])'
      )].filter(el=>{
        if(el.disabled || el.getAttribute('tabindex')==='-1' ||
           !el.getClientRects().length || getComputedStyle(el).visibility==='hidden') return false;
        const closed=el.closest('details:not([open])');
        return !closed || el===closed.querySelector(':scope > summary');
      });
      const first=focusable[0], last=focusable[focusable.length-1];
      if(!first) return;
      const current=document.activeElement;
      if(event.shiftKey && (current===first || !rail.contains(current))){
        event.preventDefault(); last.focus();
      }else if(!event.shiftKey && (current===last || !rail.contains(current))){
        event.preventDefault(); first.focus();
      }
    }
  });
  sidebarFitViewport();
  window.addEventListener('resize',sidebarFitViewport,{passive:true});
  if(window.visualViewport){
    window.visualViewport.addEventListener('resize',sidebarFitViewport,{passive:true});
    window.visualViewport.addEventListener('scroll',sidebarFitViewport,{passive:true});
  }
  document.documentElement.classList.add('sidebar-ready');
}

/* ---------------- routing ---------------- */
let activePage=null, pageVersion=0, metadataLookup=null;
let exoJobSeq=0;
// Keep the last successful Identify result only for the current browser page.
let metadataFilename='Chrono.Trigger.USA.v1.1.smc';
let metadataCachedFilename='', metadataCachedResult=null;
let metadataProviderRevision='';
function metadataInvalidate(){metadataCachedFilename='';metadataCachedResult=null;}
let ROUTE_ARGS=[], ROUTE_SPEC="";
function gameHref(platform,id,title,source="",libraryId=""){
  const route="#game/"+encodeURIComponent(platform||"")+"/"+encodeURIComponent(id?String(id):"~"+title)+"/"+encodeURIComponent(source);
  return libraryId?route+"/"+encodeURIComponent(libraryId)+"/"+encodeURIComponent(id?title||"":""):route;
}
function go(pageSpec){
  const parts=String(pageSpec).split("/");
  let page=parts[0];
  ROUTE_ARGS=parts.slice(1).map(x=>{try{return decodeURIComponent(x);}catch{return x;}});
  ROUTE_SPEC=String(pageSpec);
  // Hashes are untrusted input; inherited Object properties are not renderers.
  if(!Object.prototype.hasOwnProperty.call(RENDER,page)){page='library';pageSpec='library';ROUTE_ARGS=[];ROUTE_SPEC='library';}
  if(typeof RENDER!=='undefined'&&RENDER._queueTimer){clearInterval(RENDER._queueTimer);RENDER._queueTimer=null;}
  if(RENDER._libraryTimer){clearTimeout(RENDER._libraryTimer);RENDER._libraryTimer=null;}
  if(activePage==='themes'&&page!=='themes'&&typeof ROMTHEME!=='undefined'&&ROMTHEME.endPreview) ROMTHEME.endPreview();
  activePage=page;
  ++pageVersion;
  metadataLookup?.abort();
  metadataLookup=null;
  location.hash=pageSpec;
  sidebarSyncNav(page==='game'?'library':page);
  const titles={soundtracks:'Soundtracks',switch:'Switch Updates & DLC',library:'Games',game:'Game',add:'Add New Game',search:'Interactive Search',
    missing:'Wanted — Missing',lists:'Import Lists',stats:'Statistics',
    discover:'Discover',ecosystem:'The Ecosystem',peers:'Friends',handheld:'Handheld Sync',
    queue:'Queue',history:'History',media:'Media Management',profiles:'Profiles',
    indexers:'Indexers',clients:'Download Clients',libraries:'Libraries',
    general:'General',themes:'Themes',
    status:'System Status',health:'Health',platforms:'Platforms',tasks:'Tasks',logs:'Logs',
    update:'Update',
    blocklist:'Blocklist',connections:'Connections',metadata:'Metadata',
    calendar:'Release Calendar',manualimport:'Manual Import',
    collections:'Collections \u2014 full sets and 1G1R',
    getstarted:'Get Started',setup:'Setup Guide',reports:'Reports & Help',
    hub:'ROM Hub — Plugins',emulators:'Emulator Hub',portal:'Library & Devices',assistant:'Chat Agent',cloud:'Cloud & File Hosts',agents:'AI Agents (MCP)'};
  $('#top h1').textContent=t(titles[page]||'ROMarr');
  $('#search').classList.toggle('hide', page !== 'library');
  (RENDER[page]||RENDER.library)();
}
addEventListener('hashchange',()=>{
  const page=location.hash.slice(1)||'library';
  if(page!==ROUTE_SPEC) go(page);
});

/* ---------------- plugin dashboard ---------------- */
// A README rendered from Markdown. Everything is escaped first; only the
// handful of constructs plugin READMEs use are turned back into markup, and
// a link survives only when it is https.
const mdLite=text=>{
  const lines=String(text||'').replace(/\r/g,'').split('\n');
  // Code spans are lifted out first and put back last, so `**x**` inside
  // backticks stays literal instead of turning bold.
  const inline=s=>{const codes=[];
    const t=esc(s)
      .replace(/`([^`]+)`/g,(m,c)=>'\u0000'+(codes.push(c)-1)+'\u0000')
      .replace(/\*\*([^*]+)\*\*/g,'<b>$1</b>')
      .replace(/(^|[^*\w])\*([^*\s][^*]*?)\*(?![*\w])/g,'$1<i>$2</i>')
      .replace(/\[([^\]]+)\]\((https:\/\/[^)\s]+)\)/g,
        (m,label,url)=>'<a href="'+url+'" target="_blank" rel="noopener">'+label+'</a>');
    return t.replace(/\u0000(\d+)\u0000/g,(m,n)=>'<code>'+codes[Number(n)]+'</code>');};
  const cells=r=>r.trim().replace(/^\|/,'').replace(/\|$/,'').split('|').map(c=>c.trim());
  let html='', i=0;
  while(i<lines.length){
    const l=lines[i];
    if(l.startsWith('```')){
      const code=[]; i++;
      while(i<lines.length&&!lines[i].startsWith('```')) code.push(lines[i++]);
      i++; html+='<pre class="pd-code">'+esc(code.join('\n'))+'</pre>'; continue;
    }
    const h=l.match(/^(#{1,4})\s+(.*)/);
    if(h){const n=h[1].length+2; html+='<h'+n+'>'+inline(h[2])+'</h'+n+'>'; i++; continue;}
    if(l.trim().startsWith('|')){
      const rows=[];
      while(i<lines.length&&lines[i].trim().startsWith('|')) rows.push(lines[i++]);
      const body=rows.filter(r=>!/^[\s|:-]+$/.test(r));
      html+='<table class="pd-table">'+body.map((r,n)=>'<tr>'+cells(r).map(c=>
        n?'<td>'+inline(c)+'</td>':'<th>'+inline(c)+'</th>').join('')+'</tr>').join('')+'</table>';
      continue;
    }
    if(/^ {4}\S/.test(l)){
      const code=[];
      while(i<lines.length&&(/^ {4}/.test(lines[i])||!lines[i].trim())) code.push(lines[i++].slice(4));
      html+='<pre class="pd-code">'+esc(code.join('\n').trim())+'</pre>'; continue;
    }
    if(/^\s*[-*]\s+/.test(l)){
      const items=[];
      while(i<lines.length&&/^\s*[-*]\s+/.test(lines[i])) items.push(lines[i++].replace(/^\s*[-*]\s+/,''));
      html+='<ul>'+items.map(x=>'<li>'+inline(x)+'</li>').join('')+'</ul>'; continue;
    }
    if(/^\s*\d+[.)]\s+/.test(l)){
      const items=[];
      while(i<lines.length&&/^\s*\d+[.)]\s+/.test(lines[i])) items.push(lines[i++].replace(/^\s*\d+[.)]\s+/,''));
      html+='<ol>'+items.map(x=>'<li>'+inline(x)+'</li>').join('')+'</ol>'; continue;
    }
    if(!l.trim()){i++; continue;}
    const para=[];
    do{para.push(lines[i++]);}
    while(i<lines.length&&lines[i].trim()&&!/^(#{1,4}\s|```|\s*\||\s*[-*]\s|\s*\d+[.)]\s| {4}\S)/.test(lines[i]));
    html+='<p>'+inline(para.join(' '))+'</p>';
  }
  return html;
};

function pluginBrowserLink(row){
  if(row.browser_assisted!==true) return '';
  const value=row.url;
  if(typeof value==='string' && /^https?:\/\/[^/]/i.test(value) && !/[\u0000-\u0020\u007f\\]/.test(value)){
    try{
      const url=new URL(value);
      if(url.hostname && !url.username && !url.password){
        return '<div><a href="'+esc(url.href)+'" target="_blank" rel="noopener noreferrer">Open in browser</a></div>';
      }
    }catch{/* A malformed URL cannot be opened. */}
  }
  return '<div class="help">Browser link unavailable</div>';
}

// One installed plugin's own page: what it is, what it still needs, its
// settings from its manifest, how to use it, a way to try it, and its README.
const pluginDashboard=async(slug,onBack)=>{
  const p=$('#page'), version=pageVersion;
  const current=()=>activePage==='hub'&&pageVersion===version;
  p.innerHTML='<div class="empty">Opening '+esc(slug)+'…</div>';
  let d;
  try{d=await j('/api/v1/hub/plugin/detail?slug='+encodeURIComponent(slug));}
  catch(e){d={ok:false,error:'ROMarr did not answer.'};}
  if(!current()) return;
  const back='<button class="mini" id="pd-back">&larr; All plugins</button>';
  const reopen=()=>{if(current()) pluginDashboard(slug,onBack);};
  if(!d.ok){
    p.innerHTML=back+'<div class="panel-note panel-warn">'+esc(d.error||'Could not open this plugin.')+'</div>';
    $('#pd-back').onclick=onBack; return;
  }
  const ACRONYMS={api:'API',url:'URL',id:'ID',ids:'IDs',ra:'RA',crc:'CRC',md5:'MD5',sha1:'SHA1',
    ssh:'SSH',ftp:'FTP',http:'HTTP',https:'HTTPS',bios:'BIOS',rom:'ROM',roms:'ROMs',dat:'DAT',igdb:'IGDB'};
  const label=k=>esc(k.split('_').map((w,n)=>ACRONYMS[w]||(n?w:w.charAt(0).toUpperCase()+w.slice(1))).join(' '));
  const def=f=>(f.default===undefined||f.default===null||f.default===''||
    (Array.isArray(f.default)&&!f.default.length))?'':'<br><span style="color:var(--dim)">Default: '+esc(Array.isArray(f.default)?f.default.join(', '):String(f.default))+'</span>';
  const field=f=>{
    const help=(f.help||def(f))?'<div class="help">'+esc(f.help||'')+def(f)+'</div>':'';
    if(f.type==='secret') return '<div class="pd-field"><label>'+label(f.key)+' (secret)</label>'
      +'<input type="password" data-ps="'+esc(f.key)+'" autocomplete="new-password" maxlength="4096" placeholder="'
      +(f.set?'Saved. Leave blank to keep it':'Not set')+'">'
      +(f.set?'<label class="help"><input type="checkbox" data-pclear="'+esc(f.key)+'"> Remove the saved value</label>':'')
      +help+'</div>';
    if(f.type==='bool') return '<div class="pd-field"><label><input type="checkbox" data-pk="'+esc(f.key)+'"'
      +(f.value?' checked':'')+'> '+label(f.key)+'</label>'+help+'</div>';
    if(f.type==='int') return '<div class="pd-field"><label>'+label(f.key)+'</label><input type="number" step="1" data-pk="'
      +esc(f.key)+'" value="'+esc(f.value==null?'':String(f.value))+'">'+help+'</div>';
    if(f.type==='list[str]') return '<div class="pd-field"><label>'+label(f.key)+' (one per line)</label><textarea data-pk="'
      +esc(f.key)+'">'+esc((f.value||[]).join('\n'))+'</textarea>'+help+'</div>';
    return '<div class="pd-field"><label>'+label(f.key)+'</label><input type="text" data-pk="'+esc(f.key)
      +'" value="'+esc(f.value==null?'':String(f.value))+'">'+help+'</div>';
  };
  const caps=d.capabilities||[];
  const canSync=caps.includes('sync')&&d.enabled;
  const tries=[];
  if(caps.includes('search')) tries.push('<div class="pd-field"><label>Search this plugin only</label>'
    +'<div class="row"><input type="text" id="pd-q" placeholder="Game title, for example Super Metroid" maxlength="200">'
    +'<input type="text" id="pd-plat" placeholder="Platform (optional, e.g. snes)" maxlength="40">'
    +'<button class="mini accent" data-run="search">Search</button></div></div>');
  if(caps.includes('metadata')) tries.push('<div class="pd-field"><label>Enrich a RomM game</label>'
    +'<div class="row"><input type="text" id="pd-rom" inputmode="numeric" placeholder="RomM game id, e.g. 61640" maxlength="12">'
    +'<input type="text" id="pd-sid" placeholder="Exact name or hash (optional)" maxlength="300">'
    +'<button class="mini accent" data-run="enrich">Enrich in RomM</button></div>'
    +'<div class="help">This writes what the plugin finds to that game in RomM. Leave the exact name '
    +'empty to match on the library\'s own name and hashes.</div></div>');
  ['cores','assets','firmware'].filter(c=>caps.includes(c)).forEach(c=>tries.push(
    '<button class="mini" data-run="'+c+'">List '+c+'</button> '));
  p.innerHTML=back
    +'<div class="pd-head"><h2>'+esc(d.name)+'</h2><span class="pill">v'+esc(d.version)+'</span>'
    +(d.update_available?'<span class="pill" title="Update it from the plugins page">Update available: v'+esc(d.catalogue_version)+'</span>':'')
    +'<span class="'+(d.enabled?'dot-ok':'dot-off')+'"></span><span>'+(d.enabled?'Enabled':'Disabled')+'</span>'
    +'<button class="mini" id="pd-toggle">'+(d.enabled?'Disable':'Enable')+'</button>'
    +(String(d.repository||'').startsWith('https://')?'<a href="'+esc(d.repository)+'" target="_blank" rel="noopener">Source and instructions</a>':'')
    +'</div>'
    +(d.description?'<p>'+esc(d.description)+'</p>':'')
    +(d.needs||[]).map(n=>'<div class="panel-note panel-warn">'+esc(n)+'</div>').join('')
    +'<div class="pd-grid">'
    +((d.whats_new&&(d.whats_new.items||[]).length)?'<div class="pd-box"><h3>What\'s new in '+esc(d.whats_new.version)+'</h3><ul>'
      +d.whats_new.items.map(i=>'<li>'+esc(i.replace(/\*\*|`/g,''))+'</li>').join('')+'</ul></div>':'')
    +'<div class="pd-box"><h3>What it does and how to use it</h3>'
    +((d.guide||[]).map(g=>'<b>'+esc(g.title)+'</b><ul>'+g.steps.map(s=>'<li>'+esc(s)+'</li>').join('')+'</ul>').join('')
      ||'<p class="help">This plugin declares no capabilities ROMarr knows how to use.</p>')
    +((d.network||[]).length?'<p class="help">Connects to: '+esc(d.network.join(', '))+'</p>':'')
    +((d.platforms||[]).length?'<p class="help">Covers '+d.platforms.length+' platforms.</p>':'')
    +'</div>'
    +'<div class="pd-box"><h3>Settings</h3>'
    +((d.fields||[]).length?'<form id="pd-form" autocomplete="off">'+d.fields.map(field).join('')
      +'<button class="btn" type="submit">Save settings</button></form>'
      :'<p class="help">This plugin has no settings.</p>')
    +'</div>'
    +(canSync?'<div class="pd-box"><h3>Source sync</h3>'
      +'<button class="mini" id="pd-sync">Sync now</button>'
      +'<p id="pd-sync-message" class="help" role="status"></p>'
      +'<progress id="pd-sync-progress" aria-label="Source sync progress" hidden></progress>'
      +'<div id="pd-sync-results"></div></div>':'')
    +(tries.length?'<div class="pd-box"><h3>Try it</h3>'+tries.join('')+'<div id="pd-out"></div></div>':'')
    +'</div>'
    +(d.terms?'<div class="panel-note"><b>Terms.</b> '+esc(d.terms)+'</div>':'')
    +(d.readme?'<details class="adv pd-box"><summary><b>Instructions (README)</b></summary><div class="pd-readme">'
      +mdLite(d.readme)+'</div></details>':'');
  $('#pd-back').onclick=onBack;
  $('#pd-toggle').onclick=async()=>{
    const r=await fetch('/api/v1/hub/plugin',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({slug,action:d.enabled?'disable':'enable'})}).then(r=>r.json()).catch(()=>({}));
    toast(r.ok?(d.enabled?'Disabled ':'Enabled ')+d.name:(r.err||r.error||'Could not change it'));
    reopen();
  };
  const sync=$('#pd-sync');
  const pollInterval=800;
  let timer, retryDelay=pollInterval, statusRequest=0;
  const ownsSync=()=>current()&&sync?.isConnected&&$('#pd-sync')===sync;
  async function pollSync(){
    if(!ownsSync()) return;
    clearTimeout(timer);
    const request=++statusRequest;
    const status=await j('/api/v1/hub/plugin/sync?slug='+encodeURIComponent(slug)).catch(()=>null);
    if(!ownsSync()||request!==statusRequest) return;
    const message=$('#pd-sync-message'), progress=$('#pd-sync-progress'), results=$('#pd-sync-results');
    const submit=$('#pd-form button[type=submit]');
    if(!status?.ok){
      message.textContent='Could not read sync progress. Retrying…';
      if(ownsSync()) timer=setTimeout(pollSync,retryDelay);
      retryDelay=Math.min(5000,retryDelay*2);
      return;
    }
    retryDelay=pollInterval;
    const running=status.state==='running';
    sync.disabled=running;
    if(submit) submit.disabled=running;
    message.textContent=(running&&status.total?status.done+' / '+status.total+' · ':'')+(status.message||'');
    progress.hidden=!running;
    if(status.total){
      progress.max=status.total;
      progress.value=status.done;
    }else progress.removeAttribute('value');
    const rows=status.result?.sources||[];
    results.innerHTML=rows.length?'<table class="pd-table"><thead><tr><th>Source</th><th>Entries</th>'
      +'<th>Indexes</th><th>Skipped</th><th>Result</th></tr></thead><tbody>'
      +rows.map(x=>'<tr><td>'+esc(x.name||x.url||'Source')+'</td><td>'+esc(String(x.entries??'—'))
        +'</td><td>'+esc(String(x.indexes??'—'))+'</td><td>'+esc(String(x.skipped??'—'))
        +'</td><td>'+esc(x.error||(x.ok?'Synced':'Failed'))+'</td></tr>').join('')+'</tbody></table>':'';
    if(running&&ownsSync()) timer=setTimeout(pollSync,pollInterval);
  }
  if(sync){
    sync.onclick=async()=>{
      sync.disabled=true;
      clearTimeout(timer);
      ++statusRequest;
      const result=await fetch('/api/v1/hub/plugin/sync-start',{method:'POST',
        headers:{'Content-Type':'application/json'},body:JSON.stringify({slug})})
        .then(r=>r.json()).catch(()=>({error:'ROMarr did not answer.'}));
      if(!ownsSync()) return;
      if(!result.ok) toast(result.error||'Could not start sync.');
      pollSync();
    };
    pollSync();
  }
  const form=$('#pd-form');
  if(form) form.onsubmit=async e=>{
    e.preventDefault();
    const values={}, secrets={}, clear=[];
    form.querySelectorAll('[data-pk]').forEach(el=>{
      values[el.dataset.pk]=el.type==='checkbox'?el.checked:el.tagName==='TEXTAREA'
        ?el.value.split('\n').map(x=>x.trim()).filter(Boolean):el.value;});
    form.querySelectorAll('[data-ps]').forEach(el=>{if(el.value.trim())secrets[el.dataset.ps]=el.value;});
    form.querySelectorAll('[data-pclear]').forEach(el=>{if(el.checked)clear.push(el.dataset.pclear);});
    const btn=form.querySelector('button[type=submit]'); btn.disabled=true;
    const r=await fetch('/api/v1/hub/plugin/config',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({slug,values,secrets,clear})}).then(r=>r.json()).catch(()=>({error:'ROMarr did not answer.'}));
    if(r.ok){toast(r.sync?'Settings saved. Sync started.':'Settings saved'); reopen();}
    else{btn.disabled=false; toast(r.error||'Could not save the settings');}
  };
  p.querySelectorAll('button[data-run]').forEach(b=>b.onclick=async()=>{
    const action=b.dataset.run, out=$('#pd-out');
    const payload={slug,action};
    if(action==='search'){payload.query=$('#pd-q').value; payload.platform=$('#pd-plat').value;}
    if(action==='enrich'){
      payload.rom_id=$('#pd-rom').value.trim(); payload.source_id=$('#pd-sid').value.trim();
      if(!confirm('Write '+d.name+' metadata to RomM game '+payload.rom_id+'?')) return;
    }
    b.disabled=true; out.innerHTML='<p class="help">Working… this can take a minute.</p>';
    const r=await fetch('/api/v1/hub/plugin/run',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(payload)}).then(r=>r.json()).catch(()=>({error:'ROMarr did not answer.'}));
    b.disabled=false;
    if(r.rows) out.innerHTML=(r.error?'<div class="panel-note panel-warn">'+esc(r.error)+'</div>':'')
      +(r.rows.length?'<table class="pd-table"><tr><th>Title</th><th>Platform</th><th>Size</th></tr>'
        +r.rows.map(x=>'<tr><td>'+esc(x.title||'')
          +pluginBrowserLink(x)+'</td><td>'+esc(x.platform||'')+'</td><td>'
          +(x.size_bytes?esc((x.size_bytes/1048576).toFixed(1)+' MB'):'')+'</td></tr>').join('')+'</table>'
        :'<p class="help">No results from this plugin for that search.</p>');
    else out.innerHTML=(r.error?'<div class="panel-note panel-warn">'+esc(r.error)+'</div>':'')
      +((r.lines||[]).length?'<pre class="pd-out">'+esc(r.lines.join('\n'))+'</pre>':'');
  });
};

/* ---------------- pages ---------------- */
const RENDER={};
/** Where a plugin is listed: official, an added catalogue, or installed by hand. */
function pluginOrigin(pl){
  const label=pl.origin==='official'?'Official'
    :pl.origin==='catalogue'?'Catalogue: '+(pl.catalogue||'added')
    :pl.origin==='local'?'Installed by hand':'';
  const hint=pl.origin==='official'?'Listed in the ROM Hub catalogue every install shares.'
    :pl.origin==='catalogue'?'Listed by a catalogue added on this install only. Other installs will not show it until they add the same catalogue.'
    :'Installed on this install without a catalogue listing. Other installs will not show it.';
  return label?'<span class="pill" title="'+esc(hint)+'" style="font-size:11px">'+esc(label)+'</span>':'';
}

/** "42 official · 2 from added catalogues · 1 installed by hand". */
function pluginSources(d){
  const s=d.sources||{};
  if(s.official===undefined)return '';
  const parts=[s.official+' official'];
  if(s.third_party)parts.push(s.third_party+' from '+((s.third_party_catalogues||[]).join(', ')||'added catalogues'));
  if(s.local)parts.push(s.local+' installed by hand');
  return '<p class="help" style="margin:4px 0 8px">'+esc(parts.join(' · '))
    +'. Only the official plugins appear on every install; the rest are specific to this one.</p>';
}

RENDER.hub=async()=>{
  // Installing a plugin means running its author's code. Whether that code is
  // confined is the thing to know first, so it goes at the top of the page
  // rather than in a log the operator will never read.
  const version=typeof pageVersion==='number'?pageVersion:null;
  const current=()=>version===null||(version===pageVersion&&activePage==='hub');
  let showingCatalogue=true;
  let hs=await j('/api/v1/hub/status').catch(()=>({}));
  if(!current())return;
  const p=$('#page');
  p.innerHTML='<div class="empty">Reading the plugin catalogue…</div>';

  // State lives here rather than in the DOM: a filter that has to be read
  // back out of the markup drifts from what is actually displayed.
  let q='', cap='', inst='', actionError='';

  const load=async()=>{
    const qs=new URLSearchParams();
    if(q) qs.set('q',q);
    if(cap) qs.set('capability',cap);
    if(inst) qs.set('installed',inst);
    return j('/api/v1/hub/catalogue?'+qs.toString())
      .catch(()=>({items:[],facets:{capabilities:[],platforms:[]},error:'ROM Hub unreachable'}));
  };

  const repairAction=pl=>'<span class="help">Repair needed</span>'
    +(pl.repair_available?'<button class="mini accent" data-act="repair" data-slug="'
      +esc(pl.slug)+'">Repair</button>':'');
  const card=pl=>{
    const caps=(pl.capabilities||[]).map(c=>'<span class="pill">'+esc(c)+'</span>').join(' ');
    const net=(pl.network||[]).slice(0,2).join(', ');
    const action = pl.runnable===false
      ? '<span class="help" style="margin:0" title="Plugins run on a ROMarr server or desktop install.">Server or desktop only</span>'
      : pl.broken
      ? repairAction(pl)
      : pl.installed
      ? '<span class="'+(pl.enabled?'dot-ok':'dot-off')+'"></span>'
        +'<span class="help" style="margin:0">'+(pl.enabled?'Enabled':'Disabled')+'</span>'
        +'<button class="mini accent" data-open="'+esc(pl.slug)+'">Open</button>'
        +'<button class="mini" data-act="'+(pl.enabled?'disable':'enable')+'" '
        +'data-slug="'+esc(pl.slug)+'">'+(pl.enabled?'Disable':'Enable')+'</button>'
      : '<button class="mini accent" data-act="install" data-slug="'+esc(pl.slug)+'">Install'
        +(pl.key_required?' · key needed':'')+'</button>';
    const ia=hs.archive_org_auth||{};
    const authForm=(pl.slug==='archive-org'&&pl.installed&&!pl.broken)
      ?'<div style="margin-top:12px"><b>Archive.org login</b>'
        +'<p class="help">'+(ia.external
          ?'Managed by external credentials (read-only here).'
          :ia.configured?'Account credentials saved. Enter both fields to replace them.'
          :'Optional account for restricted ZIP listings and downloads.')
        +'</p>'
        +(ia.error?'<p class="help">'+esc(ia.error)+'</p>':'')
        +(ia.external?'':'<form id="ia-auth-form" autocomplete="off">'
          +'<div class="row"><input id="ia-email" type="email" placeholder="Archive.org email" '
          +'autocomplete="off" required maxlength="320">'
          +'<input id="ia-password" type="password" placeholder="Password" '
          +'autocomplete="new-password" required maxlength="4096"></div>'
          +'<div class="row"><button class="mini accent" type="submit">Save login</button>'
          +(ia.configured?'<button class="mini" id="ia-auth-clear" type="button">Clear login</button>':'')
          +'</div></form>')
        +'</div>' : '';
    const cm=hs.compressatorium||{};
    const cmForm=(pl.slug==='compressatorium'&&pl.installed&&!pl.broken)
      ?'<div style="margin-top:12px"><b>Compressatorium connection</b>'
        +'<p class="help">'+(cm.source==='env'
          ?'Set by COMPRESSATORIUM_URL ('+esc(cm.url||'')+'); the environment wins over these fields.'
          :cm.configured?'Batch decompression sends disc images to '+esc(cm.url||'')+'.'
          :'Set the address of your Compressatorium container to let batch decompression use it.')
        +' Mount your library into it at the same path ROMarr uses.</p>'
        +'<form id="cm-form" autocomplete="off">'
        +'<input type="text" autocomplete="username" style="display:none" aria-hidden="true" tabindex="-1">'
        +'<div class="row"><input id="cm-url" type="url" placeholder="http://compressatorium:8080" '
        +'maxlength="2048" value="'+esc(cm.source==='plugin'?(cm.url||''):'')+'">'
        +'<input id="cm-key" type="password" placeholder="'+(cm.api_key_set?'API key saved':'API key (optional)')+'" '
        +'autocomplete="new-password" maxlength="4096"></div>'
        +'<div class="row"><button class="mini accent" type="submit">Save</button>'
        +(cm.api_key_set&&cm.source!=='env'?'<button class="mini" id="cm-clear" type="button">Clear API key</button>':'')
        +'</div></form>'
        +'<p class="help">'+esc(cm.credit||'')+'</p></div>'
        +'<div style="margin-top:12px"><b>Format preview</b>'
        +'<p class="help">See which format each file would become for a platform and player, '
        +'what cannot be done and why, and the estimated saving. Read-only: nothing is converted, '
        +'written or removed. Running a conversion and cleaning up originals are separate API '
        +'requests (see docs/CONVERSION.md).</p>'
        +'<form id="fp-form" autocomplete="off"><div class="row">'
        +'<input id="fp-dir" placeholder="/library/psx" maxlength="1024" required>'
        +'<input id="fp-platform" placeholder="platform, e.g. psx" maxlength="64">'
        +'<input id="fp-player" placeholder="player, e.g. duckstation" maxlength="64"></div>'
        +'<div class="row"><button class="mini accent" type="submit">Preview</button></div></form>'
        +'<div id="fp-out"></div></div>' : '';
    const md=hs.mdm||{};
    const mdOpt=(value,label,current)=>'<option value="'+esc(value)+'"'
      +(current===value?' selected':'')+'>'+esc(label)+'</option>';
    // A failed status request must not show an editable form full of
    // defaults: saving it would overwrite the shared configuration.
    const mdForm=(pl.slug==='mdm'&&pl.installed&&!pl.broken&&!hs.mdm)
      ?'<div style="margin-top:12px"><p class="help">Mister Download Manager settings could not be loaded. Reload the page to change them.</p></div>'
      :(pl.slug==='mdm'&&pl.installed&&!pl.broken)
      ?'<div style="margin-top:12px"><b>Mister Download Manager settings</b>'
        +'<p class="help">'+(md.configured
          ?'The Standalone Direct HTTP and BitTorrent (MDM) download clients use these settings ('
            +esc(md.mode||'')+' mode). Saving either client changes them here too.'
          :'Pick a mode to have the Standalone Direct HTTP and BitTorrent (MDM) download clients '
            +'use these settings. Left unset, each client keeps its own.')+'</p>'
        +'<form id="md-form" autocomplete="off">'
        +'<input type="text" autocomplete="username" style="display:none" aria-hidden="true" tabindex="-1">'
        +'<div class="row"><select id="md-mode" title="Mode">'
        +mdOpt('','Not set (clients keep their own)',md.mode||'')
        +mdOpt('cli','Local MDM CLI',md.mode||'')
        +mdOpt('remote','Remote MDM daemon or desktop (HTTPS)',md.mode||'')+'</select>'
        +'<input id="md-url" type="url" placeholder="https://127.0.0.1:8463" maxlength="2048" '
        +'title="Remote MDM URL" value="'+esc(md.remote_url||'')+'"></div>'
        +'<div class="row"><input id="md-token" type="password" placeholder="'
        +(md.api_token_set?'API token saved':'API token (Remote mode)')+'" '
        +'autocomplete="new-password" maxlength="4096">'
        +'<input id="md-conns" type="number" min="1" max="128" step="1" title="Connections (direct HTTP)" '
        +'value="'+esc(String(md.connections||8))+'">'
        +'<select id="md-cat" title="Category (Remote mode)">'
        +[''].concat(md.categories||[]).map(c=>mdOpt(c,c||'No category',md.category||'')).join('')
        +'</select></div>'
        +'<div class="row"><button class="mini accent" type="submit">Save</button>'
        +(md.api_token_set?'<button class="mini" id="md-clear" type="button">Clear API token</button>':'')
        +'</div></form>'
        +'<p class="help">'+esc(md.credit||'')+'</p></div>' : '';
    const ap=hs.arcade_punks||{};
    const apRoutes=ap.routes||{};
    const apKinds=[['nzb','NZB'],['torrent','Torrent'],['mega','Mega'],['rapidgator','Rapidgator']];
    const apForm=(pl.slug==='arcade-punks'&&pl.installed&&!pl.broken)
      ?'<div style="margin-top:12px"><b>Download an Arcade Punks link</b>'
        +'<p class="help">Members: copy a link from the download area of a post and paste it here. '
        +apKinds.map(([k,label])=>label+' &rarr; '+(apRoutes[k]?esc(apRoutes[k]):'no client set up')).join(' &middot; ')
        +'</p>'
        +'<form id="ap-form" autocomplete="off">'
        +'<div class="row"><input id="ap-url" type="url" required maxlength="2048" '
        +'placeholder="https://arcade-punks.com/arcadepunks/2025-01/nzb/name.zip"></div>'
        +'<div class="row"><input id="ap-game" type="text" maxlength="200" placeholder="Name (optional)">'
        +'<input id="ap-platform" type="text" maxlength="64" placeholder="Platform to import into (optional)"></div>'
        +'<div class="row"><button class="mini accent" type="submit">Download</button></div></form>'
        +'<p class="help" id="ap-msg" aria-live="polite"></p>'
        +'<form id="ap-search" autocomplete="off"><div class="row">'
        +'<input id="ap-q" type="search" maxlength="200" placeholder="Search Arcade Punks">'
        +'<button class="mini" type="submit">Search</button></div></form>'
        +'<ul id="ap-results" class="help"></ul>'
        +'<details><summary>Usenet and NZBGet setup, from the Arcade Punks guides</summary><ol class="help">'
        +((ap.hints||{}).nzbget||[]).map(step=>'<li>'+esc(step)+'</li>').join('')
        +'<li>Newsgroup: '+esc(((ap.hints||{}).newsgroups||[]).join(', '))+'</li></ol></details>'
        +'<p class="help">'+esc(ap.credit||'')+'</p></div>' : '';
    return '<div class="pcard'+(pl.installed&&!pl.broken?' installed':'')+'">'
      +'<h4>'+esc(pl.name)+(pl.author?'<span class="by">by '+esc(pl.author)+'</span>':'')+'</h4>'
      +pluginOrigin(pl)
      +'<div class="desc">'+esc(pl.description||'No description supplied.')+'</div>'
      +'<div class="meta">'+(caps||'<span class="help" style="margin:0">no capabilities declared</span>')+'</div>'
      +(String(pl.repository||'').startsWith('https://')
        ?'<a href="'+esc(pl.repository)+'" target="_blank" rel="noopener">Instructions and source</a>':'')
      +(pl.key_required?'<div class="help">Requires an account or key. Check the instructions before installing.</div>':'')
      +(pl.broken?'<div class="help">'+esc(pl.problem||'The plugin files could not be loaded.')+'</div>':'')
      +'<div class="foot">'+action
      +(net?'<span class="net">reaches '+esc(net)+'</span>':'')+'</div>'
      +authForm+cmForm+mdForm+apForm+'</div>';
  };

  const render=d=>{
  if(!current()||!showingCatalogue)return;
  const confined=hs.sandboxed===true;
  const sandboxNote=hs.available===false ? '' :
    (confined
      ? '<div class="panel-note" style="border-left:3px solid var(--ok)">'
        +'<b>Plugins run confined.</b> Each runs as its own subprocess with no '
        +'library token and no sockets of its own &mdash; it can only reach the '
        +'hosts it declared. It can still read files ROMarr can.</div>'
      : '<div class="panel-note panel-warn"><b>Plugins run with no '
        +'confinement.</b> '+esc(hs.sandbox_detail||'')+' A plugin you install '
        +'can reach any host and read any file ROMarr can.</div>');
    const acq=hs.acquisition||'';
    const browserSources=hs.browser_search_plugins||[];
    const interactiveSources=(hs.searchable_plugins||[]).filter(slug=>!browserSources.includes(slug));
    const browserNote=hs.available!==false && browserSources.length
      ?'<div class="panel-note"><b>Browser-assisted search.</b> Enabled sources: '+esc(browserSources.join(', '))
        +'. Open the plugin below and use Try it. Sign in to the source in the same browser to continue.</div>'
      :'';
    const acqNote=hs.available===false
      ?'<div class="panel-note panel-warn"><b>ROM Hub is not available in this install.</b> '
        +'<a href="https://github.com/BlizzHacker/romarr/blob/main/docs/PLUGINS.md" target="_blank" rel="noopener">See the installation guide</a>.</div>'
      :acq==='ready' && interactiveSources.length
        ?'<div class="panel-note" style="border-left:3px solid var(--ok)"><b>Ready for search.</b> Enabled sources: '
          +esc(interactiveSources.join(', '))+'. Choose Interactive Search to try one.</div>'
        :acq==='selective'
          ?'<div class="panel-note"><b>MiNERVA is ready for search.</b> Exact files go to your torrent client. '
            +'Set up ROM Hub downloads to use sources that fetch files directly.</div>'
        :browserSources.length && !interactiveSources.length ? ''
        :'<div class="panel-note"><b>Finish connecting a source.</b> '
          +(interactiveSources.length
            ?'Your sources are enabled. Use Set up ROM Hub downloads above to choose where downloads are saved.'
            :'Install and enable a search source below, then use Set up ROM Hub downloads to choose a download folder.')
          +'</div>';

    const solverNote=hs.available===false ? '' :
      (hs.flaresolverr_configured
        ? '<div class="panel-note" style="border-left:3px solid var(--ok)"><b>FlareSolverr configured.</b> Cloudflare-challenged sources (GameFAQs, ModDB, CurseForge web) can fall back automatically through your host solver. Configure in <a href="#general">Settings &rarr; General</a>.</div>'
        : '<div class="panel-note"><b>Optional FlareSolverr support:</b> Set a FlareSolverr URL in <a href="#general">Settings &rarr; General</a> to unlock Cloudflare-protected sources like GameFAQs and ModDB alongside open APIs (StrategyWiki, Modrinth, Thunderstore, GameBanana, Nexus Mods, GitHub, YouTube).</div>');

    const items=d.items||[];
    const facets=(d.facets&&d.facets.capabilities)||[];
    const chips=facets.map(([name,n])=>
      '<span class="chip'+(cap===name?' on':'')+'" data-cap="'+esc(name)+'">'
      +esc(name)+'<span class="n">'+n+'</span></span>').join('');
    const quickFilters=[['guides','Guides & FAQs'],['tutorials','Video Tutorials'],['mods','Mods & Addons'],['bots','Bots & Tools'],['github','Open-Source Repos']].map(([kw,label])=>
      '<button type="button" class="chip'+(q===kw?' on':'')+'" data-quick="'+esc(kw)+'" aria-pressed="'+(q===kw?'true':'false')+'">'+esc(label)+'</button>').join('');
    const starters=[
      ['archive-org','Internet Archive','Classic ROM & disc sets'],
      ['homebrew','Homebrew','Open-source console homebrew'],
      ['libretro-thumbnails','Libretro Thumbnails','Box art & screenshots'],
      ['modrinth','Modrinth','Zero-key mods & modpacks'],
      ['strategywiki','StrategyWiki','Open community walkthroughs'],
      ['demozoo','Demozoo','Retro demoscene releases']
    ];
    const visibleStarters=starters.filter(([slug])=>
      items.some(x=>x.slug===slug)||(hs.searchable_plugins||[]).includes(slug)
    );
    const starterBar=visibleStarters.length?'<div style="margin-top:10px;padding-top:10px;border-top:1px solid var(--line-soft)">'
      +'<div class="row" style="justify-content:space-between;align-items:center;margin-bottom:6px">'
      +'<span style="font-size:11.5px;font-weight:600;color:var(--fg-2)">Recommended Zero-Key Starter Sources</span>'
      +'<span class="dim" style="font-size:11px">One-click install, no API key needed</span></div>'
      +'<div class="row" style="flex-wrap:wrap;gap:6px">'
      +visibleStarters.map(([slug,label,hint])=>{
        const found=items.find(x=>x.slug===slug);
        const isInst=found?found.installed:(hs.searchable_plugins||[]).includes(slug);
        const isEn=found?found.enabled:(hs.searchable_plugins||[]).includes(slug);
        return '<div class="proof-pill'+(isInst&&isEn?' ok':'')+'" title="'+esc(hint)+'" style="padding:4px 8px">'
          +'<span style="font-size:12px"><b>'+esc(label)+'</b></span>'
          +(found?.broken?repairAction(found):isInst
            ?'<span class="pill imported" style="font-size:10.5px;padding:1px 7px">'+(isEn?'Ready':'Installed')+'</span>'
              +'<button type="button" class="mini" data-open="'+esc(slug)+'" style="margin-left:2px;padding:2px 8px">Open</button>'
            :'<button type="button" class="mini accent" data-act="install" data-slug="'+esc(slug)+'" style="margin-left:2px;padding:2px 8px">Install</button>')
          +'</div>';
      }).join('')+'</div></div>':'';

    const bot=hs.discord_bot;
    const botCard=bot?'<div class="panel"><b>Discord bot</b>'
      +'<div class="help" role="status" style="margin:4px 0 6px">'+esc(bot.detail)+'</div>'
      +'<div class="dim" style="font-size:12px;margin-bottom:8px">Search library, submit Wishlist requests and check progress with <code>/romarr</code>.'
      +(bot.ai?' AI chat enabled.':'')
      +(bot.webhook&&bot.webhook.state!=='disabled'?' Webhook: '+esc(bot.webhook.detail)+'.':'')+'</div>'
      +'<a class="mini" href="https://github.com/BlizzHacker/romarr/blob/main/docs/DISCORD.md" target="_blank" rel="noopener">Discord setup</a></div>':'';

    p.innerHTML='<div class="card">'
      +'<div class="row" style="justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:6px">'
      +'<div><h3 style="margin:0">ROM Hub &mdash; Plugins &amp; Sources</h3>'
      +'<p class="help" style="margin:4px 0 0">Install game, mod, guide, and community plugins. ROMarr verifies and imports into your library.</p></div>'
      +'<div class="row" style="gap:8px;flex-wrap:wrap">'
      +'<button class="btn" id="hub-connect">Set up downloads</button>'
      +'<button class="btn ghost" id="hub-search">Interactive Search</button>'
      +'<a class="btn ghost" href="https://github.com/BlizzHacker/rom-hub" target="_blank" rel="noopener">Docs</a>'
      +'</div></div>'
      +starterBar+'</div>'
      +acqNote+browserNote
      +'<div class="card"><div class="row" style="justify-content:space-between;align-items:center;margin-bottom:10px">'
      +'<h3 style="margin:0">Plugin Catalog <span class="pill" style="margin-left:6px">'+items.length+' of '+(d.total||0)+'</span></h3>'
      +'</div>'
      +pluginSources(d)
      +(d.runtime===false?'<div class="panel-note" role="status">'+esc(d.notice||'This build cannot run ROM Hub plugins.')+'</div>':'')
      +'<div class="cat-bar">'
      +'<input id="pq" placeholder="Search plugins by name, author or description…" value="'+esc(q)+'">'
      +'<span class="chip'+(inst==='1'?' on':'')+'" data-inst="1">Installed</span>'
      +'<span class="chip'+(inst==='0'?' on':'')+'" data-inst="0">Available</span>'
      +chips+'</div>'
      +'<div class="cat-bar" style="margin-top:6px"><span class="help" style="margin:0 6px 0 0">Explore:</span>'+quickFilters+'</div>'
      +(d.error?'<div class="panel-note panel-warn">'+esc(d.error)+'</div>':'')
      +(actionError?'<div class="panel-note panel-warn">'+esc(actionError)+'</div>':'')
      +'<div class="cat-scroll">'
      +(items.length?'<div class="pgrid">'+items.map(card).join('')+'</div>'
        :'<div class="empty-cat"><b>Nothing matches</b>'
         +'Try a different search, or add your own plugin below.</div>')
      +'</div></div>'

      +'<details class="disclosure"><summary>Ecosystem, qBittorrent Plugin, Cartridge Player, Yarr.It &amp; Discord Bot</summary>'
      +'<div class="panels" style="margin-top:8px">'
      +'<div class="panel"><b>Standalone qBittorrent Plugin</b>'
      +'<div class="dim" style="font-size:12px;margin:4px 0 8px">If a full ROMarr server feels like a bit much, you’re always welcome to use our standalone search &amp; organizer plugin directly inside qBittorrent — no ROMarr server required.</div>'
      +'<div class="row" style="gap:6px">'
      +'<a class="mini" href="https://github.com/BlizzHacker/romarr-qbittorrent-plugin" target="_blank" rel="noopener noreferrer">View Plugin ↗</a>'
      +'<button class="mini" type="button" id="hub-copy-qbit-plugin">Copy Search Plugin URL</button></div></div>'
      +'<div class="panel"><b>Cartridge Player</b>'
      +'<div class="dim" style="font-size:12px;margin:4px 0 8px">Install and launch Cartridge on a Windows host, or use browser/streaming routes in Library &amp; Devices.</div>'
      +'<div class="row" style="gap:6px">'+(hs.cartridge?.can_auto_install&&!hs.cartridge?.installed
        ?'<button class="mini accent" type="button" id="hub-install-cartridge">Install Cartridge</button>' : '')
      +'<a class="mini" href="#emulators">Emulator Hub</a>'
      +'<a class="mini" href="#portal">Library &amp; Devices</a></div>'
      +'<p class="help" id="hub-cartridge-result" role="status" style="margin:6px 0 0"></p></div>'
      +'<div class="panel"><b>Yarr.It Game Site</b>'
      +'<div class="dim" style="font-size:12px;margin:4px 0 8px">Self-host a Vimm’s Lair–style game portal backed by ROMarr. Keep ROMarr admin on a private network.</div>'
      +'<div class="row" style="gap:6px">'
      +'<a class="mini" href="https://github.com/BlizzHacker/yarr-it/blob/feat/universal-source-layer/stream/SELFHOSTING.md#install-it-linux-or-macos" target="_blank" rel="noopener noreferrer">Install Yarr.It ↗</a>'
      +'<a class="mini" href="https://github.com/BlizzHacker/yarr-it/blob/feat/universal-source-layer/stream/SELFHOSTING.md#publish-a-game-site-with-romarr" target="_blank" rel="noopener noreferrer">Connect ROMarr ↗</a>'
      +'<a class="mini" href="https://yarrit.com/games.html" target="_blank" rel="noopener noreferrer">Live Catalog ↗</a></div></div>'
      +'<div class="panel"><b>From finding a game to playing it</b>'
      +'<div class="dim" style="font-size:12px;margin:4px 0 8px">ROM Hub adds sources. ROMarr handles requests, verification, and imports. Cartridge &amp; RomM play your library.</div>'
      +'<div class="row" style="gap:6px">'
      +'<a class="mini" href="https://github.com/BlizzHacker/rom-hub/tree/master/catalog" target="_blank" rel="noopener noreferrer">ROM Hub Catalog</a>'
      +'<a class="mini" href="https://github.com/BlizzHacker/romarr/releases" target="_blank" rel="noopener noreferrer">ROMarr Releases</a>'
      +'<a class="mini" href="https://github.com/BlizzHacker/romarr/releases/tag/v1.8.0" target="_blank" rel="noopener noreferrer">Cartridge Windows</a></div></div>'
      +botCard+'</div></details>'

      +'<details class="adv"><summary>Advanced: Power tools, custom repositories &amp; sandbox status (Igir 1G1R, eXo2romm, custom git plugins)</summary>'
      +sandboxNote+solverNote
      +'<div class="card"><h3>Igir v5.8.1 — 1G1R Front-End & RomM Sorter</h3>'
      +'<p class="help">Run Igir v5.8.1 directly against your staging and DAT folders using ROMarr\'s 1G1R region priority and native <code>{romm}</code> folder tokens.</p>'
      +'<div class="panels" style="margin-top:8px">'
      +'<div class="field"><label>Input Folder (--input)</label><input id="igir-in" value="/downloads/rom-hub"></div>'
      +'<div class="field"><label>Output Template (--output)</label><input id="igir-out" value="/library/roms/{romm}"></div>'
      +'<div class="field"><label>DAT Directory (--dat)</label><input id="igir-dat" value="/config/dats"></div>'
      +'<div class="field"><label>1G1R Region Priority (--prefer-region)</label><input id="igir-reg" value="USA,WORLD,EUR,JPN"></div>'
      +'<div class="field"><label>Preferred Languages (--prefer-language)</label><input id="igir-lang" value="EN"></div>'
      +'<div class="field"><label for="igir-rev">Revision Preference (--prefer-revision)</label>'
      +'<select id="igir-rev"><option value="newer" selected>Newest revision (recommended)</option><option value="older">Oldest revision</option><option value="">No preference (DAT order)</option></select></div>'
      +'</div>'
      +'<div class="row" style="margin-top:6px;gap:14px;flex-wrap:wrap">'
      +'<label class="check"><input type="checkbox" id="igir-strict"><span>Strict: only these regions (--filter-region); languages are ranked, not filtered, so regional tags like En-US are kept</span></label>'
      +'<label class="check"><input type="checkbox" id="igir-retail" checked><span>Prefer retail releases (--prefer-retail)</span></label>'
      +'<label class="check"><input type="checkbox" id="igir-clean"><span>Exclude unlicensed &amp; BIOS (--no-unlicensed --no-bios)</span></label>'
      +'<label class="check"><input type="checkbox" id="igir-link"><span>Hardlink instead of copy (unarchived files only; archives fall back to copy + extract)</span></label>'
      +'</div>'
      +'<div class="row" style="margin-top:8px">'
      +'<button class="btn" id="igir-dry">Dry-run preview (test + report)</button>'
      +'<button class="btn ghost" id="igir-run">Run 1G1R sort</button>'
      +'<button class="btn ghost" id="igir-portal">Library & Devices</button>'
      +'<button class="btn ghost" id="igir-eco">RomM Ecosystem & Console Feeds</button>'
      +'<a class="btn ghost" href="https://github.com/emmercm/igir/releases/tag/v5.8.1" target="_blank" rel="noopener">Igir v5.8.1 Docs</a>'
      +'</div>'
      +'<div id="igir-msg"></div></div>'

      +'<div class="card"><h3>eXo2romm — eXoDOS to RomM Standalone Repackager</h3>'
      +'<p class="help">Repackage eXoDOS game <code>.zip</code> archives so each game launches standalone inside RomM. '
      +'Credits <a href="https://github.com/derkommutator/eXo2romm" target="_blank" rel="noopener">derkommutator/eXo2romm</a> (Unlicense) '
      +'&mdash; this plugin was inspired to assist with more users having this.</p>'
      +'<div class="panels" style="margin-top:8px">'
      +'<div class="field"><label for="exo-in">Input Zip(s) or Folder</label><input id="exo-in" placeholder="/data/eXoDOS/roms or /data/eXoDOS/Abaron (1995).zip"></div>'
      +'<div class="field"><label for="exo-dos">eXoDOS !dos Template Directory (DOS_DIR)</label><input id="exo-dos" value="/data/eXoDOS/Content/eXo/eXoDOS/!dos"></div>'
      +'<div class="field"><label for="exo-out">RomM DOS Output Directory (OUTPUT_DIR)</label><input id="exo-out" value="/var/lib/romm/library/roms/dos"></div>'
      +'<div class="field"><label for="exo-log">Error Log (optional override)</label><input id="exo-log" placeholder="Default: <OUTPUT_DIR>/eXo2romm-errors.log"></div>'
      +'</div>'
      +'<label class="check" for="exo-overwrite" style="margin-top:4px"><input type="checkbox" id="exo-overwrite"><span>Overwrite existing output zips (unchecked preserves resume-safe skipping)</span></label>'
      +'<div class="row" style="margin-top:8px">'
      +'<button class="btn" id="exo-dry">Preview / Dry-Run (check dosbox.conf)</button>'
      +'<button class="btn ghost" id="exo-run">Repackage eXoDOS ZIPs</button>'
      +'<a class="btn ghost" href="https://github.com/derkommutator/eXo2romm" target="_blank" rel="noopener">Upstream: derkommutator/eXo2romm</a>'
      +'<a class="btn ghost" href="https://git.romarr.app/romarr/rom-hub-exo2romm" target="_blank" rel="noopener">ROM Hub Plugin Repo</a>'
      +'</div>'
      +'<div id="exo-msg"></div></div>'
      +'<div class="panels">'
      +'<div class="card"><h3>Add your own</h3>'
      +'<p class="help">Install a plugin straight from its repository — yours, '
      +'or somebody else\'s that is not in the catalogue yet.</p>'
      +'<div class="field"><label>Repository URL</label>'
      +'<input id="ownurl" placeholder="https://github.com/you/rom-hub-your-plugin"></div>'
      +'<button class="mini accent" id="ownadd">Check and install</button>'
      +'<div id="ownmsg"></div>'
      +'<div class="panel-note">A plugin is code ROMarr runs. Only https, and only '
      +'from a forge where you can read the source first — the check tells you which '
      +'hosts are allowed.</div></div>'

      +'<div class="card"><h3>Submit to be featured</h3>'
      +'<p class="help">Propose your plugin for the shared catalogue so everyone '
      +'can find it.</p>'
      +'<div class="field"><label>Slug</label><input id="sslug" placeholder="your-plugin"></div>'
      +'<div class="field"><label>Name</label><input id="sname" placeholder="Your Plugin"></div>'
      +'<div class="field"><label>Repository</label><input id="srepo" placeholder="https://github.com/you/your-plugin"></div>'
      +'<div class="field"><label>Capabilities</label><input id="scaps" placeholder="search, importer"></div>'
      +'<div class="field"><label>Description</label><textarea id="sdesc" '
      +'placeholder="What it does, and what somebody is trusting when they run it."></textarea></div>'
      +'<button class="mini accent" id="ssubmit">Prepare submission</button>'
      +'<div id="smsg"></div>'
      +'<div class="panel-note">ROMarr does not post this for you. It prepares the '
      +'entry and hands you a link to review and submit yourself.</div></div>'
      +'</div></details>';

    $('#hub-connect').onclick=()=>editItem('downloadclient',{type:'hub'},()=>RENDER.hub());
    $('#hub-search').onclick=()=>go('search');
    const copyQbit=$('#hub-copy-qbit-plugin');
    if(copyQbit)copyQbit.onclick=async()=>{
      const url='https://raw.githubusercontent.com/BlizzHacker/romarr-qbittorrent-plugin/main/romarr_games.py';
      try{await navigator.clipboard.writeText(url);if(!current()||!copyQbit.isConnected)return;toast('Copied qBittorrent search plugin URL — paste in qBittorrent → Search plugins → Web link');}
      catch(_){if(!current()||!copyQbit.isConnected)return;window.prompt('Copy qBittorrent search plugin URL:',url);}
    };
    const cartridge=$('#hub-install-cartridge');
    if(cartridge)cartridge.onclick=async()=>{
      cartridge.disabled=true;
      const status=$('#hub-cartridge-result');
      status.textContent='Downloading and verifying Cartridge…';
      const result=await j('/api/v1/cartridge/install',{method:'POST',
        headers:{'Content-Type':'application/json'},body:'{}'}).catch(()=>({error:'Installation could not finish.'}));
      if(!current()||!cartridge.isConnected)return;
      status.textContent=result.ok?'Cartridge is ready. Open Emulator Hub to launch it.':
        (result.error||'Cartridge could not be installed.');
      cartridge.disabled=Boolean(result.ok);
    };
    if($('#igir-portal')) $('#igir-portal').onclick=()=>go('portal');
    if($('#igir-eco')) $('#igir-eco').onclick=()=>go('ecosystem');
    const igirPageVer=typeof pageVersion==='number'?pageVersion:0;
    fetch('/api/v1/hub/igir').then(r=>r.json()).then(st=>{
      if(activePage!=='hub'||(typeof pageVersion==='number'&&pageVersion!==igirPageVer))return;
      const prof=st&&st.default_profile;
      if(!prof||!$('#igir-reg'))return;
      if(Array.isArray(prof.prefer_regions)&&prof.prefer_regions.length)$('#igir-reg').value=prof.prefer_regions.join(',');
      if(Array.isArray(prof.prefer_languages))$('#igir-lang').value=prof.prefer_languages.join(',');
      if(Array.isArray(prof.dat_dirs)&&prof.dat_dirs[0])$('#igir-dat').value=prof.dat_dirs[0];
      if($('#igir-strict'))$('#igir-strict').checked=Boolean(prof.strict_regions||prof.strict_languages);
      if($('#igir-retail'))$('#igir-retail').checked=prof.prefer_retail!==false;
      if($('#igir-rev')&&typeof prof.prefer_revision==='string')$('#igir-rev').value=prof.prefer_revision;
      if($('#igir-link'))$('#igir-link').checked=Boolean(prof.prefer_hardlinks);
    }).catch(()=>{});
    const runIgirJob=async(dryRun)=>{
      const box=$('#igir-msg');
      box.textContent=dryRun?'Running Igir dry-run preview (test + report)…':'Running Igir 1G1R sort…';
      const regs=$('#igir-reg').value.split(',').map(s=>s.trim()).filter(Boolean);
      const langs=$('#igir-lang')?$('#igir-lang').value.split(',').map(s=>s.trim()).filter(Boolean):[];
      const strict=Boolean($('#igir-strict')&&$('#igir-strict').checked);
      const retail=$('#igir-retail')?Boolean($('#igir-retail').checked):true;
      const rev=$('#igir-rev')?String($('#igir-rev').value||''):'newer';
      const clean=Boolean($('#igir-clean')&&$('#igir-clean').checked);
      const link=Boolean($('#igir-link')&&$('#igir-link').checked);
      const payload={
        input_dirs:[$('#igir-in').value.trim()],
        output_dir:$('#igir-out').value.trim(),
        dat_dirs:[$('#igir-dat').value.trim()],
        prefer_regions:regs,
        prefer_languages:langs,
        prefer_revision:rev,
        prefer_retail:retail,
        strict_regions:strict,
        strict_languages:strict&&langs.length>0,
        no_unlicensed:clean,
        no_bios:clean,
        prefer_hardlinks:link,
        single_1g1r:true,
        prefer_verified:true,
        prefer_good:true,
        dry_run:dryRun,
        preview_only:false
      };
      try{
        const r=await fetch('/api/v1/hub/igir',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
        const res=await r.json();
        let repHtml='';
        if(res.report){
          const c=res.report.counts||{};
          const miss=res.report.missing||[];
          const un=res.report.unused||[];
          const summary='FOUND '+(c.FOUND||0)+' · MISSING '+(c.MISSING||miss.length)+' · UNUSED '+(c.UNUSED||un.length);
          if(miss.length||un.length){
            repHtml='<details class="disclosure" style="margin-top:8px"><summary>Report details: '+summary+'</summary>'
              +(miss.length?'<div style="margin-top:6px"><b>Missing DAT picks ('+miss.length+(c.MISSING>miss.length?' of '+c.MISSING:'')+'):</b><ul style="margin:4px 0 8px 18px;font-size:12px">'
                +miss.map(m=>'<li>'+esc(m.game||m.rom)+'</li>').join('')+'</ul></div>':'')
              +(un.length?'<div style="margin-top:6px"><b>Unused input files ('+un.length+(c.UNUSED>un.length?' of '+c.UNUSED:'')+'):</b><ul style="margin:4px 0 0 18px;font-size:12px">'
                +un.map(u=>'<li><code>'+esc(u.file)+'</code></li>').join('')+'</ul></div>':'')
              +'</details>';
          }else{
            repHtml='<div class="dim" style="margin-top:6px;font-size:12px">Report: '+summary+'</div>';
          }
        }
        box.innerHTML=(res.warning?'<div class="panel-note panel-warn" style="margin-bottom:6px">'+esc(res.warning)+'</div>':'')
          +'<div class="panel-note'+(res.ok?'':' panel-warn')+'"><b>Command:</b> <code>'+esc(res.command||'')+'</code><br>'
          +esc(res.out||res.error||res.err||'Done.')+repHtml+'</div>';
      }catch(e){
        box.innerHTML='<div class="panel-note panel-warn">Could not reach /api/v1/hub/igir</div>';
      }
    };
    if($('#igir-dry')) $('#igir-dry').onclick=()=>runIgirJob(true);
    if($('#igir-run')) $('#igir-run').onclick=()=>runIgirJob(false);
    const runExoJob=async(dry)=>{
      const box=$('#exo-msg');
      if(!box) return;
      const runVer=typeof pageVersion==='number'?pageVersion:0;
      const seq=++exoJobSeq;
      const inputs=($('#exo-in').value||'').split(/[\r\n]+/).map(s=>s.trim()).filter(Boolean);
      if(!inputs.length){
        box.innerHTML='<div class="panel-note panel-warn">Enter at least one eXoDOS .zip path or folder above.</div>';
        return;
      }
      box.innerHTML='<div class="panel-note">Running eXo2romm '+(dry?'preview':'repackaging')+'…</div>';
      const payload={
        input_paths:inputs,
        dos_dir:($('#exo-dos').value||'').trim(),
        output_dir:($('#exo-out').value||'').trim(),
        error_log:($('#exo-log').value||'').trim(),
        dry_run:dry,
        overwrite:Boolean($('#exo-overwrite')&&$('#exo-overwrite').checked)
      };
      try{
        const r=await fetch('/api/v1/hub/exo2romm',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
        const res=await r.json();
        if((typeof activePage!=='undefined'&&activePage!=='hub')||(typeof pageVersion==='number'&&pageVersion!==runVer)||seq!==exoJobSeq) return;
        const targetBox=$('#exo-msg');
        if(!targetBox) return;
        const rows=(res.results||[]).slice(0,25).map(item=>
          '<div style="margin-top:4px;font-size:12px"><code>'+esc(item.status||'')+'</code> '+esc(item.detail||'')
          +(item.preview_conf?'<pre style="margin:6px 0 0;padding:8px;background:var(--bg);border:1px solid var(--line);overflow:auto">'+esc(item.preview_conf)+'</pre>':'')
          +'</div>'
        ).join('');
        const extra=(res.results||[]).length>25?'<div class="help" style="margin-top:6px">Showing first 25 of '+res.results.length+' archive(s).</div>':'';
        if(!r.ok||!res.ok){
          targetBox.innerHTML='<div class="panel-note panel-warn"><b>'+esc(res.error||res.summary||'eXo2romm failed.')+'</b>'+rows+extra+'</div>';
          return;
        }
        targetBox.innerHTML='<div class="panel-note'+(res.clean===false?' panel-warn':'')+'"><b>'+esc(res.summary||'Done')+'</b>'
          +(res.credit?'<br><span class="help" style="margin:0">'+esc(res.credit)+'</span>':'')
          +(res.error_log?'<br><span class="help" style="margin:0">Error log: <code>'+esc(res.error_log)+'</code></span>':'')
          +rows+extra+'</div>';
      }catch(e){
        if((typeof activePage!=='undefined'&&activePage!=='hub')||(typeof pageVersion==='number'&&pageVersion!==runVer)||seq!==exoJobSeq) return;
        const targetBox=$('#exo-msg');
        if(targetBox) targetBox.innerHTML='<div class="panel-note panel-warn">Could not reach /api/v1/hub/exo2romm</div>';
      }
    };
    if($('#exo-dry')) $('#exo-dry').onclick=()=>runExoJob(true);
    if($('#exo-run')) $('#exo-run').onclick=()=>runExoJob(false);
    const qi=$('#pq');
    let t=null, hubLoadSeq=0;
    const isCurrentHub=ver=>showingCatalogue&&(typeof activePage==='undefined'||activePage==='hub')&&(typeof pageVersion!=='number'||pageVersion===ver);
    const reloadAndRender=async(afterRender)=>{
      const seq=++hubLoadSeq;
      const loadVer=typeof pageVersion==='number'?pageVersion:0;
      const data=await load();
      if(!isCurrentHub(loadVer)||seq!==hubLoadSeq) return;
      render(data);
      if(afterRender) afterRender();
    };
    qi.oninput=()=>{clearTimeout(t);t=setTimeout(()=>{
      q=qi.value.trim();
      const at=qi.selectionStart;
      reloadAndRender(()=>{const n=$('#pq'); if(n){n.focus(); n.setSelectionRange(at,at);}});
    },220);};

    p.querySelectorAll('.chip[data-cap]').forEach(c=>c.onclick=()=>{
      clearTimeout(t);
      q = qi.value.trim();
      cap = cap===c.dataset.cap ? '' : c.dataset.cap; reloadAndRender();});
    p.querySelectorAll('.chip[data-inst]').forEach(c=>c.onclick=()=>{
      clearTimeout(t);
      q = qi.value.trim();
      inst = inst===c.dataset.inst ? '' : c.dataset.inst; reloadAndRender();});
    p.querySelectorAll('.chip[data-quick]').forEach(c=>c.onclick=()=>{
      clearTimeout(t);
      q = q===c.dataset.quick ? '' : c.dataset.quick; reloadAndRender();});

    const iaForm=$('#ia-auth-form');
    const iaClear=$('#ia-auth-clear');
    const iaBtn=iaForm?iaForm.querySelector('button[type="submit"]'):null;
    const setIaBusy=busy=>{if(iaBtn)iaBtn.disabled=busy;if(iaClear)iaClear.disabled=busy;};
    const submitIaAuth=async(payload,fallbackError,okToast)=>{
      const opVer=typeof pageVersion==='number'?pageVersion:0;
      setIaBusy(true);
      try{
        try{
          const response=await fetch('/api/v1/hub/archive-org/auth',{
            method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify(payload)});
          const result=await response.json();
          if(!isCurrentHub(opVer)) return;
          actionError=result.ok?'':(result.error||fallbackError);
          if(result.ok)toast(okToast);
        }catch(e){
          if(!isCurrentHub(opVer)) return;
          actionError=fallbackError;
        }
        const nextHs=await j('/api/v1/hub/status').catch(()=>hs);
        if(!isCurrentHub(opVer)) return;
        hs=nextHs;
        const nextData=await load();
        if(!isCurrentHub(opVer)) return;
        render(nextData);
      }finally{
        if(isCurrentHub(opVer)) setIaBusy(false);
      }
    };
    if(iaForm) iaForm.onsubmit=async e=>{
      e.preventDefault();
      const email=$('#ia-email').value.trim(), password=$('#ia-password').value;
      if(!email||!password)return;
      await submitIaAuth({email,password},'Could not save Archive.org login','Archive.org credentials saved');
    };
    if(iaClear) iaClear.onclick=async()=>{
      await submitIaAuth({clear:true},'Could not clear Archive.org login','Archive.org credentials cleared');
    };

    // Saves a plugin settings card (Compressatorium, Mister Download Manager)
    // and re-renders the Hub with what the server now holds.
    const pluginSaver=(form,clearBtn,endpoint,failure)=>async(payload,okToast)=>{
      const opVer=typeof pageVersion==='number'?pageVersion:0;
      // A filter can re-render the Hub while Save is pending; then this form
      // is gone and a newer one may hold unsaved input, so leave it alone.
      const formCurrent=()=>isCurrentHub(opVer)&&!!form&&form.isConnected;
      const btn=form?form.querySelector('button[type="submit"]'):null;
      // The fields stay locked until the save and refresh finish, so nothing
      // typed meanwhile is lost to the re-render.
      const fields=form?[...form.querySelectorAll('input,select')]:[];
      fields.forEach(f=>f.disabled=true);
      if(btn)btn.disabled=true; if(clearBtn)clearBtn.disabled=true;
      try{
        try{
          const response=await fetch(endpoint,{
            method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify(payload)});
          const result=await response.json();
          if(!formCurrent()) return;
          actionError=result.ok?'':(result.error||failure);
          if(result.ok)toast(okToast);
        }catch(e){
          if(!formCurrent()) return;
          actionError=failure;
        }
        const nextHs=await j('/api/v1/hub/status').catch(()=>hs);
        if(!formCurrent()) return;
        hs=nextHs;
        const nextData=await load();
        if(!formCurrent()) return;
        render(nextData);
      }finally{
        if(isCurrentHub(opVer)){fields.forEach(f=>f.disabled=false); if(btn)btn.disabled=false; if(clearBtn)clearBtn.disabled=false;}
      }
    };
    const cmF=$('#cm-form');
    const cmClear=$('#cm-clear');
    const submitCm=pluginSaver(cmF,cmClear,'/api/v1/hub/compressatorium',
      'Could not save the Compressatorium settings');
    if(cmF) cmF.onsubmit=async e=>{
      e.preventDefault();
      // Send the address only when it was edited: a key-only save must not
      // clear a saved URL the card is not showing. Emptying the field still
      // clears it.
      const urlField=$('#cm-url');
      const payload={};
      if(urlField&&urlField.value.trim()!==urlField.defaultValue.trim())payload.url=urlField.value.trim();
      const key=$('#cm-key').value;
      if(key)payload.api_key=key;
      await submitCm(payload,'Compressatorium settings saved');
    };
    if(cmClear) cmClear.onclick=async()=>{
      await submitCm({clear_api_key:true},'Compressatorium API key cleared');
    };
    const fpF=$('#fp-form');
    if(fpF) fpF.onsubmit=async e=>{
      e.preventDefault();
      const out=$('#fp-out');
      out.innerHTML='<p class="help">Reading the folder...</p>';
      let d;
      try{
        d=await j('/api/v1/conversion/preview',{method:'POST',
          headers:{'content-type':'application/json'},
          body:JSON.stringify({directory:$('#fp-dir').value.trim(),
            platform:$('#fp-platform').value.trim(),player:$('#fp-player').value.trim()})});
      }catch(err){out.innerHTML='<p class="help">Could not read the folder.</p>';return;}
      if(d.error){out.innerHTML='<p class="help">'+esc(d.error)+'</p>';return;}
      const t=d.totals||{},sv=t.estimated_saving_bytes||[0,0];
      const rows=(d.items||[]).map(i=>'<tr><td>'+esc(i.source.split(/[\/]/).pop())+'</td><td>'
        +esc(i.status)+'</td><td>'+esc(i.format||'')+'</td><td>'
        +esc(i.reason||i.verification||'')+(i.code?' ['+esc(i.code)+']':'')+'</td></tr>').join('');
      const sets=(d.sets||[]).map(s=>'<li><b>'+esc(s.title)+'</b>: '
        +esc((s.problems||[]).join('; ')||'playlist ties the discs together')+'</li>').join('');
      out.innerHTML='<p class="help">'+esc(String(t.items||0))+' file(s). Estimated saving '
        +fmtBytes(sv[0])+' to '+fmtBytes(sv[1])+' ('+esc(t.estimate_basis||'')+').</p>'
        +(rows?'<table><thead><tr><th>File</th><th>Status</th><th>Format</th><th>Why / how it is checked</th></tr></thead><tbody>'
          +rows+'</tbody></table>':'<p class="help">Nothing there ROMarr can convert.</p>')
        +(sets?'<p class="help">Multi-disc sets</p><ul>'+sets+'</ul>':'');
    };
    const mdF=$('#md-form');
    const mdClear=$('#md-clear');
    const submitMd=pluginSaver(mdF,mdClear,'/api/v1/hub/mdm',
      'Could not save the Mister Download Manager settings');
    if(mdF) mdF.onsubmit=async e=>{
      e.preventDefault();
      const payload={mode:$('#md-mode').value,remote_url:$('#md-url').value.trim(),
        connections:$('#md-conns').value.trim(),category:$('#md-cat').value};
      // The token is sent only when typed: a blank field keeps the saved one.
      const token=$('#md-token').value;
      if(token)payload.api_token=token;
      await submitMd(payload,'Mister Download Manager settings saved');
    };
    if(mdClear) mdClear.onclick=async()=>{
      await submitMd({clear_api_token:true},'Mister Download Manager API token cleared');
    };

    const backToHub=async()=>{
      hs=await j('/api/v1/hub/status').catch(()=>hs);
      const data=await load();
      if(!current())return;
      showingCatalogue=true;
      render(data);
    };
    const openDashboard=slug=>{
      if(!current()||!showingCatalogue)return;
      showingCatalogue=false;
      hubLoadSeq++;
      clearTimeout(t);
      return pluginDashboard(slug,backToHub);
    };
    p.querySelectorAll('button[data-open]').forEach(b=>b.onclick=()=>openDashboard(b.dataset.open));
    const apF=$('#ap-form');
    if(apF) apF.onsubmit=async e=>{
      e.preventDefault();
      const opVer=typeof pageVersion==='number'?pageVersion:0;
      const live=()=>isCurrentHub(opVer)&&apF.isConnected;
      const btn=apF.querySelector('button[type="submit"]');
      const msg=$('#ap-msg');
      if(btn)btn.disabled=true;
      if(msg)msg.textContent='Sending\u2026';
      try{
        const response=await fetch('/api/v1/arcade-punks/grab',{
          method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({url:$('#ap-url').value.trim(),
            game:$('#ap-game').value.trim(),platform:$('#ap-platform').value.trim()})});
        const result=await response.json();
        if(!live()) return;
        if(result.ok){
          if(msg)msg.textContent='Sent to '+(result.client||'the download client')
            +(result.queued?'. It imports into '+(result.platform||'the library')+' when it finishes.'
                           :'. Download only: a whole build is not imported.');
          toast('Arcade Punks link sent');
          apF.reset();
        }else if(msg){
          msg.textContent=result.error||'Could not send the link';
        }
      }catch(e){
        if(live()&&msg)msg.textContent='Could not send the link';
      }finally{
        if(live()&&btn)btn.disabled=false;
      }
    };
    const apS=$('#ap-search');
    if(apS) apS.onsubmit=async e=>{
      e.preventDefault();
      const opVer=typeof pageVersion==='number'?pageVersion:0;
      const list=$('#ap-results');
      const q=$('#ap-q').value.trim();
      if(!list||!q)return;
      list.textContent='Searching\u2026';
      const found=await j('/api/v1/arcade-punks/search?q='+encodeURIComponent(q)).catch(()=>({items:[],error:'Search failed'}));
      if(!isCurrentHub(opVer)||!list.isConnected) return;
      list.textContent='';
      if(found.error&&!(found.items||[]).length){list.textContent=found.error;return;}
      if(!(found.items||[]).length){list.textContent='Nothing found.';return;}
      for(const item of found.items){
        const li=document.createElement('li');
        const a=document.createElement('a');
        a.textContent=item.title||'';
        if(String(item.url||'').startsWith('https://www.arcadepunks.com/')){a.href=item.url;a.target='_blank';a.rel='noopener';}
        li.appendChild(a);
        const pack=item.pack||{};
        const bits=[pack.kind,pack.frontend,pack.device,item.platform||pack.platform,
          pack.capacity_bytes?Math.round(pack.capacity_bytes/1e9)+' GB':''].filter(Boolean);
        if(bits.length){const span=document.createElement('span');span.textContent=' \u2014 '+bits.join(' \u00b7 ');li.appendChild(span);}
        list.appendChild(li);
      }
    };

    p.querySelectorAll('button[data-act]').forEach(b=>b.onclick=async()=>{
      const slug=b.dataset.slug, action=b.dataset.act;
      b.disabled=true; b.textContent='Working…'; actionError='';
      try{
        const r=await fetch('/api/v1/hub/plugin',{method:'POST',
          headers:{'Content-Type':'application/json'},
          body:JSON.stringify({slug,action})});
        let result={};
        try{result=await r.json();}catch(_){result={};}
        if(!r.ok||result.ok!==true){
          actionError=result.error||result.reason
            ||('Could not '+action+' '+slug+' (HTTP '+r.status+').');
        }
      }catch(e){
        actionError='Could not '+action+' '+slug+': '
          +(e&&e.message?e.message:'ROMarr did not answer.');
      }
      hs=await j('/api/v1/hub/status').catch(()=>hs);
      if(action==='repair'&&!actionError) toast('Plugin repaired.');
      if(action==='install'&&!actionError){
        toast('Installed. Here is what it does and how to set it up.');
        return openDashboard(slug);
      }
      render(await load());
    });

    $('#ownadd').onclick=async()=>{
      const button=$('#ownadd'), url=$('#ownurl').value.trim();
      if(!url){toast('Paste a plugin repository URL first.');return;}
      button.disabled=true; button.textContent='Installing...'; actionError='';
      try{
        const r=await fetch('/api/v1/hub/source/install',{method:'POST',
          headers:{'Content-Type':'application/json'},body:JSON.stringify({url})});
        const d=await r.json();
        if(!r.ok||!d.ok)actionError=d.error||d.reason||d.err||d.out||'The plugin could not be installed.';
        else toast('Plugin installed. Check its instructions for any account setup.');
      }catch(e){actionError='Could not reach ROMarr. Please try again.';}
      hs=await j('/api/v1/hub/status').catch(()=>hs);
      render(await load());
      if(actionError&&current()&&showingCatalogue)$('#ownurl').value=url;
    };

    $('#ssubmit').onclick=async()=>{
      const msg=$('#smsg');
      const r=await fetch('/api/v1/hub/submit',{method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({
          slug:$('#sslug').value.trim(), name:$('#sname').value.trim(),
          repository:$('#srepo').value.trim(),
          description:$('#sdesc').value.trim(),
          capabilities:$('#scaps').value.split(',').map(x=>x.trim()).filter(Boolean)})});
      const d=await r.json();
      if(d.problems){
        msg.innerHTML='<div class="panel-note panel-warn"><b>Fix these:</b><br>'
          +d.problems.map(esc).join('<br>')+'</div>';
      }else{
        msg.innerHTML='<div class="panel-note">Ready. '
          +'<a href="'+esc(d.submit_url)+'" target="_blank" rel="noopener">'
          +'Open the submission</a> to review and post it yourself.</div>';
      }
    };
  };

  render(await load());
};

let LIB={platform:'',genre:'',region:'',decade:'',origin:'',source:'',sort:'',
         offset:0,limit:120,filtersOpen:null};
// What each catalogue is called on screen. Spelled out rather than shown as
// the raw key, because "archive" and "flashpoint" mean nothing to somebody
// who did not set the indexers up, and "cloud" has to say plainly that
// ROMarr does not know where those came from.
const SOURCE_LABEL={
  local:'On disk here',
  archive:'Archive.org (streams)',
  flashpoint:'Flashpoint (streams)',
  cloud:'Catalogued, source unknown'};
const num=n=>(n===null||n===undefined)?'—':Number(n).toLocaleString();
/** Explain an in-progress library read without treating a partial shelf as empty. */
function libraryScanHelp(d){
  const scan=d.scan||{};
  if(!d.loading&&!d.partial&&!scan.running&&scan.stage!=='error')return '';
  const running=scan.running===true;
  const stage=scan.stage==='error'?'Library scan needs attention'
    :d.partial&&!running?'Library scan incomplete'
    :({counting:'Preparing the library scan',reading:'Reading the library',
       complete:'Library scan complete'}[scan.stage]||'Library scan status');
  const fallback=running?'ROMarr is reading the configured library. Loaded games remain available while the scan runs.'
    :d.partial?'The scan did not load the complete library. Review its status or error before retrying.'
    :'Waiting for the library status.';
  const read=Number.isFinite(Number(scan.read))?Math.max(0,Number(scan.read)):null;
  const elapsed=Number.isFinite(Number(scan.elapsed_seconds))?Math.max(0,Number(scan.elapsed_seconds)):null;
  const progress=[read===null?'':num(read)+' games read',elapsed===null?'':num(elapsed)+' s elapsed'].filter(Boolean).join(' · ');
  return `<div class="panel-note" role="status"><b>${esc(stage)}</b>
    ${scan.library?`<span> · ${esc(scan.library)}</span>`:''}
    <p>${esc(d.scan_message||d.message||fallback)}</p>
    ${progress?`<p class="help">${esc(progress)}</p>`:''}
    <p class="help">Large folders and network shares can take time. This view may contain only the games read so far.
    For mounts, permissions and scan errors, see the
    <a href="https://github.com/BlizzHacker/romarr/blob/main/docs/NAS-LIBRARIES.md" target="_blank" rel="noopener">NAS library guide</a>.</p></div>`;
}

RENDER.library=async()=>{
  const version=typeof pageVersion==='number'?pageVersion:null;
  const request=(RENDER._libraryRequest||0)+1;
  RENDER._libraryRequest=request;
  if(RENDER._libraryTimer){clearTimeout(RENDER._libraryTimer);RENDER._libraryTimer=null;}
  const current=()=>request===RENDER._libraryRequest
    &&(version===null||(pageVersion===version&&activePage==='library'));
  const p=$('#page');
  if(!p.querySelector('#lib-grid')) p.innerHTML='<div class="empty">Loading library…</div>';
  const q=($('#search').value||'').trim();
  const d=await j(`/api/v1/game?platform=${encodeURIComponent(LIB.platform)}`
    +`&q=${encodeURIComponent(q)}&offset=${LIB.offset}&limit=${LIB.limit}`
    +`&genre=${encodeURIComponent(LIB.genre)}`
    +`&region=${encodeURIComponent(LIB.region)}`
    +`&decade=${encodeURIComponent(LIB.decade)}`
    +`&origin=${encodeURIComponent(LIB.origin)}`
    +`&source=${encodeURIComponent(LIB.source)}`
    +`&sort=${encodeURIComponent(LIB.sort)}`)
    .catch(()=>({items:[],error:'unreachable'}));
  if(!current())return;
  if((d.scan&&d.scan.running)||(d.loading&&!d.error&&!(d.scan&&d.scan.stage==='error'))){
    RENDER._libraryTimer=setTimeout(()=>{
      RENDER._libraryTimer=null;
      if(current())return RENDER.library();
    },5000);
  }

  if(d.loading){
    // A partial network-library read is progress, not an empty collection.
    p.innerHTML=libraryScanHelp(d)
      +(d.error?'<p class="help" style="color:var(--warn)">Last attempt: '+esc(d.error)+'</p>':'');
    return;
  }

  const scanRunning=!!(d.scan&&d.scan.running);
  const items=d.items||[];
  const T=d.totals||{};
  // Every platform the library server holds, from the first second --
  // even ones the background walk has not reached. When a platform is only
  // partly cached the chip says so rather than under-reporting silently.
  //
  // The number on a chip is the platform's whole row count, and on its own
  // that was actively misleading: "Browser 94,415" sat beside "Nintendo DS
  // 8,112" looking like the same claim, when not one of those 94,415 is a
  // file on this disk. A chip whose contents are wholly or partly catalogued
  // now shows the split and says which is which on hover.
  const chips=(d.platforms||[]).filter((x,i)=>i<12||x.platform===LIB.platform).map(x=>{
    const part=x.cached!==undefined&&x.cached<x.count;
    const cat=x.catalogued||0, disk=x.on_disk||0;
    const mixed=cat>0;
    const tip=[part?`${x.cached} of ${x.count} loaded so far`:'',
               mixed?`${disk} on disk · ${cat} catalogued elsewhere`:'']
              .filter(Boolean).join(' — ');
    return `<button class="btn ${LIB.platform===x.platform?'':'ghost'}" data-plat="${esc(x.platform)}"
      style="padding:4px 10px;font-size:12px"
      title="${esc(tip)}">${esc(x.platform)}
      <span style="opacity:.7">${part?x.cached+'/'+x.count:x.count}</span>
      ${mixed?`<span style="opacity:.55;font-size:11px">(${disk}&nbsp;here)</span>`:''}</button>`;
  }).join('');
  const f=d.facets||{};
  const sel=(key,label,list,fmt)=>{
    if(!list||!list.length) return '';
    return `<select data-lf="${key}" aria-label="${esc(label)}" style="padding:4px 8px;font-size:12px">
      <option value="">${label}</option>
      ${list.map(x=>`<option value="${esc(x.value)}"${LIB[key]===x.value?' selected':''}
        >${esc(fmt?fmt(x.value):x.value)} (${x.count})</option>`).join('')}
    </select>`;
  };
  const coverage=f.identified&&d.grand_total
    ? Math.round(f.identified/d.grand_total*100) : 0;
  // The headline. Three numbers where there used to be one, because the one
  // was the other two added together and nothing said so: a shelf of 166,548
  // reads as a collection twice the size of the 72,120 files that are
  // actually here. The middle number is the interesting one -- it is what
  // would have to be fetched or streamed before anybody could play it.
  const srcRows=(f.sources||[]).filter(x=>x.value!=='local');
  const banner=`<div class="card" style="margin-bottom:12px">
    <div class="st">
      <div><b>${num(T.on_disk)}</b><span>On disk here</span></div>
      <div><b>${num(T.catalogued)}</b><span>Catalogued, streams</span></div>
      <div><b>${num(T.total)}</b><span>Total known</span></div>
    </div>
    ${srcRows.length?`<details class="library-count-explainer"><summary>About these counts</summary><p class="help" style="margin:8px 0 0">
      Catalogued entries by source:
      ${srcRows.map(x=>`<b>${num(x.count)}</b> ${esc(SOURCE_LABEL[x.value]||x.value)}`)
        .join(' · ')}. Source is read from the filename each indexer writes,
      so anything ROMarr cannot place stays “source unknown” rather than
      being filed under a guess.</p></details>`:''}
    ${T.counted_from==='cached rows'
      ?`<p class="help" style="margin:6px 0 0">Counted from the ${num(d.cached_total)}
        rows read so far — this library server does not report the split
        itself${scanRunning?', and the read is still running':d.partial?', with an incomplete scan':''}.</p>`
      :((T.total!==null&&T.total!==undefined&&d.cached_total<T.total)
        ?`<p class="help" style="margin:6px 0 0">${num(d.cached_total)} of those
          are loaded and browsable here${scanRunning?' — still reading':d.partial?' — scan incomplete':''}.</p>`:'')}
  </div>`;
  const filterCount=[LIB.genre,LIB.region,LIB.decade,LIB.origin,LIB.source,LIB.sort].filter(Boolean).length;
  const head=()=>{
    const filtersOpen=LIB.filtersOpen===null?(typeof matchMedia!=='function'||!matchMedia('(max-width:700px)').matches):LIB.filtersOpen;
    return libraryScanHelp(d)+banner+`<div class="library-platform-choice">${sel('platform','All platforms',(d.platforms||[]).map(x=>({value:x.platform,count:x.count})))}</div>
    <div class="row library-platforms" aria-label="Popular platforms" style="flex-wrap:wrap;gap:6px;margin-bottom:10px">
      <button class="btn ${LIB.platform?'ghost':''}" data-plat=""
        style="padding:4px 10px;font-size:12px">All
        <span style="opacity:.7">${d.grand_total}</span></button>${chips}</div>
    <details class="library-filters"${filtersOpen?' open':''}><summary>Filters and sort${filterCount?' · '+filterCount+' active':''}</summary>
    <div class="row library-filter-fields" style="flex-wrap:wrap;gap:6px;margin:8px 0 10px;align-items:center">
      ${sel('genre','Any genre',f.genres)}
      ${sel('region','Any region',f.regions)}
      ${sel('decade','Any decade',f.decades)}
      ${(f.origins||[]).length>1?sel('origin','On disk & catalogued',f.origins,
        v=>v==='local'?'On disk (plays now)':'Catalogued (needs fetching)'):''}
      ${(f.sources||[]).length>1?sel('source','Any source',f.sources,
        v=>SOURCE_LABEL[v]||v):''}
      <select data-lf="sort" style="padding:4px 8px;font-size:12px">
        <option value=""${LIB.sort?'':' selected'}>Platform, then name</option>
        <option value="name"${LIB.sort==='name'?' selected':''}>Name A–Z</option>
        <option value="rating"${LIB.sort==='rating'?' selected':''}>Top rated</option>
        <option value="year"${LIB.sort==='year'?' selected':''}>Newest first</option>
      </select>
      ${(LIB.genre||LIB.region||LIB.decade||LIB.origin||LIB.source||LIB.sort)
        ?'<button class="btn ghost" id="lf-clear" style="padding:4px 10px;font-size:12px">Clear filters</button>':''}
      ${(f.genres||[]).length?`<span class="help" style="margin:0;font-size:11.5px">
        genre/year known for ${f.identified} of ${d.grand_total} (${coverage}%) —
        run a metadata scan in your library server to raise it</span>`:''}
    </div></details>
    <p class="help" style="margin-bottom:10px">
      Showing ${d.total?LIB.offset+1:0}–${Math.min(LIB.offset+items.length,d.total)}
      of ${d.total}${LIB.platform?` on ${esc(LIB.platform)}`:''}${q?` matching “${esc(q)}”`:''}
      · ${d.grand_total} cached across ${(d.platforms||[]).length} platforms
      ${scanRunning?' · <b>still loading from the library server…</b>':d.partial?' · <b>scan incomplete — see the scan status above</b>':''}
      ${d.error?` · <span style="color:var(--warn)">last refresh: ${esc(d.error)}</span>`:''}
      ${d.scan&&d.scan.stage==='unchanged'?` · <span title="${esc(d.scan_message||'')}">up to date</span>`:''}
      ${scanRunning?'':' · <button class="btn ghost" id="lib-rescan" style="padding:2px 8px;font-size:12px" title="Read every library again now. ROMarr also re-reads automatically when it detects new or changed files.">Rescan</button>'}
      · <button class="btn ghost" id="lib-roulette" style="padding:2px 8px;font-size:12px" title="Spin Backlog Roulette to pick a random unplayed game from your library">Backlog Roulette</button></p>
      <div id="lib-roulette-box"></div>`;
  };

  if(!items.length){
    p.innerHTML=head()+`<div class="empty">
      ${q||LIB.platform?'No game matches that.':'No games returned by the library.'}</div>`;
    bindLibraryChips(p); return;
  }
  // The shelf: status, rating and notes set by the operator, overlaid on the
  // grid. One fetch for the whole page -- the metadata is tiny.
  const meta=await j('/api/v1/game/meta').catch(()=>({items:[]}));
  if(!current())return;
  const shelf={};
  (meta.items||[]).forEach(x=>{
    shelf[`${x.platform}/${(x.game||'').toLowerCase()}`]=x; });
  const mark=g=>{
    const x=shelf[`${g.platform||''}/${(g.name||'').toLowerCase()}`];
    if(!x) return '';
    const bits=[];
    if(x.status) bits.push(`<span class="pill">${esc(x.status)}</span>`);
    if(x.rating) bits.push(`<span class="pill">★ ${x.rating}</span>`);
    if(x.status) bits.push(`<span class="pill" data-ttb-title="${esc(g.name||'')}" hidden></span>`);
    return bits.length?`<div style="margin-top:2px">${bits.join(' ')}</div>`:'';
  };
  const grid=`<div class="grid" id="lib-grid">${items.map((g,i)=>`<div class="tile"
      data-shelf="${i}" role="button" tabindex="0" aria-label="${esc(g.name)} · ${esc(g.platform||'')}" style="cursor:pointer" title="Open game details and notes">
    <div class="art" style="background-image:url('${esc(g.cover||'')}')"></div>
    <div class="nm">${esc(g.name)}</div>
    <div class="pf">${esc(g.platform||'')}${(g.also_on||[]).length?` <span class="pill" title="Also in your library on ${esc(g.also_on.join(', '))}">+${g.also_on.length}</span>`:''}</div>${mark(g)}</div>`).join('')}</div>`;
  const more=LIB.offset+items.length<d.total
    ?`<div class="row" style="justify-content:center;margin:16px 0">
       <button class="btn" id="lib-more">Show more
         (${d.total-LIB.offset-items.length} left)</button></div>`:'';
  p.innerHTML=head()+grid+more;
  bindLibraryChips(p);
  const moreBtn=p.querySelector('#lib-more');
  if(moreBtn) moreBtn.onclick=()=>{LIB.limit+=240;go('library');};
  const spinRoulette=async()=>{
    const box=p.querySelector('#lib-roulette-box');
    if(!box)return;
    box.innerHTML='<div class="card"><p class="help">Spinning Backlog Roulette…</p></div>';
    const qs=new URLSearchParams();
    if(LIB.platform)qs.set('platform',LIB.platform);
    const r=await j('/api/v1/backlog/roulette'+(qs.toString()?'?'+qs.toString():'')).catch(()=>({ok:false}));
    if(!current())return;
    if(!r.ok||!r.pick){
      box.innerHTML='<div class="card"><p class="help">No unplayed games matched your current filter.</p></div>';
      return;
    }
    const g=r.pick, pi=g.pc_intel||{};
    const opts=['unplayed','wanted','owned','playing','completed','shelved'].map(s=>`<option value="${s}"${g.status===s?' selected':''}>${s}</option>`).join('');
    box.innerHTML=`<div class="card" style="border-color:var(--accent)">
      <div class="row" style="justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
        <div>
          <span class="pill" style="background:var(--accent);color:#fff">Backlog Roulette</span>
          <b style="margin-left:8px;font-size:16px">${esc(g.title)}</b>
          ${g.platform?`<span class="pill" style="margin-left:6px">${esc(g.platform)}</span>`:''}
          <span class="help" style="margin-left:8px">(${r.candidates_count} eligible)</span>
        </div>
        <div class="row" style="gap:6px;flex-wrap:wrap;align-items:center">
          <select id="roulette-status" aria-label="Play status" style="padding:4px 8px">${opts}</select>
          ${pi.pcgamingwiki_url?`<a class="btn ghost" href="${esc(pi.pcgamingwiki_url)}" target="_blank" rel="noopener">PCGamingWiki</a>`:''}
          ${pi.protondb_url?`<a class="btn ghost" href="${esc(pi.protondb_url)}" target="_blank" rel="noopener">ProtonDB</a>`:''}
          <button class="btn" id="roulette-again">Spin Again</button>
        </div>
      </div></div>`;
    const sel=box.querySelector('#roulette-status');
    if(sel) sel.onchange=async()=>{
      await j('/api/v1/backlog',{method:'POST',headers:{'content-type':'application/json'},
        body:JSON.stringify({game_key:g.game_key,title:g.title,platform:g.platform,status:sel.value})}).catch(()=>{});
      toast('Saved status: '+sel.value);
    };
    const again=box.querySelector('#roulette-again');
    if(again) again.onclick=spinRoulette;
  };
  const rBtn=p.querySelector('#lib-roulette');
  if(rBtn) rBtn.onclick=spinRoulette;
  document.querySelectorAll('[data-shelf]').forEach(t=>{
    const open=()=>{const g=items[Number(t.dataset.shelf)];go(gameHref(g.platform_slug||g.platform,g.id,g.name,g.source||"",g.library_id||"").slice(1));};
    t.onclick=open;t.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();open();}};
  });
  // Hydrate backlog tiles with cached IGDB normal time-to-beat (#488) using a bounded worker queue.
  const ttbEls=[...p.querySelectorAll('[data-ttb-title]')];
  if(ttbEls.length){
    const fmtTtb=s=>s?(s>=3600?`${Math.round(s/360)/10}h`:`${Math.round(s/60)}m`):'';
    let idx=0;
    const worker=async()=>{
      while(idx<ttbEls.length){
        const el=ttbEls[idx++];
        if(!current()||!el.isConnected)return;
        const title=el.dataset.ttbTitle;
        if(!title)continue;
        const r=await j('/api/v1/game/time-to-beat?title='+encodeURIComponent(title)).catch(()=>null);
        if(!current()||!el.isConnected||!r||!r.found)continue;
        const secs=r.normally||r.hastily||0;
        if(!secs)continue;
        el.textContent='⏱ '+fmtTtb(secs);
        el.title='Normal time to beat (IGDB)';
        el.hidden=false;
      }
    };
    Promise.all(Array.from({length:Math.min(6,ttbEls.length)},worker)).catch(()=>{});
  }
};

function bindLibraryChips(p){
  const filters=p.querySelector('.library-filters');
  if(filters){
    let previousOpen=filters.open;
    filters.ontoggle=()=>{
      if(filters.open===previousOpen)return;
      previousOpen=filters.open;LIB.filtersOpen=previousOpen;
    };
  }
  p.querySelectorAll('[data-plat]').forEach(b=>b.onclick=()=>{
    LIB.platform=b.dataset.plat; LIB.offset=0; LIB.limit=120;
    go('library');
  });
  p.querySelectorAll('[data-lf]').forEach(s=>s.onchange=()=>{
    LIB[s.dataset.lf]=s.value; LIB.offset=0; LIB.limit=120;
    go('library');
  });
  const rescan=p.querySelector('#lib-rescan');
  if(rescan) rescan.onclick=async()=>{
    rescan.disabled=true; rescan.textContent='Rescanning…';
    await post('/api/v1/command',{name:'RefreshLibrary'}).catch(()=>null);
    setTimeout(()=>{ if(activePage==='library') RENDER.library(); },1500);
  };
  const clear=p.querySelector('#lf-clear');
  if(clear) clear.onclick=()=>{
    LIB.genre=LIB.region=LIB.decade=LIB.origin=LIB.source=LIB.sort='';
    LIB.offset=0; LIB.limit=120; go('library');
  };
}

function shelfEditor(g, meta){
  const m=document.createElement('div');
  m.className='modal';
  const opt=(v,label)=>`<option value="${v}"${(meta.status||'')===v?' selected':''}>${label}</option>`;
  m.innerHTML=`<div class="box">
    <h3>${esc(g.name)}</h3>
    <div class="sub">${esc(g.platform||'')} &mdash; the shelf: what you are
      doing with this game, and what you thought of it.</div>
    <div class="field"><label>Status</label>
      <select data-f="status">${opt('','—')}${opt('playing','Playing')}
        ${opt('completed','Completed')}${opt('shelved','Shelved')}</select></div>
    <div class="field"><label>Rating</label>
      <select data-f="rating"><option value="0">unrated</option>
        ${[1,2,3,4,5,6,7,8,9,10].map(n=>`<option value="${n}"${
          meta.rating===n?' selected':''}>${'★'.repeat(Math.ceil(n/2))} ${n}/10</option>`).join('')}
      </select></div>
    <div class="field"><label>Notes</label>
      <textarea data-f="notes" rows="4"
        style="width:100%;resize:vertical">${esc(meta.notes||'')}</textarea></div>
    <details id="sh-nfo"><summary>Release notes (NFO)</summary>
      <p class="help" id="sh-nfo-status">Open to read a same-name NFO beside this local game.</p>
      <pre id="sh-nfo-text" style="white-space:pre;overflow:auto;max-height:360px"></pre></details>
    <div class="foot">
      <button class="btn ghost sp" data-close>Cancel</button>
      <button class="btn" id="sh-save">Save</button>
    </div></div>`;
  document.body.append(m);
  m.onclick=e=>{ if(e.target===m||e.target.dataset.close!==undefined) closeModal(); };
  m.querySelector('#sh-nfo').ontoggle=async(e)=>{
    if(!e.target.open||e.target.dataset.loaded)return;
    e.target.dataset.loaded='1';
    const status=m.querySelector('#sh-nfo-status');
    status.textContent='Reading release notes…';
    try{
      const nfo=await j('/api/v1/game/nfo?id='+encodeURIComponent(g.id||'')
        +'&source='+encodeURIComponent(g.source||''));
      if(!m.isConnected)return;
      status.textContent=nfo.available
        ?nfo.filename+(nfo.truncated?' — preview limited to 128 KiB':'')
        :(nfo.reason||'No same-name NFO is available for this local folder game.');
      m.querySelector('#sh-nfo-text').textContent=nfo.text||'';
    }catch(err){
      if(m.isConnected)status.textContent='Could not read release notes.';
    }
  };
  m.querySelector('#sh-save').onclick=async()=>{
    const f=readForm();
    const r=await j('/api/v1/game/meta',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({platform:g.platform||'',game:g.name,
        status:f.status,rating:Number(f.rating)||0,notes:f.notes})});
    closeModal();
    toast(r.error?r.error:'Saved'); if(!r.error) go('library');
  };
}

RENDER.add=async()=>{
  const version=pageVersion;
  const current=()=>version===pageVersion&&activePage==='add';
  $('#page').innerHTML=`<div class="card">
    <h3>Request a game</h3>
    <p class="help">ROMarr searches your indexers, picks the healthiest release
      for the platform, hands it to the download client and files the ROM into RomM.</p>
    <div class="row">
      <div class="field" style="flex:1;margin:0"><label>Game</label>
        <input type="text" id="g-name" placeholder="Super Mario World"></div>
      <div class="field" style="width:230px;margin:0"><label>Platform</label>
        <select id="g-plat"><option value="" disabled selected hidden>Select a platform</option>${PLATFORMS.map(p=>
          `<option value="${esc(p.slug)}">${esc(p.name)}</option>`).join('')}</select></div>
      <button class="btn ghost" id="g-catalog" style="margin-top:20px">Find games</button>
      <button class="btn ghost" id="g-wish" style="margin-top:20px">Save to wishlist</button>
      <button class="btn" id="g-go" style="margin-top:20px">Search &amp; Grab</button>
    </div>
    <div class="row" id="g-parts" style="display:none;margin-top:10px;gap:14px">
      <span class="help" style="margin:0">Game packages:</span>
      <label><input type="checkbox" data-part="base" checked> Base game</label>
      <label><input type="checkbox" data-part="update"> Update</label>
      <label><input type="checkbox" data-part="dlc"> DLC</label>
    </div>
    <div id="g-out" style="margin-top:16px"></div></div>`;
  enhancePlatformSelect($('#g-plat'), 'Select a platform');
  // Platforms whose games ship as base game, update and DLC packages (the
  // server marks them "parts"). A combined pack is preferred; whatever an
  // import does not bring stays on Wanted.
  const hasParts=slug=>PLATFORMS.some(p=>p.slug===slug&&p.parts);
  const syncParts=()=>{$('#g-parts').style.display=hasParts($('#g-plat').value)?'flex':'none';};
  $('#g-plat').addEventListener('change',syncParts);
  const chosenParts=platform=>hasParts(platform)
    ?[...document.querySelectorAll('#g-parts [data-part]')].filter(c=>c.checked).map(c=>c.dataset.part):null;
  const withParts=(body,platform)=>{const parts=chosenParts(platform);return parts&&parts.length?{...body,parts}:body;};
  $('#g-go').onclick=async()=>{
    const game=$('#g-name').value.trim(), platform=$('#g-plat').value;
    if(!game){toast('Enter a game name');return;}
    if(!platform){toast('Select a platform');return;}
    $('#g-out').innerHTML='<div class="empty">Searching indexers…</div>';
    const r=await j('/api/request',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify(withParts({game,platform},platform))});
    if(!current())return;
    $('#g-out').innerHTML=r.ok
      ? `<div class="card" style="margin:0"><h3>Grabbed</h3>
         <p class="help">${esc(r.release)} — ${r.seeders} seeders</p></div>`
      : `<div class="card" style="margin:0"><h3>Not grabbed</h3>
         <p class="help">${esc(r.error||'no usable release')}</p></div>`;
    refreshCounts();
  };

  $('#g-wish').onclick=async()=>{
    const game=$('#g-name').value.trim(),platform=$('#g-plat').value;
    if(!game||!platform){toast('Enter a title and select a platform');return;}
    const r=await j('/api/v1/wanted/add',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(withParts({game,platform,monitored:false},platform))});
    if(!current())return;
    toast(r.ok?'Saved to wishlist; automatic searches are off':r.error||'Could not save');refreshCounts();
  };
  let catalogRequest=0;
  $('#g-catalog').onclick=async()=>{
    const q=$('#g-name').value.trim(),platform=$('#g-plat').value;
    if(q.length<2){toast('Enter at least two characters');return;}
    const request=++catalogRequest, out=$('#g-out');
    out.textContent='Finding games…';
    const d=await j('/api/v1/lookup?q='+encodeURIComponent(q)+'&platform='+encodeURIComponent(platform)).catch(()=>({error:'Game search failed'}));
    if(!current()||request!==catalogRequest)return;
    if(d.configured===false){out.innerHTML='<p class="help">Connect IGDB in <a href="#metadata">Metadata</a> to find games by name. You can still enter an exact title and request it or save it to your wishlist.</p>';return;}
    if(d.error){out.textContent=d.error;return;}
    out.innerHTML=(d.items||[]).map((g,i)=>`<div class="card"><h3>${esc(g.title)} ${g.year?esc(g.year):''}</h3><p class="help">${esc(g.summary||'')}</p><div class="row">${g.options.map(o=>`<button class="btn ghost" data-catalog="${i}" data-platform="${esc(o.slug)}">${esc(o.name)}${o.state?' · '+esc(o.state):''}</button>`).join('')}</div></div>`).join('')||'<p class="help">No matching games. Try a shorter title or add the exact title yourself.</p>';
    out.querySelectorAll('[data-catalog]').forEach(b=>b.onclick=()=>{
      const g=d.items[Number(b.dataset.catalog)];
      go(gameHref(b.dataset.platform,'',g.title).slice(1));
    });
  };
};

// The offline classifier's read of a release, shown only when it is sure
// the release is something other than the game itself. It never scores.
function kindPill(k){
  if(!k||k.label==='game'||!(k.confidence>=0.6))return '';
  const names={update:'Update?',dlc:'DLC?',crack:'Crack only?',demo:'Demo?',extra:'Extra?'};
  const n=names[k.label];
  return n?` <span class="pill" title="An offline model reads this as ${esc(k.label)} (${Math.round(k.confidence*100)}% sure). It does not change the score.">${n}</span>`:'';
}
RENDER.search=async()=>{
  const version=typeof pageVersion==='number'?pageVersion:null;
  const current=()=>version===null||(version===pageVersion&&activePage==='search');
  let searchRequest=0;
  $('#page').innerHTML=`<div class="card">
    <h3>Interactive search</h3>
    <p class="help">Your own library and your linked friends’ libraries are
      searched first and shown on top: a copy you already have, or one a friend
      can hand you, needs no download. Below them is every release your indexers returned, scored, with the
      reasoning shown &mdash; and a Grab button, so you can overrule the ranking
      when you disagree with it. This is the page to reach for when a request
      took the wrong release: the reason it outranked the one you wanted is
      written next to it.</p>
    <div class="row">
      <div class="field" style="flex:1;margin:0"><label>Game</label>
        <input type="text" id="s-name" placeholder="Phantasy Star IV"></div>
      <div class="field" style="width:230px;margin:0"><label>Platform</label>
        <select id="s-plat"><option value="">All platforms</option>${PLATFORMS.map(p=>
          `<option value="${esc(p.slug)}">${esc(p.name)}</option>`).join('')}</select></div>
      <button class="btn" id="s-go" style="margin-top:20px">Search</button>
    </div>
    <p class="help" style="margin-top:10px">Without a platform there is no
      platform evidence to score on, so the ranking means less. Pick one when
      you can.</p>
    <details class="help" style="margin-top:10px"><summary>New to Usenet or getting no results?</summary>
      <p>A Newznab indexer finds NZB releases. Your Usenet provider supplies the files;
      a download client retrieves them. Configure the indexer in <a href="#indexers">Indexers</a>
      and the client in <a href="#clients">Download Clients</a>. A torrent indexer is optional.</p>
      <p>Try a source that covers your platform. <a href="#hub">ROM Hub plugins</a> offer other
      supported sources, including direct downloads. Availability and source access vary.</p></details>
    <div id="s-linked" style="margin-top:16px"></div>
    <div id="s-out" style="margin-top:16px"></div></div>`;
  enhancePlatformSelect($('#s-plat'));

  const mb=n=>n>=1048576?(n/1048576).toFixed(1)+' MB'
    :n>0?(n/1024).toFixed(0)+' KB':'—';

  const run=async()=>{
    const request=++searchRequest;
    const game=$('#s-name').value.trim(), platform=$('#s-plat').value;
    if(!game){toast('Enter a game name');return;}
    $('#s-out').innerHTML='<div class="empty">Searching enabled sources…</div>';
    $('#s-linked').innerHTML='<div class="empty">Looking in your library and your friends’ libraries…</div>';
    const qs=`game=${encodeURIComponent(game)}&platform=${encodeURIComponent(platform)}`;
    j('/api/v1/release/linked?'+qs).catch(()=>({error:'Could not search your linked libraries'}))
      .then(l=>{ if(current()&&request===searchRequest) renderLinked(l); });
    const d=await j('/api/v1/release?'+qs);
    if(!current()||request!==searchRequest)return;
    if(d.error){
      $('#s-out').innerHTML=`<p class="help" style="color:var(--warn)">${esc(d.error)}</p>`;
      return;
    }
    const timingNote=(d.timings&&d.timings.length)
      ? ` in <b>${((d.elapsed_ms||0)/1000).toFixed(1)}s</b> (`
        + d.timings.map(t=>`${esc(t.source)}: ${(t.ms/1000).toFixed(1)}s${t.ms>=4000?' ⚠ slow':''}`).join(', ')
        + `)`
      : '';
    if(!d.items.length){
      $('#s-out').innerHTML='<div class="panel-note"><b>No releases returned'+(timingNote?' ('+timingNote.trim()+')':'')+'.</b>'
        +'<p>No download was started. Check the search source first:</p>'
        +'<ol><li>Open <a href="#indexers">Indexers</a>, enable your source and use its <b>Test</b> button. '
        +'For Prowlarr, check the indexer there too.</li>'
        +'<li>Try the title on the source itself, then try a shorter title and the correct platform here. '
        +'Check the source’s game categories and API access. A working connection does not guarantee that game is listed.</li>'
        +'<li>For Usenet, add a <b>Newznab indexer</b> as well as your provider and download client. '
        +'A provider login alone does not supply search results.</li></ol>'
        +'<p>You can also browse <a href="#hub">ROM Hub sources</a> or <a href="#manualimport">import existing files</a>. '
        +'After you grab a result, download or import failures appear in <a href="#queue">Queue</a> and <a href="#history">History</a>.</p></div>';
      return;
    }
    const acceptedRows=d.items.filter(r=>r.accepted);
    const rejectedRows=d.items.filter(r=>!r.accepted);
    const best=acceptedRows.find(r=>r.grabbable)||acceptedRows[0]||null;
    const renderRow=(r)=>`<tr style="${r.accepted?'':'opacity:.62'}">
        <td><span class="pill ${r.accepted?'imported':'failed'}">${r.score}</span></td>
        <td>${esc(r.title)}${r.info_url?` <a href="${esc(r.info_url)}" target="_blank"
            rel="noopener noreferrer" title="Open on ${esc(r.indexer||'the indexer')}"
            style="text-decoration:none">&#8599;</a>`:''}
          ${r.torrent_file_path?`<div class="help" title="Only this path is selected from the collection">File: <code>${esc(r.torrent_file_path)}</code></div>`:''}
          ${r.platform?` <span class="pill" title="Target platform">${esc(r.platform)}</span>`:''}
          ${r.package?` <span class="pill" title="What this release holds: base game, update, DLC or a pack">${esc(r.package)}</span>`:''}
          ${kindPill(r.kind)}
          ${r.private?' <span class="pill">private</span>':''}
          ${r.protocol==='usenet'?' <span class="pill">usenet</span>':''}</td>
        <td style="white-space:nowrap">${mb(r.size)}</td>
        <td>${r.seeders}</td>
        <td style="color:var(--dim)">${esc(r.indexer||'—')}</td>
        <td style="color:var(--dim);font-size:12px">${r.reasons.map(esc).join('<br>')}</td>
        <td><div class="rowact">${r.grabbable
          ? `<button data-grab="${esc(r.id)}" data-plat="${esc(r.platform||'')}">Grab</button>`
          : `<span style="color:var(--dim);font-size:12px">${esc(r.grab_refusal||'no link')}</span>`}</div></td>
        </tr>`;
    const bestBanner=best?`<div class="best-match">
      <div class="row" style="justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px">
        <div style="flex:1;min-width:220px">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <span class="pill imported">Recommended Best Match · Score ${best.score}</span>
            <span class="pill">${esc(best.indexer||'source')}</span>
            <span class="pill">${mb(best.size)}</span>
            ${best.platform?`<span class="pill">${esc(best.platform)}</span>`:''}
          </div>
          <div style="font-weight:650;margin-top:6px;overflow-wrap:anywhere">${esc(best.title)}</div>
          <div class="help" style="margin:4px 0 0">${(best.reasons||[]).slice(0,3).map(esc).join(' · ')}</div>
        </div>
        ${best.grabbable?`<button class="btn" data-grab="${esc(best.id)}" data-plat="${esc(best.platform||'')}">Grab Best Match</button>`:''}
      </div>
    </div>`:'';
    $('#s-out').innerHTML=`
      <p class="help"><b>${d.found}</b> releases, <b>${d.accepted}</b> of them
        acceptable${timingNote}. ${rejectedRows.length?'Rejected rows are folded below so you see clean, ready-to-grab matches first.':''}</p>
      ${bestBanner}
      ${acceptedRows.length?`<table><thead><tr><th>Score</th><th>Release</th><th>Size</th>
        <th>Seeders</th><th>Indexer</th><th>Why</th><th></th></tr></thead><tbody>
        ${acceptedRows.map(renderRow).join('')}</tbody></table>`:''}
      ${rejectedRows.length?`<details class="adv"${acceptedRows.length?'':' open data-keep-open="1"'}><summary>Advanced: ${rejectedRows.length} rejected release(s) and why they were refused</summary>
        <table><thead><tr><th>Score</th><th>Release</th><th>Size</th>
        <th>Seeders</th><th>Indexer</th><th>Why</th><th></th></tr></thead><tbody>
        ${rejectedRows.map(renderRow).join('')}</tbody></table></details>`:''}`;

    document.querySelectorAll('[data-grab]').forEach(b=>b.onclick=async()=>{
      b.disabled=true; b.textContent='Grabbing…';
      let chosenPlat=($('#s-plat')&&$('#s-plat').value)||b.dataset.plat||'';
      let r=await j('/api/v1/release/grab',{method:'POST',
        headers:{'content-type':'application/json'},
        body:JSON.stringify({id:b.dataset.grab,platform:chosenPlat})});
      if(!r.ok && r.needs_platform){
        const ask=prompt('Which platform should this release be filed under? (e.g. win, snes, psx, switch)');
        if(ask && ask.trim()){
          r=await j('/api/v1/release/grab',{method:'POST',
            headers:{'content-type':'application/json'},
            body:JSON.stringify({id:b.dataset.grab,platform:ask.trim()})});
        }
      }
      b.textContent=r.ok?'Grabbed':'Failed';
      if(!r.ok) b.disabled=false;
      toast(r.ok?`Grabbed ${r.release}`:(r.error||'Could not grab that release'));
      refreshCounts();
    });
  };
  const renderLinked=(l)=>{
    const box=$('#s-linked');
    if(!box) return;
    if(l.error){ box.innerHTML=`<p class="help" style="color:var(--warn)">${esc(l.error)}</p>`; return; }
    const rows=l.items||[];
    const problems=(l.problems||[]).map(p=>esc(p.friend)+': '+esc(p.error)).join('; ');
    const who=l.friends?`your library and ${l.friends} linked ${l.friends===1?'library':'libraries'}`:'your library';
    if(!rows.length){
      box.innerHTML=`<p class="help">Not found in ${who}.${problems?' Not searched: '+problems+'.':''}
        ${l.friends?'':' <a href="#peers">Link a friend’s ROMarr</a> to search theirs too.'}</p>`;
      return;
    }
    const top=rows[0];
    const lead=top.action==='open'?`<b>You already have this.</b> It is in ${esc(top.library_name||'your library')}, so there is nothing to download.`
      :top.action==='copy'?`<b>${esc(top.source_name)} has it.</b> Copy it straight from their ROMarr, with no download from an indexer.`
      :top.action==='have'?'<b>You already have this.</b>'
      :`<b>${esc(top.source_name)} has it</b> but only shows it. Add it to Wanted and your own sources look for it.`;
    const label={open:'Open',have:'You have this',copy:'Copy to my library',want:'Add to Wanted'};
    const row=r=>`<tr>
        <td><span class="pill imported" title="Title match, out of 100">${r.match}</span></td>
        <td>${esc(r.title)}${r.platform?` <span class="pill">${esc(r.platform)}</span>`:''}
          ${r.verified?' <span class="pill" title="Matches a known good dump">verified</span>':''}
          ${r.file_name?`<div class="help"><code>${esc(r.file_name)}</code></div>`:''}</td>
        <td>${r.source==='library'?'<span class="pill imported">Your library</span>'
          :`<span class="pill">${r.kind==='romm'?'RomM':'ROMarr'}: ${esc(r.source_name)}</span>`}</td>
        <td style="white-space:nowrap">${r.size?mb(r.size):'—'}</td>
        <td><div class="rowact">${r.action==='open'
          ?`<a class="mini" href="${esc(gameHref(r.platform,r.id,r.title,r.library_name,r.library_id))}">Open</a>`
          :r.action==='have'?'<span style="color:var(--dim);font-size:12px">You have this</span>'
          :`<button data-linked="${esc(r.action)}" data-peer="${esc(r.peer_id)}" data-title="${esc(r.title)}"
              data-plat="${esc(r.platform)}" data-rom="${esc(r.rom_id||'')}" data-src="${esc(r.source_name)}">${label[r.action]}</button>`}</div></td></tr>`;
    box.innerHTML=`<div class="best-match">
      <div class="help" style="margin:0 0 8px">${lead}</div>
      <table><thead><tr><th>Match</th><th>Game</th><th>Where</th><th>Size</th><th></th></tr></thead>
        <tbody>${rows.map(row).join('')}</tbody></table>
      <p class="help" style="margin:8px 0 0">Searched ${who}. Each friend’s sharing settings decide what you see and what you can copy.
        ${problems?'Not searched: '+problems+'.':''}</p></div>`;
    box.querySelectorAll('[data-linked]').forEach(b=>b.onclick=async()=>{
      const copy=b.dataset.linked==='copy';
      b.disabled=true; b.textContent=copy?'Queueing…':'Adding…';
      const res=await j(copy?'/api/v1/friends/fetch':'/api/v1/friends/want',{method:'POST',
        headers:{'content-type':'application/json'},
        body:JSON.stringify({peer_id:b.dataset.peer,title:b.dataset.title,
          platform:b.dataset.plat,rom_id:b.dataset.rom})}).catch(()=>({ok:false,error:'Request failed'}));
      b.textContent=res.ok?(copy?'Queued':'Added'):label[b.dataset.linked];
      if(!res.ok) b.disabled=false;
      toast(res.ok?(copy?'Copying from '+b.dataset.src+'. Follow it on the Friends page.'
        :(res.detail||'Added to Wanted')):(res.error||'Could not do that'));
      if(res.ok) refreshCounts();
    });
  };
  $('#s-go').onclick=run;
  $('#s-name').onkeydown=e=>{ if(e.key==='Enter') run(); };
};


/** Every library entry behind one game page, best first, with the reason. */
function gameVersionsCard(d){
  const v=d.versions||[];
  if(!v.length)return '';
  const identities=new Map();
  for(const x of v){
    const name=x.library_name||x.source||'';
    if(!identities.has(name))identities.set(name,new Set());
    identities.get(name).add(x.library_id||'');
  }
  const at=v.findIndex(x=>x.current);
  const rows=v.map(x=>{
    const badges=[x.recommended?'<span class="pill" style="background:var(--ok);color:#08210d">Recommended</span>':'',
      x.preferred?'<span class="pill">Your default</span>':'',
      x.current?'<span class="pill">Showing</span>':'',
      x.duplicate_of?'<span class="pill" title="The same file name is also in '+esc(x.duplicate_of)+'">Also in '+esc(x.duplicate_of)+'</span>':''].join(' ');
    const romm=gameDetailURL(x.romm_url),play=gameDetailURL(x.play_url),download=gameDetailURL(x.download_url);
    const name=x.library_name||x.source||'';
    const distinct=identities.get(name).size>1&&x.library_id;
    return `<tr role="row"${x.current?' aria-current="true" data-ver-current="1" tabindex="-1"':''}><td role="cell" class="vfile"><b>${esc(x.file_name)}</b> ${badges}
        ${(x.warnings||[]).map(w=>'<div class="help" style="margin:2px 0;color:var(--warn)">'+esc(w)+'</div>').join('')}</td>
      <td role="cell" data-label="Library">${esc(name||'—')}${distinct?`<div class="help">Library ${esc(x.library_id.slice(-8))}</div>`:''}</td>
      <td role="cell" data-label="Region">${esc((x.regions||[]).join(', ')||'—')}${x.revision?' · '+esc(x.revision):''}</td>
      <td role="cell" data-label="Language">${esc((x.languages||[]).join(', ')||'—')}</td>
      <td role="cell" data-label="Format / size">${esc(x.content||x.extension||'—')}${x.size_bytes==null?'':`<div class="help">${esc(fmtBytes(x.size_bytes))}</div>`}</td>
      <td role="cell" data-label="Good dump tag">${x.verified?'Yes':'—'}</td><td role="cell" data-label="Where">${x.local?'On disk':'Catalogued'}</td>
      <td role="cell" class="vact">${x.current?'':`<a class="mini" href="${esc(gameHref(d.platform,x.id,x.name,x.source,x.library_id))}">Open</a>`}
        ${x.preferred?`<button class="mini" data-prefer-id="" data-prefer-source="">Clear default</button>`
          :`<button class="mini" data-prefer-id="${esc(x.id)}" data-prefer-source="${esc(x.source)}" data-prefer-library="${esc(x.library_id||'')}" title="Use this version when opening a title link">Make default</button>`}
        ${play?`<a class="mini" href="${esc(play)}" target="_blank" rel="noopener noreferrer">Play in RomM</a>`:''}
        ${download?`<a class="mini" href="${esc(download)}" target="_blank" rel="noopener noreferrer">Download from RomM</a>`:''}
        ${romm?`<a class="mini" href="${esc(romm)}" target="_blank" rel="noopener noreferrer" title="Fix the match or metadata in RomM">RomM</a>`:''}</td></tr>`;
  }).join('');
  const where=at>=0&&v.length>2?`<p class="help" id="ver-where">Showing version ${at+1} of ${v.length}. <button class="mini" type="button" data-ver-jump>Jump to it</button></p>`:'';
  return `<div class="card"><h3>${v.length} ${v.length===1?'version':'versions'} in your libraries</h3>
    <p class="help">${esc(d.recommended_reason||'')}</p>${where}
    <div class="tablewrap" tabindex="0" role="region" aria-label="Compare library versions" style="overflow-x:auto"><table class="vtable" role="table"><thead role="rowgroup"><tr role="row"><th role="columnheader">File</th><th role="columnheader">Library</th><th role="columnheader">Region</th><th role="columnheader">Language</th><th role="columnheader">Format / size</th><th role="columnheader">Good dump tag</th><th role="columnheader">Where</th><th role="columnheader"><span class="sr-only">Actions</span></th></tr></thead>
    <tbody role="rowgroup">${rows}</tbody></table></div>
    <p><a href="#reports">Report an incorrect match</a></p></div>`;
}

/** Why a link opened nothing, what the operator can do, and what it might have meant. Nothing here is opened for them. */
function gameRecoveryCard(d){
  const r=d.recovery;
  if(!r)return '';
  const heading={reading:'ROMarr is still reading your libraries',
    'library-removed':'This library was removed','library-not-found':'This library name no longer exists',
    'library-offline':'This library is offline',missing:'This version is no longer listed'}[r.kind]||'This version is unavailable';
  const others=(r.offline||[]).filter(o=>!(r.library&&r.library.id===o.id&&o.id));
  const offline=others.length?`<p class="help">Libraries that could not be read right now: ${others.map(o=>'<b>'+esc(o.name)+'</b>').join(', ')}.</p>`:'';
  const showList=r.basis==='record-id'&&!(d.versions||[]).length&&(r.candidates||[]).length;
  const list=showList?`<h4>Entries with the same record number</h4>
    <p class="help">They share a record number, which only means something inside one library, so they may be different games. Nothing was opened for you.</p>
    <ul class="vcand">${r.candidates.map(c=>`<li><a href="${esc(gameHref(d.platform,c.id,c.name,c.source,c.library_id))}"><b>${esc(c.name)}</b></a>
      <span class="help"> ${esc(c.library_name||c.source||'')}${c.file_name?' · '+esc(c.file_name):''}</span></li>`).join('')}</ul>`:'';
  const versions=(d.versions||[]).length?'<p class="help">These versions of the same title are in the libraries that answered. Pick one to open it.</p>':'';
  return `<div class="card" role="status" id="game-recovery"><h2>${esc(heading)}</h2>
    ${d.title?`<p><b>${esc(d.title)}</b> <span class="help">${esc(d.platform_name||'')}</span></p>`:''}
    <p>${esc(r.message||'')}</p>${offline}${versions}${list}
    <div class="row"><button class="btn ghost" id="game-retry">Check again</button>
    <a class="btn ghost" href="#library">Browse games</a><a class="btn ghost" href="#libraries">Manage libraries</a></div></div>`;
}

function gameDetailURL(value, allowRelative=false){
  if(!value)return '';
  try{
    const relative=allowRelative&&value.startsWith('/');
    const url=relative?new URL(value,location.origin):new URL(value);
    if(relative&&url.origin!==location.origin)return '';
    return ['http:','https:'].includes(url.protocol)&&!url.username&&!url.password?url.href:'';
  }catch{return '';}
}

let GAME_PREF_SAVE=null;
function wireVersionActions(d,current){
  const preferButtons=[...$('#page').querySelectorAll('[data-prefer-id]')];
  preferButtons.forEach(b=>b.onclick=async()=>{
    // One save at a time: overlapping saves could leave the shown default stale.
    preferButtons.forEach(x=>{x.disabled=true;});
    const pick=b.dataset.preferId?{source:b.dataset.preferSource,id:b.dataset.preferId,library_id:b.dataset.preferLibrary}:{};
    const saving=j('/api/v1/game/meta',{method:'POST',headers:{'content-type':'application/json'},
      body:JSON.stringify({platform:d.platform,game:d.preference_title||d.title,preferred_version:pick})}).catch(()=>({error:'unreachable'}));
    GAME_PREF_SAVE=saving;
    const r=await saving;
    if(GAME_PREF_SAVE===saving)GAME_PREF_SAVE=null;
    if(!current())return;
    preferButtons.forEach(x=>{x.disabled=false;});
    toast(r&&!r.error?(pick.id?'This version now opens by default':'Default version cleared'):(r?.error||'Could not save'));
    if(r&&!r.error)go(ROUTE_SPEC);
  });
  const jump=$('#page').querySelector('[data-ver-jump]');
  if(jump)jump.onclick=()=>{const r=$('#page').querySelector('[data-ver-current]');if(r){r.scrollIntoView({block:'center'});r.focus({preventScroll:true});}};
}

RENDER.game=async()=>{
  const version=pageVersion,[slug,idOrTitle,source,libraryId,fallbackTitle]=ROUTE_ARGS;
  const current=()=>version===pageVersion&&activePage==='game';
  // Opening another version while a default is saving must not read the old one.
  if(GAME_PREF_SAVE)await GAME_PREF_SAVE.catch(()=>null);
  if(!current())return;
  const isTitle=(idOrTitle||'').startsWith('~');
  const query=new URLSearchParams({platform:slug||'',source:source||'',library_id:libraryId||''});
  if(isTitle)query.set('title',idOrTitle.slice(1));
  else{
    query.set('id',idOrTitle||'');
    if(fallbackTitle)query.set('title',fallbackTitle);
  }
  const d=await j('/api/v1/game/detail?'+query).catch(()=>null);
  if(!current())return;
  if(!d||(!d.title&&!d.recovery)){
    $('#page').innerHTML=`<div class="card"><h2>Game unavailable</h2><p class="help">${esc(d?.error||'ROMarr could not load this game.')}</p>
      <div class="row"><button class="btn ghost" id="game-retry">Try again</button><a class="btn ghost" href="#library">Browse games</a></div></div>`;
    $('#game-retry').onclick=()=>go(ROUTE_SPEC);
    return;
  }
  const explicitLibrary=Boolean(!isTitle||libraryId||source);
  if(d.recovery&&explicitLibrary){
    $('#page').innerHTML=gameRecoveryCard(d)+gameVersionsCard(d);
    $('#game-retry').onclick=()=>go(ROUTE_SPEC);
    wireVersionActions(d,current);
    return;
  }
  const w=d.wanted,it=d.item||{};
  const cover=gameDetailURL(it.cover,true);
  const details=[d.platform_name,it.year,...(it.genres||[])].filter(Boolean).map(esc).join(' · ');
  const offlineNote=(!explicitLibrary&&d.recovery&&Array.isArray(d.recovery.offline)&&d.recovery.offline.length)?d.recovery.message:'';
  $('#page').innerHTML=`<div class="card"><h2>${esc(d.title)}</h2><p class="help">${details}</p>
    ${cover?`<img src="${esc(cover)}" alt="${esc(d.title)} cover" referrerpolicy="no-referrer" width="120" loading="lazy" style="height:auto;max-width:100%">`:''}
    <p class="help">${d.in_library?'In your library':w?(w.monitored?'Monitored':'Wishlist'):'Not added'}</p>
    <p class="help" id="game-ttb" hidden></p>
    ${d.title?`<div id="game-mods"><p class="help">Mods:
      <a href="https://www.nexusmods.com/search/?gsearch=${encodeURIComponent(d.title)}" target="_blank" rel="noopener noreferrer">Nexus Mods ↗</a> ·
      <a href="https://gamebanana.com/search?_sSearchString=${encodeURIComponent(d.title)}" target="_blank" rel="noopener noreferrer">GameBanana ↗</a> ·
      <a href="https://www.moddb.com/mods?filter=t&kw=${encodeURIComponent(d.title)}" target="_blank" rel="noopener noreferrer">ModDB ↗</a></p></div>`:''}
    ${offlineNote?`<p class="help" role="status">${esc(offlineNote)}</p>`:''}
    ${d.link_notice?`<p class="help" role="status" id="game-link-notice">${esc(d.link_notice)}</p>`:''}
    <div class="row">${d.romm_url?`<a class="btn" id="game-romm" target="_blank" rel="noopener noreferrer">Open in RomM</a>`:''}
    ${!d.in_library?'<button class="btn" id="game-add">Monitor and search now</button><button class="btn ghost" id="game-wish">Save to wishlist</button>':''}
    ${w?`<button class="btn ghost" id="game-monitor" aria-pressed="${w.monitored}">${w.monitored?'Pause monitoring':'Resume monitoring'}</button>`:''}
    <button class="btn ghost" id="game-search">Interactive search</button><button class="btn ghost" id="game-notes">Status, rating and notes</button></div>
    <p class="help">${esc(it.summary||'')}</p></div>
    ${gameVersionsCard(d)}
    ${gameOtherPlatformsCard(d)}
    <div class="card" id="game-journal"><h3>Play journal</h3><p class="help">Loading…</p></div>
    <div class="card"><h3>Downloads</h3>${(d.queue||[]).map(q=>`<p>${esc(q.release)} · ${esc(q.state)}<br><span class="help">${esc(q.detail||'')}</span></p>`).join('')||'<p class="help">No downloads for this game.</p>'}</div>
    <div class="card"><h3>History</h3>${(d.history||[]).map(h=>`<p>${esc(h.kind)} · ${esc(h.detail||'')}</p>`).join('')||'<p class="help">No events yet.</p>'}</div>`;
  wireVersionActions(d,current);
  wireOtherPlatforms(d,current);
  if(d.title)gameJournal(d,current);
  if(d.title)gameTimeToBeat(d,current);
  if(d.title)gameTrendingMods(d,current);
  const romm=$('#game-romm');
  if(romm){const url=gameDetailURL(d.romm_url);if(url)romm.href=url;else romm.remove();}
  $('#game-notes').onclick=()=>shelfEditor({name:d.title,platform:it.platform||d.platform},d.meta||{});
  $('#game-search').onclick=()=>{go('search');$('#s-name').value=d.title;$('#s-plat').value=d.platform;$('#s-plat').dispatchEvent(new Event('change'));$('#s-go').click();};
  const save=async(monitored,search)=>{
    const r=await j('/api/v1/wanted/add',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({game:d.title,platform:d.platform,monitored,search})});
    refreshCounts();if(!current())return;
    toast(r.ok?(r.search?.ok?'Download started':search?'No release yet; monitoring is on':'Saved to wishlist'):r.error||'Could not save');
    go(ROUTE_SPEC);
  };
  $('#game-add')?.addEventListener('click',()=>save(true,true));
  $('#game-wish')?.addEventListener('click',()=>save(false,false));
  $('#game-monitor')?.addEventListener('click',async()=>{
    const r=await j('/api/v1/wanted/monitor',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({game:d.title,platform:d.platform,monitored:!w.monitored})});
    if(current()&&r.ok)go(ROUTE_SPEC);
  });
};
// The same game on other platforms (Gamarr's "add another platform of an
// owned game"): where else it is owned or wanted, and one control to add it
// on a platform it is not on yet.
function gameOtherPlatformsCard(d){
  if(!d.title)return '';
  const label={library:'In library',downloading:'Downloading',monitored:'Wanted',unmonitored:'Wishlist'};
  const rows=d.other_platforms||[];
  const taken=new Set([String(d.platform||'').toLowerCase(),...rows.map(r=>r.platform)]);
  const choices=PLATFORMS.filter(p=>!taken.has(String(p.slug).toLowerCase()));
  return `<div class="card"><h3>Other platforms</h3>
    ${rows.length?`<div class="tablewrap"><table><thead><tr><th>Platform</th><th>State</th></tr></thead><tbody>
      ${rows.map(r=>`<tr><td><a href="${esc(gameHref(r.platform,'',d.title))}">${esc(r.platform_name)}</a></td><td>${esc(label[r.state]||r.state)}</td></tr>`).join('')}
    </tbody></table></div>`:'<p class="help">Not in your library or Wanted on any other platform.</p>'}
    ${choices.length?`<div class="row" style="gap:6px;flex-wrap:wrap">
      <label class="help" for="game-other-plat" style="margin:0">Add on</label>
      <select id="game-other-plat">${choices.map(p=>`<option value="${esc(p.slug)}">${esc(p.name)}</option>`).join('')}</select>
      <button class="btn ghost" id="game-other-add">Monitor and search</button>
      <button class="btn ghost" id="game-other-wish">Save to wishlist</button></div>`:''}</div>`;
}
function wireOtherPlatforms(d,current){
  const add=async(monitored,search)=>{
    const platform=$('#game-other-plat')?.value;
    if(!platform)return;
    const r=await j('/api/v1/wanted/add',{method:'POST',headers:{'content-type':'application/json'},
      body:JSON.stringify({game:d.title,platform,monitored,search})}).catch(()=>({ok:false}));
    refreshCounts();if(!current())return;
    toast(r.ok?(r.search?.ok?'Download started':search?'No release yet; monitoring is on':'Saved to wishlist'):r.error||'Could not save');
    if(r.ok)go(ROUTE_SPEC);
  };
  $('#game-other-add')?.addEventListener('click',()=>add(true,true));
  $('#game-other-wish')?.addEventListener('click',()=>add(false,false));
}
// IGDB's time to beat, fetched after the page so a slow answer never holds
// it up. Hidden when IGDB is not configured or knows nothing.
async function gameTimeToBeat(d,current){
  const r=await j('/api/v1/game/time-to-beat?title='+encodeURIComponent(d.title)).catch(()=>null);
  const el=$('#game-ttb');
  if(!current()||!el||!r||!r.found)return;
  const h=s=>s?(s>=3600?`${Math.round(s/360)/10}h`:`${Math.round(s/60)}m`):'';
  const parts=[['Main',r.hastily],['Normal',r.normally],['Completionist',r.completely]]
    .filter(([,s])=>s).map(([l,s])=>`${l} ${h(s)}`);
  if(!parts.length)return;
  el.textContent=`Time to beat: ${parts.join(' · ')} (IGDB${r.count?`, ${r.count} players`:''})`;
  el.hidden=false;
}
// Nexus Mods' trending mods for the game, after the page, when the user set
// their own Nexus Mods key. Without one the search links stay as they are.
function trendingModsHtml(r){
  if(!r||!Array.isArray(r.mods)||!r.mods.length) return '';
  const rows=r.mods.map(m=>`<li><a href="${esc(m.url)}" target="_blank" rel="noopener noreferrer">${esc(m.name)}</a>`
    +(m.author?` <span class="help">by ${esc(m.author)}</span>`:'')
    +(m.endorsements?` <span class="help">· ${esc(m.endorsements)} endorsements</span>`:'')
    +(m.summary?`<div class="help">${esc(m.summary)}</div>`:'')+`</li>`).join('');
  return `<h3>Trending mods</h3><ol style="margin:4px 0 6px 18px;padding:0">${rows}</ol>`
    +(r.page?`<p class="help"><a href="${esc(r.page)}" target="_blank" rel="noopener noreferrer">More on Nexus Mods ↗</a></p>`:'');
}
async function gameTrendingMods(d,current){
  const r=await j('/api/v1/game/trending-mods?title='+encodeURIComponent(d.title)).catch(()=>null);
  const box=$('#game-mods');
  if(!current()||!box||!r||!r.configured)return;
  if(r.error){box.insertAdjacentHTML('beforeend',`<p class="help">${esc(r.error)}</p>`);return;}
  const html=trendingModsHtml(r);
  if(html) box.insertAdjacentHTML('afterbegin',html);
}
// Play journal and screenshots: dated sessions with a length and a note,
// and the user's own screenshots. Keyed like the backlog, by platform and
// title, so it follows the game whichever library row is showing.
async function gameJournal(d,current){
  const ident={title:d.title,platform:d.platform};
  const box=$('#game-journal');
  const q=new URLSearchParams(ident);
  const r=await j('/api/v1/backlog/journal?'+q).catch(()=>null);
  if(!current()||!box)return;
  if(!r||r.error){box.innerHTML='<h3>Play journal</h3><p class="help">The journal could not be read.</p>';return;}
  const today=new Date().toISOString().slice(0,10);
  const hm=m=>m?(m>=60?`${Math.floor(m/60)}h${m%60?` ${m%60}m`:''}`:`${m}m`):'';
  const total=(r.entries||[]).reduce((n,e)=>n+(e.minutes||0),0);
  box.innerHTML=`<h3>Play journal${total?` <span class="help" style="font-weight:400">· ${esc(hm(total))} logged</span>`:''}</h3>
    <div class="row" style="gap:6px;flex-wrap:wrap;align-items:flex-end">
      <div class="field"><label for="gj-day">Played on</label><input id="gj-day" type="date" value="${today}" max="${today}"></div>
      <div class="field"><label for="gj-min">Minutes</label><input id="gj-min" type="number" min="0" max="1440" step="5" style="width:90px"></div>
      <div class="field" style="flex:1;min-width:200px"><label for="gj-note">Note</label><input id="gj-note" maxlength="2000" placeholder="What happened this session"></div>
      <button class="btn ghost" id="gj-add">Add entry</button></div>
    ${(r.entries||[]).length?`<ul style="margin:8px 0;padding-left:18px">${r.entries.map(e=>`<li><strong>${esc(e.played_on)}</strong>${e.minutes?` · ${esc(hm(e.minutes))}`:''}${e.note?` · ${esc(e.note)}`:''}
      <button class="mini" data-gj-del="${e.id}" aria-label="Delete entry from ${esc(e.played_on)}">Delete</button></li>`).join('')}</ul>`
      :'<p class="help">No sessions logged yet.</p>'}
    <h3 style="margin-top:12px">Screenshots</h3>
    <div class="row" style="gap:6px;flex-wrap:wrap">
      <input id="gj-shot" type="file" accept="image/png,image/jpeg,image/webp,image/gif" aria-label="Choose a screenshot">
      <input id="gj-cap" maxlength="200" placeholder="Caption (optional)">
      <button class="btn ghost" id="gj-upload">Upload</button></div>
    ${(r.screenshots||[]).length?`<div class="grid" style="margin-top:8px">${r.screenshots.map(x=>`<figure class="tile" style="margin:0">
      <a href="/api/v1/backlog/screenshot?id=${x.id}" target="_blank" rel="noopener"><img src="/api/v1/backlog/screenshot?id=${x.id}" alt="${esc(x.caption||'Screenshot of '+d.title)}" loading="lazy" style="width:100%;height:auto"></a>
      <figcaption class="help">${esc(x.caption||'')} <button class="mini" data-gs-del="${x.id}" aria-label="Delete screenshot">Delete</button></figcaption></figure>`).join('')}</div>`
      :'<p class="help">No screenshots yet.</p>'}`;
  const post=async(path,body)=>{
    const res=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    const out=await res.json().catch(()=>({}));
    if(!res.ok){toast(out.error||'Could not save');return false;}
    return true;
  };
  const again=()=>{if(current())gameJournal(d,current);};
  $('#gj-add').onclick=async()=>{
    const minutes=$('#gj-min').value;
    if(await post('/api/v1/backlog/journal',{...ident,played_on:$('#gj-day').value,
      minutes:minutes===''?0:Number(minutes),note:$('#gj-note').value}))again();
  };
  box.querySelectorAll('[data-gj-del]').forEach(b=>b.onclick=async()=>{
    if(await post('/api/v1/backlog/journal/delete',{id:Number(b.dataset.gjDel)}))again();});
  box.querySelectorAll('[data-gs-del]').forEach(b=>b.onclick=async()=>{
    if(await post('/api/v1/backlog/screenshot/delete',{id:Number(b.dataset.gsDel)}))again();});
  $('#gj-upload').onclick=()=>{
    const file=$('#gj-shot').files?.[0];
    if(!file){toast('Choose an image first');return;}
    if(file.size>8*1024*1024){toast('Screenshots can be at most 8 MB');return;}
    const reader=new FileReader();
    reader.onload=async()=>{
      const data=String(reader.result||'').split(',')[1]||'';
      if(await post('/api/v1/backlog/screenshot',{...ident,caption:$('#gj-cap').value,data}))again();
    };
    reader.readAsDataURL(file);
  };
}
let MISSING_VIEW='all';
RENDER.missing=async()=>{
  const version=pageVersion;
  const all=await j('/api/v1/wanted/missing');
  if(version!==pageVersion||activePage!=='missing')return;
  const nMon=all.items.filter(w=>w.monitored!==false).length, nWish=all.items.length-nMon;
  const d={items:all.items.filter(w=>MISSING_VIEW==='all'||(MISSING_VIEW==='wishlist')===(w.monitored===false))};
  const seg=(k,l,n)=>`<button class="btn ${MISSING_VIEW===k?'':'ghost'}" data-mview="${k}" style="padding:4px 12px;font-size:12.5px">${l} ${n}</button>`;
  $('#page').innerHTML=`<div class="row" style="margin-bottom:10px">
      ${seg('all','All',all.items.length)}${seg('monitored','Monitored',nMon)}${seg('wishlist','Wishlist',nWish)}
      <span class="help" style="margin:0">Wishlist = on your list but not monitored, so ROMarr never searches for it.</span></div>
    <div class="row" style="margin-bottom:14px">
      <button class="btn" id="w-all">Search All</button>
      <span style="color:var(--dim);font-size:12.5px">
        ${d.items.length} game(s) requested but not yet imported</span></div>
    ${d.items.length?`<div class="tablewrap"><table><thead><tr><th>Game</th><th>Platform</th>
      <th>Monitored</th><th>Group</th><th>Added</th><th>Attempts</th><th>Last error</th><th></th></tr></thead><tbody>
      ${d.items.map(w=>`<tr${w.monitored===false?' style="opacity:.62"':''}><td><a href="${esc(gameHref(w.platform,'',w.game))}">${esc(w.game)}</a></td><td>${esc(w.platform||'—')}</td>
        <td><button class="mini" data-mon-game="${esc(w.game)}" data-mon-platform="${esc(w.platform)}"
          data-mon="${w.monitored===false?'0':'1'}" aria-pressed="${w.monitored!==false}"
          title="Monitored games are searched by the sweep and watched in RSS">${w.monitored===false?'Off':'On'}</button></td>
        <td><button class="mini" data-group-game="${esc(w.game)}" data-group-platform="${esc(w.platform)}"
          data-group="${esc(w.preferred_group||'')}"
          title="Favour releases by this group for this game">${esc(w.preferred_group||'Any')}</button></td>
        <td title="${esc(w.added)}">${esc(fmtDate(w.added))}</td><td>${w.attempts}</td>
        <td style="color:var(--dim)">${esc(w.last_error||'—')}</td>
        <td><button class="mini" data-drop-game="${esc(w.game)}"
          data-drop-platform="${esc(w.platform)}"
          title="Stop looking for this. It stays out of Wanted until you ask for it again."
          >Remove</button></td></tr>`).join('')}
      </tbody></table></div>`:'<div class="empty">Nothing missing.</div>'}`;
  $('#page').querySelectorAll('[data-mview]').forEach(x=>x.onclick=()=>{MISSING_VIEW=x.dataset.mview; go('missing');});
  const b=$('#w-all'); if(b) b.onclick=async()=>{
    b.disabled=true; b.textContent='Searching…';
    const r=await j('/api/v1/command',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({name:'MissingGameSearch'})});
    if(version!==pageVersion||activePage!=='missing')return;
    toast(`Searched ${r.searched??0}, grabbed ${r.grabbed??0}`);
    go('missing'); refreshCounts();
  };
  $('#page').querySelectorAll('button[data-mon-game]').forEach(x=>x.onclick=async()=>{
    x.disabled=true;
    const r=await j('/api/v1/wanted/monitor',{method:'POST',headers:{'content-type':'application/json'},
      body:JSON.stringify({game:x.dataset.monGame,platform:x.dataset.monPlatform,monitored:x.dataset.mon!=='1'})});
    if(version!==pageVersion||activePage!=='missing')return;
    if(r.ok) go('missing'); else {x.disabled=false; toast('Could not change monitoring');}
  });
  $('#page').querySelectorAll('button[data-group-game]').forEach(x=>x.onclick=async()=>{
    const typed=prompt(`Release group to favour for "${x.dataset.groupGame}" (empty for any):`,x.dataset.group||'');
    if(typed===null)return;
    x.disabled=true;
    const r=await j('/api/v1/wanted/preferred-group',{method:'POST',headers:{'content-type':'application/json'},
      body:JSON.stringify({game:x.dataset.groupGame,platform:x.dataset.groupPlatform,group:typed})});
    if(version!==pageVersion||activePage!=='missing')return;
    if(r.ok) go('missing'); else {x.disabled=false; toast(r.error||'Could not set the group');}
  });
  // Dropping a request, which Wanted could not do at all: the list was only
  // ever emptied by an import, so a typo went on being searched for forever.
  $('#page').querySelectorAll('button[data-drop-game]').forEach(x=>x.onclick=async()=>{
    const game=x.dataset.dropGame, platform=x.dataset.dropPlatform||'';
    if(!confirm(`Stop looking for "${game}" on ${platform||'any platform'}?`)) return;
    x.disabled=true;
    const r=await fetch('/api/v1/wanted/missing?game='+encodeURIComponent(game)
      +'&platform='+encodeURIComponent(platform),{method:'DELETE'});
    if(version!==pageVersion||activePage!=='missing')return;
    if(r.ok){ toast(`Removed ${game}`); go('missing'); refreshCounts(); }
    else { x.disabled=false; toast('Could not remove that request'); }
  });
};

function giveawayRows(items,stage){
  if(!items.length)return '<p class="help">'+{
    active:'No active Epic giveaways found.',
    upcoming:'No upcoming Epic giveaways announced.',
    ended:'No ended giveaways recorded yet.'
  }[stage]+'</p>';
  return '<ul>'+items.map(game=>{
    const action=stage==='active'?'<a class="btn ghost" href="'+esc(game.url)
      +'" target="_blank" rel="noopener noreferrer">'+(game.product_page?'Claim on '+esc(game.provider):'Open Epic giveaways')+' ↗</a>':'';
    const dates=stage==='upcoming'?'Starts '+fmtDateTime(game.starts_at)+' · Ends '+fmtDateTime(game.ends_at)
      : (stage==='ended'?'Ended ':'Ends ')+fmtDateTime(game.ends_at);
    return '<li style="margin:.6em 0"><b>'+esc(game.name)+'</b> · '+esc(game.provider)
      +' · '+esc(dates)+' '+action+'</li>';
  }).join('')+'</ul>';
}

RENDER.lists=async()=>{
  const version=pageVersion;
  const current=()=>activePage==='lists'&&pageVersion===version;
  const d=await j('/api/v1/importlist').catch(()=>({items:[]}));
  if(!current())return;
  const reconnectable=new Set(['steam','ea','psn','xbox']);
  $('#page').innerHTML=`<section class="card" aria-labelledby="l-owned-title">
    <h3 id="l-owned-title">My games</h3>
    <div class="row" role="group" aria-label="Library source" style="flex-wrap:wrap">
      <button class="btn" data-collection-view="owned" aria-pressed="true">Store libraries</button>
      <button class="btn ghost" data-collection-view="roms" aria-pressed="false">ROM library</button>
    </div>
    <div class="row" style="margin:12px 0;flex-wrap:wrap">
      <input id="l-owned-query" type="search" placeholder="Search your games" aria-label="Search your games"
        style="flex:1;min-width:min(230px,100%)">
      <select id="l-owned-provider" aria-label="Storefront"><option value="">All storefronts</option></select>
      <a class="btn ghost" href="#library" id="l-owned-browse" hidden>Open full library</a>
    </div>
    <div id="l-owned-results" aria-live="polite">Loading your games…</div>
    <details id="l-frontend" style="margin-top:12px" hidden>
      <summary>Export ROMs to LaunchBox or Playnite</summary>
      <p class="help">If your launcher sees the library at a different path, enter both folder paths.</p>
      <div class="row" style="flex-wrap:wrap;margin:8px 0">
        <input id="l-export-from" aria-label="Folder on ROMarr" placeholder="Folder on ROMarr">
        <input id="l-export-to" aria-label="Folder on this device" placeholder="Folder on this device">
      </div>
      <div class="row">
        <a class="btn ghost" data-frontend="launchbox" href="/api/v1/frontend/export?format=launchbox"
          target="_blank" rel="noopener">LaunchBox XML</a>
        <a class="btn ghost" data-frontend="playnite" href="/api/v1/frontend/export?format=playnite"
          target="_blank" rel="noopener">Playnite JSON</a>
      </div>
    </details>
    <details id="l-owned-sources" style="margin-top:10px" hidden>
      <summary>Store sync status</summary><div id="l-owned-source-status"></div>
    </details>
  </section>
  <section class="card" style="margin-top:12px">
    <div class="row"><h3 style="margin:0">Free Game Collector</h3>
      <button class="btn ghost" id="l-free-collector" aria-controls="l-free-offers"
        aria-expanded="false">Show offers</button></div>
    <div id="l-free-offers" style="margin-top:10px" aria-live="polite" hidden></div>
  </section>
  <h3 style="margin:16px 0 12px">Import lists</h3>
  <div class="row" style="margin-bottom:14px">
      <button class="btn" id="l-add">Add List</button>
      <button class="btn ghost" id="l-sync">Sync Now</button>
      <span style="color:var(--dim);font-size:12.5px">Feed Wanted from a
        list &mdash; a top-100 article, a homebrew catalogue, a friend's
        spreadsheet. Each title is added once, ever; full sets and 1G1R live
        under Collections.</span></div>
    ${d.items.length?`<table><thead><tr><th>Name</th><th>Type</th>
      <th>Platform</th><th>Added to Wanted</th><th>Library sync</th><th>Enabled</th><th></th></tr></thead><tbody>
      ${d.items.map((l,i)=>`<tr><td><b>${esc(l.name||'—')}</b>${
          l.type==='url'?`<div style="color:var(--dim);font-size:11.5px">${esc(l.url||'')}</div>`:''}</td>
        <td>${esc(l.type)}</td><td>${esc(l.platform||'per line')}</td>
        <td>${num(l.added_count||0)}</td>
        <td>${l.owned_count!==undefined?`<div>${num(l.owned_count)}
          ${l.type==='psn'||l.type==='xbox'?'played titles':'library entries'}</div>`:''}
          ${l.last_sync?`<div class="help" style="margin:.2em 0;max-width:38ch;color:${l.last_sync.error?'var(--warn)':'var(--dim)'}">
            ${l.last_sync.error?esc(l.last_sync.error)
              :`Fetched ${num(l.last_sync.fetched||0)} · ${esc(fmtDateTime(l.last_sync.at||''))}`}</div>`:
              '<small class="help">Never synced</small>'}</td>
        <td><span class="dot ${l.enable!==false?'up':'down'}"></span></td>
        <td style="text-align:right"><div class="rowact">
          ${reconnectable.has(l.type)?`<button data-lreconnect="${i}">${l.type==='steam'&&!l.api_key?'Add API key':'Reconnect'}</button>`:''}
          <button data-ledit="${i}">Edit</button></div></td></tr>`).join('')}
      </tbody></table>`
      :'<div class="empty">No lists yet. Paste one, or connect an account, and let the clock do the asking.</div>'}
    <div class="card" style="margin-top:14px"><h3>Connect an account</h3>
      <p class="help">Connect a storefront to show its library in My games.</p>
      <div class="row" style="flex-wrap:wrap;gap:10px;margin:10px 0">
        <a class="btn" href="/api/v1/connect/steam"
           style="text-decoration:none">Sign in through Steam</a>
        <button class="btn ghost" data-token="gog">Connect GOG</button>
        <button class="btn ghost" data-token="epic">Connect Epic</button>
        <button class="btn ghost" data-token="ea">Connect EA</button>
        <button class="btn ghost" data-token="battlenet">Connect Battle.net</button>
        <button class="btn ghost" data-token="psn">Connect PlayStation</button>
        <button class="btn ghost" data-token="xbox">Connect Xbox</button>
        <button class="btn ghost" data-token="itchio">Connect itch.io</button>
        <button class="btn ghost" data-token="humble">Connect Humble</button>
        <button class="btn ghost" data-paste="amazon">Amazon / Prime</button>
        <button class="btn ghost" data-paste="ubisoft">Ubisoft</button>
      </div>
      <p class="help"><b>Steam</b> links your SteamID. Add a Steam Web API key in
        the list editor to sync owned games. <b>GOG</b> uses a public profile.
        <b>Amazon and Ubisoft</b> support a pasted library.</p>
      <div id="l-token"></div>
      <details class="adv"><summary>Advanced: Games installed on your gaming PC (CLI script &amp; local server scan)</summary>
      <h3 style="margin-top:12px">Games installed on your gaming PC</h3>
      <p class="help">A second route, useful alongside the above: every
        launcher writes a local library. Report it from the PC you play on
        using your ROMarr API key. Store passwords stay on that PC.</p>
      <pre style="font:12px/1.6 ui-monospace,Menlo,monospace;color:var(--dim);
        background:var(--bg);border:1px solid var(--line);border-radius:6px;
        padding:10px;white-space:pre-wrap">python scripts/connect_launchers.py --url ${location.origin}</pre>
      <div class="row" style="margin:8px 0">
        <button class="btn ghost" id="l-scan">Scan the ROMarr server</button>
        <span class="help" style="margin:0">Only useful if ROMarr runs on
          the machine you play on. Remote devices can report their own library with the command above.</span></div>
      <div id="l-noapi" style="color:var(--dim);font-size:12.5px"></div></details></div>`;

  const search=$('#l-owned-query'), provider=$('#l-owned-provider');
  const results=$('#l-owned-results');
  let mode='owned', offset=0, request=0, pending;
  const limit=50;
  const tabs=Array.from(document.querySelectorAll('[data-collection-view]'));

  async function showGames(){
    if(!current())return;
    const ticket=++request;
    const params=new URLSearchParams({q:search.value,offset:String(offset),limit:String(limit)});
    if(mode==='owned')params.set('provider',provider.value);
    else params.set('sort','name');
    const endpoint=mode==='owned'?'/api/v1/lists/owned':'/api/v1/game';
    const page=await j(endpoint+'?'+params).catch(()=>({error:'Could not load games'}));
    if(!current()||ticket!==request)return;

    if(mode==='owned'&&page.providers){
      const selected=provider.value;
      provider.innerHTML='<option value="">All storefronts</option>'+
        page.providers.map(x=>`<option value="${esc(x.id)}">${esc(x.name)} (${num(x.count)})</option>`).join('');
      provider.value=selected;
      $('#l-owned-sources').hidden=!page.sources.length&&!page.devices.length;
      $('#l-owned-source-status').innerHTML=page.sources.map(source=>{
        const detail=source.failed?'Sync failed · showing the last saved titles'
          :source.cached_legacy?'Saved titles · sync to refresh'
          :'Last synced '+fmtDateTime(source.at);
        return `<p class="help"><b>${esc(source.label)}</b> · ${num(source.count)} titles · ${esc(detail)}</p>`;
      }).join('')+page.devices.map(device=>
        `<p class="help"><b>${esc(device.name)}</b> · ${num(device.count)} titles reported · ${esc(fmtDateTime(device.at))}</p>`).join('');
    }
    if(page.loading){
      results.textContent=page.message||'Reading the ROM library…';
      pending=setTimeout(showGames,3000);
      return;
    }
    if(page.error&&!Array.isArray(page.items)){
      results.textContent=page.error;
      return;
    }
    const games=page.items||[];
    if(!games.length&&offset>0){
      offset=Math.max(0,Math.floor((page.total-1)/limit)*limit);
      showGames();
      return;
    }
    if(!games.length){
      results.textContent=search.value||(mode==='owned'&&provider.value)?'No matching games.'
        :mode==='owned'?'Connect a storefront below or sync an existing account to see its games.'
        :'No ROMs found in the linked libraries.';
      return;
    }
    const rows=games.map(game=>{
      if(mode==='roms')return `<tr><td><a href="${esc(gameHref(game.platform_slug||game.platform,game.id,game.name,game.source,game.library_id))}">${esc(game.name)}</a></td>
        <td>${esc(game.platform||'—')}</td><td>${esc(game.source||'ROM library')}</td></tr>`;
      const steamId=game.provider==='steam'&&/^[1-9][0-9]{0,9}$/.test(game.store_id||'')?game.store_id:'';
      const installed=game.installed_on?.length?`<small class="help" style="display:block">Installed on ${esc(game.installed_on.join(', '))}</small>`:'';
      const basis={activity:'Played',reported:'Reported by device'}[game.basis];
      return `<tr><td>${esc(game.name)}${installed|| (basis?` <small class="help">${basis}</small>`:'')}</td>
        <td>${esc(game.provider_label)}</td><td>${steamId?`
          <div class="rowact"><a class="btn ghost" href="steam://install/${steamId}">Install here</a>
          <a class="btn ghost" href="steam://rungameid/${steamId}">Play in Steam</a></div>`:esc(game.sources.join(', '))}</td></tr>`;
    }).join('');
    results.innerHTML=`<p class="help">${num(offset+1)}–${num(offset+games.length)} of ${num(page.total)}
      ${mode==='roms'&&page.partial?' · '+esc(page.scan_message||'Library read is incomplete'):
        mode==='roms'&&page.scan?.running?' · Updating the library. Showing the last complete scan.':
        mode==='roms'&&page.error?' · Showing the last complete scan. '+esc(page.scan_message||page.error):''}</p>
      ${mode==='owned'&&games.some(game=>game.provider==='steam'&&game.store_id)?'<p class="help">Steam opens on this device and lets you choose the install drive.</p>':''}
      <div style="overflow-x:auto"><table><thead><tr><th>Game</th><th>${mode==='owned'?'Storefront':'Platform'}</th>
      <th>${mode==='owned'?'Account or action':'Library'}</th></tr></thead><tbody>${rows}</tbody></table></div>
      <div class="row" style="margin-top:12px">
        <button class="btn ghost" id="l-owned-prev" ${offset?'':'disabled'}>Previous</button>
        <button class="btn ghost" id="l-owned-next" ${offset+games.length<page.total?'':'disabled'}>Next</button>
      </div>`;
    const prev=$('#l-owned-prev'), next=$('#l-owned-next');
    const navigate=delta=>{
      prev.disabled=true;
      next.disabled=true;
      offset=Math.max(0,offset+delta);
      showGames();
    };
    prev.onclick=()=>navigate(-limit);
    next.onclick=()=>navigate(limit);
  }
  function restartSearch(delay=0){
    clearTimeout(pending);
    request++;
    offset=0;
    pending=setTimeout(showGames,delay);
  }
  document.querySelectorAll('[data-frontend]').forEach(link=>link.onclick=event=>{
    const params=new URLSearchParams({format:link.dataset.frontend,
      path_from:$('#l-export-from').value.trim(),path_to:$('#l-export-to').value.trim()});
    if(Boolean(params.get('path_from'))!==Boolean(params.get('path_to'))){
      event.preventDefault();toast('Enter both library paths');return;
    }
    link.href='/api/v1/frontend/export?'+params;
  });
  search.oninput=()=>restartSearch(200);
  provider.onchange=()=>restartSearch();
  tabs.forEach(tab=>tab.onclick=()=>{
    mode=tab.dataset.collectionView;
    tabs.forEach(button=>{
      const selected=button===tab;
      button.classList.toggle('ghost',!selected);
      button.setAttribute('aria-pressed',String(selected));
    });
    provider.hidden=mode!=='owned';
    $('#l-owned-sources').hidden=true;
    $('#l-owned-browse').hidden=mode==='owned';
    $('#l-frontend').hidden=mode==='owned';
    results.textContent='Loading your games…';
    restartSearch();
  });
  showGames();

  const collector=$('#l-free-collector'), offers=$('#l-free-offers');
  let offerRequest=0;
  collector.onclick=async()=>{
    const ticket=++offerRequest;
    const open=offers.hidden;
    collector.setAttribute('aria-expanded',String(open));
    collector.textContent=open?'Hide offers':'Show offers';
    offers.hidden=!open;
    if(!open)return;
    offers.textContent='Checking giveaways…';
    const data=await j('/api/v1/lists/offers').catch(()=>({error:'Could not load giveaways'}));
    if(!current()||offers.hidden||ticket!==offerRequest)return;
    offers.innerHTML=`<p class="help">Sign in to Epic and choose <b>Get</b> on the game page.
      ${data.region?'Showing offers for '+esc(data.region)+'.':''}</p>
      ${data.error?'<p class="help">'+esc(data.error)+'</p>':''}
      ${giveawayRows(data.items||[],'active')}
      <div class="row" style="flex-wrap:wrap">
        <a class="btn ghost" href="#calendar/giveaways">Giveaway calendar</a>
        ${(data.claim_pages||[]).map(store=>
          `<a class="btn ghost" href="${esc(store.url)}" target="_blank" rel="noopener noreferrer">Browse ${esc(store.provider)} offers ↗</a>`).join('')}
      </div>`;
  };

  document.querySelectorAll('[data-paste]').forEach(b=>b.onclick=async()=>{
    const s=await j('/api/v1/connect/sources').catch(()=>({paste_sources:{}}));
    const spec=(s.paste_sources||{})[b.dataset.paste];
    if(!spec){toast('Unknown store');return;}
    window.open(spec.open,'_blank','noopener');
    toast(spec.how);
    editList({type:'paste',provider:b.dataset.paste,name:spec.label+' library'});
  });
  async function connectStore(type,item){
    const s=await j('/api/v1/connect/sources').catch(()=>({token_sources:{}}));
    if(!current()||document.querySelector('.modal'))return;
    const spec=(s.token_sources||{})[type];
    if(!spec){toast('Could not load the connection instructions');return;}
    const m=document.createElement('div');
    m.className='modal';
    m.innerHTML=`<div class="box">
      <h3>${item?'Reconnect':'Connect'} ${esc(spec.label)}</h3>
      <div class="sub">${esc(spec.how)}</div>
      <p><a class="btn ghost" href="${esc(spec.open)}" target="_blank" rel="noopener noreferrer">Open ${esc(spec.label)} sign-in or key page ↗</a></p>
      <div class="field"><label for="tok-v">Paste the credential</label>
        <textarea id="tok-v" rows="3" autocomplete="off" spellcheck="false"
          style="width:100%;resize:vertical"></textarea>
      </div>
      <div id="testline" role="status"></div>
      <div class="foot">
        <button class="btn ghost sp" data-close>Cancel</button>
        <button class="btn" id="tok-save">${item?'Verify and reconnect':'Connect'}</button>
      </div></div>`;
    document.body.append(m);
    const onNavigate=()=>{if(!current())m.remove();};
    window.addEventListener('hashchange',onNavigate,{once:true});
    const dismiss=()=>{window.removeEventListener('hashchange',onNavigate);m.remove();};
    m.onclick=e=>{if(e.target===m||e.target.dataset.close!==undefined)dismiss();};
    const input=m.querySelector('#tok-v'), button=m.querySelector('#tok-save');
    input.focus();
    let savedId=item?.id;
    button.onclick=async()=>{
      if(!current()||!m.isConnected){dismiss();return;}
      const value=input.value.trim();
      if(!value){toast('Paste the credential first');return;}
      const line=(ok,msg)=>{
        const el=m.querySelector('#testline');
        el.className='testline '+(ok?'ok':'bad');el.textContent=msg;
      };
      const post=(url,data)=>j(url,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(data)});
      button.disabled=true;
      line(true,'Checking the library…');
      try{
        if(item){
          const result=await post('/api/v1/importlist/reconnect',{id:item.id,credential:value});
          if(!current()||!m.isConnected)return;
          if(!result.ok){line(false,result.error||'Could not reconnect');return;}
          dismiss();toast(`${spec.label} reconnected · ${num(result.fetched)} titles fetched`);go('lists');
        }else{
          const saved=await post('/api/v1/importlist',{id:savedId,name:spec.label+' library',type,
            platform:'',enable:true,[spec.field]:value});
          if(!current()||!m.isConnected)return;
          if(saved.error){line(false,saved.error);return;}
          savedId=saved.id;
          const result=await post('/api/v1/command',{name:'ListSync'});
          if(!current()||!m.isConnected)return;
          const failed=(result.failures||[]).find(row=>row.id===saved.id);
          if(failed||result.busy||result.error){line(false,failed?.reason||result.error||result.message);return;}
          dismiss();toast('Connected '+spec.label);go('lists');
        }
      }catch{
        if(current()&&m.isConnected)line(false,'Could not verify the connection. Try again.');
      }finally{
        button.disabled=false;
      }
    };
  }
  document.querySelectorAll('[data-token]').forEach(b=>b.onclick=()=>{
    const type=b.dataset.token;
    const item=reconnectable.has(type)?d.items.find(row=>row.type===type):undefined;
    connectStore(type,item);
  });
  document.querySelectorAll('[data-lreconnect]').forEach(b=>b.onclick=()=>{
    const item=d.items[Number(b.dataset.lreconnect)];
    connectStore(item.type,item);
  });
  j('/api/v1/importlist/schema').then(s=>{
    const el=$('#l-noapi'); if(!el) return;   // page may have changed
    const rows=Object.entries(s.no_api||{});
    el.innerHTML=rows.map(([store,why])=>
      `<p style="margin:6px 0"><b>${esc(store)}</b> — ${esc(why)}</p>`).join('');
  }).catch(()=>{});
  const scanBtn=$('#l-scan');
  if(scanBtn) scanBtn.onclick=async()=>{
    scanBtn.disabled=true; scanBtn.textContent='Scanning…';
    const r=await j('/api/v1/launchers/connect',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({report:true})}).catch(()=>({error:'Could not scan the ROMarr server'}));
    toast(r.error||r.message||'Done');
    if(r.ok) go('lists'); else { scanBtn.disabled=false; scanBtn.textContent='Scan the ROMarr server'; }
  };
  $('#l-add').onclick=()=>editList({type:'paste'});
  $('#l-sync').onclick=async e=>{
    e.target.disabled=true; e.target.textContent='Syncing…';
    const r=await j('/api/v1/command',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({name:'ListSync'})});
    toast(r.message||'Synced'); go('lists'); refreshCounts();
  };
  document.querySelectorAll('[data-ledit]').forEach(b=>b.onclick=()=>
    editList(d.items[Number(b.dataset.ledit)]));
};

function editList(item){
  if(document.querySelector('.modal'))return;
  const isNew=!item.id;
  const kind=item.type||'paste';
  const types={paste:'Pasted list',url:'List at a URL',steam:'Steam library / wishlist',
    gog:'GOG profile',xbox:'Xbox (OpenXBL)',psn:'PlayStation (NPSSO)',itchio:'itch.io purchases',
    epic:'Epic Games',ea:'EA',battlenet:'Battle.net',humble:'Humble Bundle'};
  const m=document.createElement('div');
  m.className='modal';
  m.innerHTML=`<div class="box">
    <h3>${isNew?'Add':'Edit'} Import List</h3>
    <div class="sub">One title per line. '# comments', ranking numbers and
      'Title&nbsp;&rarr;tab&larr;&nbsp;platform' lines are understood.</div>
    <div class="field"><label>Name</label>
      <input type="text" data-f="name" value="${esc(item.name||'')}"></div>
    <div class="field"><label>Type</label>
      <select data-f="type">
        ${Object.entries(types).map(([id,label])=>`<option value="${id}"${kind===id?' selected':''}>${esc(label)}</option>`).join('')}
      </select></div>
    <div class="field"><label>Default platform</label>
      <select data-f="platform"><option value="">Named per line</option>
        ${PLATFORMS.map(p=>`<option value="${esc(p.slug)}"${
          item.platform===p.slug?' selected':''}>${esc(p.name)}</option>`).join('')}
      </select></div>
    <div class="field" data-lt="url" style="${item.type==='url'?'':'display:none'}">
      <label>URL</label>
      <input type="text" data-f="url" value="${esc(item.url||'')}"
        placeholder="https://example.org/top-100.txt"></div>
    <div data-lt="steam" style="${item.type==='steam'?'':'display:none'}">
      <div class="field"><label>SteamID (64-bit)</label>
        <input type="text" data-f="steam_id" value="${esc(item.steam_id||'')}"
          placeholder="76561198000000000"></div>
      <div class="field"><label>Web API key</label>
        <input type="password" data-f="api_key" autocomplete="new-password"
          value="${esc(item.api_key||'')}"
          placeholder="steamcommunity.com/dev/apikey"></div>
      <div class="field"><label>Source</label>
        <select data-f="source">
          <option value="owned"${item.source!=='wishlist'?' selected':''}>Owned games</option>
          <option value="wishlist"${item.source==='wishlist'?' selected':''}>Wishlist</option>
        </select></div>
      <p class="help">For owned games, set Game Details to Public and add your Web API key.
        Leave Default platform blank to keep the store library separate from Wanted.</p></div>
    <div class="field" data-lt="gog" style="${item.type==='gog'?'':'display:none'}">
      <label>GOG username</label>
      <input type="text" data-f="gog_username" value="${esc(item.gog_username||'')}"
        placeholder="a public gog.com profile name"></div>
    <div data-lt="xbox" style="${item.type==='xbox'?'':'display:none'}">
      <div class="field"><label>OpenXBL API key</label>
        <input type="password" data-f="openxbl_key" autocomplete="new-password"
          value="${esc(item.openxbl_key||'')}" placeholder="sign in once at xbl.io"></div>
      <p class="help">Pulls your title history &mdash; every game the account
        has played. Microsoft exposes no purchase list to anyone, so played
        IS the practical library.</p></div>
    <div data-lt="psn" style="${item.type==='psn'?'':'display:none'}">
      <div class="field"><label>NPSSO token</label>
        <input type="password" data-f="npsso" autocomplete="new-password"
          value="${esc(item.npsso||'')}"
          placeholder="from ca.account.sony.com/api/authz/v3/ssocookie"></div>
      <p class="help">Sign in at playstation.com, then open the ssocookie URL
        above and copy the token. It expires every couple of months; when a
        sync fails, grab a fresh one.</p></div>
    <div class="field" data-lt="itchio" style="${item.type==='itchio'?'':'display:none'}">
      <label>itch.io API key</label>
      <input type="password" data-f="itchio_key" autocomplete="new-password"
        value="${esc(item.itchio_key||'')}"
        placeholder="itch.io/user/settings/api-keys"></div>
    ${[['epic','epic_code','Authorization code'],['ea','ea_token','Access token'],
       ['battlenet','battlenet_json','Games and subscriptions JSON'],['humble','humble_cookie','Session value']]
      .map(([type,field,label])=>`<div class="field" data-lt="${type}"${kind===type?'':' hidden'}>
        <label>${label}</label>
        <textarea data-f="${field}" rows="2" autocomplete="off" spellcheck="false"
          placeholder="${item[field]?'Saved. Leave blank to keep it.':'Paste from the store connection page'}"></textarea></div>`).join('')}
    <div data-lt="paste"${kind==='paste'?'':' hidden'}>
      <div class="field"><label>Storefront</label><select data-f="provider">
        <option value="">None · import list</option>
        ${[['amazon','Amazon Games'],['ubisoft','Ubisoft Connect']].map(([id,label])=>
          `<option value="${id}"${item.provider===id?' selected':''}>${label}</option>`).join('')}
      </select></div>
      <div class="field"><label>Titles</label>
        <textarea data-f="content" rows="10" style="width:100%;resize:vertical">${esc(item.content||'')}</textarea></div>
    </div>
    <label class="check"><input type="checkbox" data-f="enable"
      ${item.enable!==false?'checked':''}><span>Enabled</span></label>
    ${(item.unmatched||[]).length?`<details style="margin-top:10px">
      <summary class="help" style="margin:0;cursor:pointer">
        ${item.unmatched.length} title(s) kept aside — no ROM platform.
        These are your modern store games; ROMarr acquires ROMs, so they
        wait here rather than pretending to be cartridges.</summary>
      <div style="color:var(--dim);font-size:12px;max-height:180px;
        overflow:auto;margin-top:6px">${item.unmatched.map(esc).join('<br>')}
      </div></details>`:''}
    <div id="testline"></div>
    <div class="foot">
      <button class="btn ghost" id="l-preview">Preview</button>
      ${isNew?'':'<button class="btn danger" id="l-del">Delete</button>'}
      <button class="btn ghost sp" data-close>Cancel</button>
      <button class="btn" id="l-save">Save</button>
    </div></div>`;
  document.body.append(m);
  enhancePlatformSelect(m.querySelector('[data-f="platform"]'));
  m.onclick=e=>{ if(e.target===m||e.target.dataset.close!==undefined) closeModal(); };
  m.querySelector('[data-f=type]').onchange=e=>{
    m.querySelectorAll('[data-lt]').forEach(el=>{
      el.hidden=el.dataset.lt!==e.target.value;
      el.style.display=el.hidden?'none':'';
    });
  };
  const payload=()=>({...readForm(), id:item.id});
  const line=(ok,msg)=>{
    m.querySelector('#testline').className='testline '+(ok?'ok':'bad');
    m.querySelector('#testline').textContent=msg;
  };
  m.querySelector('#l-preview').onclick=async e=>{
    e.target.disabled=true; line(true,'Reading…');
    const r=await j('/api/v1/importlist/preview',{method:'POST',
      headers:{'content-type':'application/json'},body:JSON.stringify(payload())});
    if(r.error){ line(false,r.error); }
    else{
      const unresolved=r.items.filter(x=>x.unresolved).length;
      line(!unresolved,`${r.total} title(s)`
        +(unresolved?`, ${unresolved} with no resolvable platform`:'')
        +(r.total?` — first: ${r.items[0].game}`:''));
    }
    e.target.disabled=false;
  };
  m.querySelector('#l-save').onclick=async()=>{
    const saved=await j('/api/v1/importlist',{method:'POST',
      headers:{'content-type':'application/json'},body:JSON.stringify(payload())})
      .catch(()=>({error:'Could not save the list'}));
    if(saved.error){line(false,saved.error);return;}
    closeModal(); toast('Saved'); go('lists');
  };
  const del=m.querySelector('#l-del');
  if(del) del.onclick=async()=>{
    if(!confirm(`Remove ${item.name||'this list'}?`)) return;
    await fetch(`/api/v1/importlist/${item.id}`,{method:'DELETE'});
    closeModal(); toast('Removed'); go('lists');
  };
}

let DISC={mode:'library',shelf:'top-rated',genre:'',platform:'',sort:'popular',q:''};
RENDER.discover=async()=>{
  // Two sources, and the local one is the default because it works with
  // nothing configured: your own library already carries genres, ratings
  // and years. The storefront shelves need a metadata API key.
  const mine=DISC.mode==='library';
  const libTabs=[['top-rated','Top rated'],['recent','Newest'],
                 ['recently-added','Just added'],['hidden-gems','Hidden gems'],
                 ['multiplayer','Multiplayer'],['anniversary','On this day'],
                 ['by-genre','Genre'],['by-franchise','Franchise'],
                 ['by-company','Company']];
  const webTabs=[['popular','Popular'],['new','New releases'],['upcoming','Upcoming'],
                 ['platform','By platform'],['scene','Scene releases']];
  const tabs=mine?libTabs:webTabs;
  if(mine&&!libTabs.some(t=>t[0]===DISC.shelf)) DISC.shelf='top-rated';
  if(!mine&&!webTabs.some(t=>t[0]===DISC.shelf)) DISC.shelf='popular';
  $('#page').innerHTML=`<div class="row" style="margin-bottom:10px;gap:6px;flex-wrap:wrap">
      <button class="btn ${mine?'':'ghost'}" data-mode="library">My library</button>
      <button class="btn ${mine?'ghost':''}" data-mode="web">New releases (web)</button>
      <span style="flex:1"></span>
      ${tabs.map(([k,l])=>`<button class="btn ${k===DISC.shelf?'':'ghost'}"
        data-shelf="${k}" style="padding:4px 10px;font-size:12px">${l}</button>`).join('')}
    </div>
    <div id="d-saved" class="row" style="margin-bottom:10px;gap:6px;flex-wrap:wrap"></div>
    <div id="d-genres" style="margin-bottom:10px"></div>
    <div id="d-out"><div class="empty">Browsing…</div></div>`;
  discoverSavedBar();
  document.querySelectorAll('[data-mode]').forEach(b=>b.onclick=()=>{
    DISC.mode=b.dataset.mode; go('discover');});
  document.querySelectorAll('[data-shelf]').forEach(b=>b.onclick=()=>{
    DISC.shelf=b.dataset.shelf; go('discover');});

  if(mine){
    const d=await j(`/api/v1/discover/library?shelf=${encodeURIComponent(DISC.shelf)}`
      +`&value=${encodeURIComponent(DISC.genre)}&limit=60`)
      .catch(()=>({items:[]}));
    // The chip row belongs to the shelf being browsed — genres while you are
    // browsing franchises is a row of buttons that do nothing.
    const facet={'by-genre':['genre','a metadata scan'],
                 'by-franchise':['franchise','a metadata scan'],
                 'by-company':['company','a metadata scan']}[DISC.shelf];
    if(facet){
      $('#d-genres').innerHTML=(d.facet||[]).map(g=>
        `<button class="btn ${DISC.genre===g?'':'ghost'}" data-dgenre="${esc(g)}"
          style="padding:3px 9px;font-size:12px;margin:0 4px 4px 0">${esc(g)}</button>`).join('')
        ||`<span class="help" style="margin:0">No ${facet[0]} known yet — your
            library server fills these in when it identifies a game.</span>`;
      document.querySelectorAll('[data-dgenre]').forEach(b=>b.onclick=()=>{
        DISC.genre=b.dataset.dgenre; go('discover');});
    }
    const items=d.items||[];
    if(!items.length){
      $('#d-out').innerHTML=`<div class="empty">${esc(d.error
        ||(facet&&!DISC.genre?`Pick a ${facet[0]} above.`
           :'Nothing on this shelf yet.'))}</div>`;
      return;
    }
    // Whatever the shelf is sorted on is what the subtitle leads with, so a
    // "Just added" grid is not a wall of tiles with no dates on them.
    const sub=g=>DISC.shelf==='recently-added'?(g.added||'')
      :DISC.shelf==='anniversary'?(g.released||'')
      :(g.year?String(g.year):'');
    $('#d-out').innerHTML=`<p class="help">${fmt(d.total)} game(s) on this
        shelf, from your own library's metadata — no API key involved.</p>
      <div class="grid">${items.map(g=>`<div class="tile">
        <div class="art" style="background-image:url('${esc(g.cover_url||'')}')"></div>
        <div class="nm">${esc(g.title)}</div>
        <div class="pf">${esc(g.platform||'')}${sub(g)?' · '+esc(sub(g)):''}${
          g.rating?' · ★'+g.rating:''}${
          g.players&&g.players!=='1'?' · '+esc(g.players)+'p':''}</div>
        <div class="pf" style="padding-top:0;opacity:.75">${esc(
          (g.franchises||[]).concat(g.genres||[]).slice(0,2).join(' · '))}</div>
        </div>`).join('')}</div>`;
    return;
  }

  if(DISC.shelf==='platform'){await discoverPlatform();return;}
  if(DISC.shelf==='scene'){await discoverScene();return;}
  const d=await j('/api/v1/discover?shelf='+DISC.shelf).catch(()=>({items:[]}));
  const shelf=DISC.shelf;
  if(!d.items||!d.items.length){
    // Whatever the server says is missing, verbatim. It knows which
    // providers are configured and which credential is blank; a fixed line
    // here naming one provider is how somebody with a working IGDB setup
    // gets told to go and register for RAWG.
    $('#d-out').innerHTML=`<div class="empty">${esc(d.error||'Nothing to show.')}</div>`;
    return;
  }
  const src=d.provider_label||'a metadata provider';
  const requestable=g=>(g.platforms||[]).filter(p=>
    PLATFORMS.some(x=>x.name.toLowerCase()===String(p).toLowerCase()
      ||x.slug===String(p).toLowerCase()));
  // Every tile carries where it came from. These sit one button away from
  // the library grid, which looks identical, and a shelf that lets a
  // catalogue entry pass for a game you own is worse than an empty page.
  $('#d-out').innerHTML=`<p class="help">${fmt(d.items.length)} title(s) from
      ${esc(src)}'s catalogue — not rows in your library. Request adds one to
      Wanted.</p>
    <div class="grid">${d.items.map((g,i)=>{
    const plats=requestable(g);
    return `<div class="tile">
      <div class="art" style="background-image:url('${esc(g.cover_url||'')}')"></div>
      <div class="nm">${esc(g.title)}</div>
      <div class="pf">${esc(g.released||'')}${g.rating?' · ★'+g.rating.toFixed(1):''}</div>
      <div class="pf" style="padding-top:0;opacity:.7">via ${esc(g.source||src)}</div>
      ${plats.length?`<div class="rowact" style="margin-top:4px">
        <button data-dreq="${i}">Request</button></div>`
        :`<div class="pf" style="opacity:.6">no retro platform</div>`}</div>`;
  }).join('')}</div>
  <p class="help" style="margin-top:10px">Request shows only for games on a
    platform ROMarr models — the scorer takes it from there, DAT
    verification included.</p>`;
  document.querySelectorAll('[data-dreq]').forEach(b=>b.onclick=async()=>{
    const g=d.items[Number(b.dataset.dreq)];
    const plats=requestable(g);
    const pick=plats.length===1?plats[0]
      :prompt('Which platform?\n'+plats.join(', '), plats[0]);
    if(!pick) return;
    const match=PLATFORMS.find(x=>x.name.toLowerCase()===String(pick).toLowerCase()
      ||x.slug===String(pick).toLowerCase());
    if(!match){toast('Unknown platform');return;}
    b.disabled=true; b.textContent='Requesting…';
    const r=await j('/api/request',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({game:g.title,platform:match.slug})});
    b.textContent=r.ok?'Grabbed':'Wanted';
    toast(r.ok?`Grabbed ${r.release}`:(r.error||'Added to Wanted'));
    refreshCounts();
  });
};

// Scene release dates from xREL.to (competitor gap map #8). No API key; the
// server fetches on demand and caches for 30 minutes.
async function discoverScene(){
  const version=pageVersion;
  const current=()=>activePage==='discover'&&pageVersion===version;
  const d=await j('/api/v1/discover/scene?limit=100').catch(()=>({items:[],error:'Could not reach ROMarr.'}));
  if(!current()) return;
  const items=d.items||[];
  if(!items.length){
    $('#d-out').innerHTML=`<div class="empty">${esc(d.error||'No game or console releases in the latest xREL.to list.')}</div>`;
    return;
  }
  const label={library:'In library',downloading:'Downloading',monitored:'Wanted',unmonitored:'Wishlist'};
  const plat=s=>(PLATFORMS.find(x=>x.slug===s)||{}).name||'';
  $('#d-out').innerHTML=`<p class="help">${fmt(items.length)} scene release(s) from
      ${esc(d.source||'xREL.to')}${d.fetched_at?', fetched '+esc(d.fetched_at.replace('T',' ').slice(0,16))+' UTC':''}.
      Release names and dates only: nothing is downloaded until you search.${d.error?' '+esc(d.error):''}</p>
    <table><thead><tr><th>Release</th><th>Game</th><th>Platform</th><th>Pre</th><th></th></tr></thead><tbody>
    ${items.map((r,i)=>`<tr>
      <td style="word-break:break-all">${esc(r.release)}${r.fix?' <span class="pill">fix</span>':''}</td>
      <td>${esc(r.title)}</td>
      <td>${esc(plat(r.platform)||(r.kind==='console'?'Console':''))}</td>
      <td>${esc((r.released||'').replace('T',' ').slice(0,16))}</td>
      <td>${r.state?esc(label[r.state]||''):r.platform?`<button class="btn ghost" data-scene="${i}" style="padding:2px 8px;font-size:12px">Search</button>`:''}</td>
    </tr>`).join('')}</tbody></table>`;
  document.querySelectorAll('[data-scene]').forEach(b=>b.onclick=()=>{
    const r=items[Number(b.dataset.scene)];
    go('search');$('#s-name').value=r.title;$('#s-plat').value=r.platform;
    $('#s-plat').dispatchEvent(new Event('change'));$('#s-go').click();
  });
}

// Saved filters: a named set of Discover choices, kept server-side so it
// follows the user to another browser. Applying one only sets DISC and
// redraws; the server already checked every field against known values.
async function discoverSavedBar(){
  const version=pageVersion;
  const box=$('#d-saved');
  if(!box) return;
  const d=await j('/api/v1/discover/saved').catch(()=>({items:[],max:20}));
  if(activePage!=='discover'||pageVersion!==version) return;
  const items=d.items||[];
  const same=f=>['mode','shelf','genre','platform','sort','q'].every(k=>(f[k]||'')===(DISC[k]||''));
  box.innerHTML=`<span class="muted" style="font-size:12px">Saved:</span>
    ${items.length?items.map((f,i)=>`<span class="row" style="gap:2px">
      <button class="btn ${same(f)?'':'ghost'}" data-dsaved="${i}" style="padding:3px 9px;font-size:12px">${esc(f.name)}</button>
      <button class="btn ghost" data-ddel="${i}" title="Delete ${esc(f.name)}" aria-label="Delete ${esc(f.name)}" style="padding:3px 6px;font-size:12px">×</button></span>`).join('')
      :'<span class="muted" style="font-size:12px">none yet</span>'}
    <button class="btn ghost" id="d-save" style="padding:3px 9px;font-size:12px"${items.length>=(d.max||20)?' disabled':''}>Save this view</button>`;
  box.querySelectorAll('[data-dsaved]').forEach(b=>b.onclick=()=>{
    const f=items[+b.dataset.dsaved];
    Object.assign(DISC,{mode:f.mode,shelf:f.shelf,genre:f.genre||'',
      platform:f.platform||'',sort:f.sort||'popular',q:f.q||''});
    go('discover');
  });
  const post=async body=>{
    const r=await fetch('/api/v1/discover/saved',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    const out=await r.json().catch(()=>({}));
    if(!r.ok){toast(out.error||'Could not save the filter');return false;}
    return true;
  };
  box.querySelectorAll('[data-ddel]').forEach(b=>b.onclick=async()=>{
    const f=items[+b.dataset.ddel];
    if(await post({name:f.name,delete:true})) discoverSavedBar();
  });
  $('#d-save').onclick=async()=>{
    const name=(prompt('Name this Discover view')||'').trim();
    if(!name) return;
    const {mode,shelf,genre,platform,sort,q}=DISC;
    if(await post({name,filter:{mode,shelf,genre,platform,sort,q}})) discoverSavedBar();
  };
}

// One platform's whole catalogue (issue #238): pick a system, sort it,
// search inside it, and add games without leaving the page. Every row is about
// a platform ROMarr files, so each says whether it is already yours.
async function discoverPlatform(){
  const version=pageVersion;
  const current=()=>activePage==='discover'&&pageVersion===version;
  const sorts=[['popular','Popular'],['released','Release date'],['rating','Rating'],['name','A–Z']];
  const stateLabel={library:'In library',downloading:'Downloading',
                    monitored:'Wanted',unmonitored:'Wishlist'};
  $('#d-genres').innerHTML=`<div class="row" style="gap:6px;flex-wrap:wrap">
      <select id="dp-plat"><option value="">Choose a platform…</option>${
        PLATFORMS.map(x=>`<option value="${esc(x.slug)}" ${x.slug===DISC.platform?'selected':''}>${esc(x.name)}</option>`).join('')}</select>
      <select id="dp-sort">${sorts.map(([k,l])=>`<option value="${k}" ${k===DISC.sort?'selected':''}>${l}</option>`).join('')}</select>
      <input id="dp-q" placeholder="Search this platform" value="${esc(DISC.q)}" style="min-width:200px">
      <button class="btn ghost" id="dp-go">Search</button></div>`;
  const rerun=()=>{
    DISC.platform=$('#dp-plat').value; DISC.sort=$('#dp-sort').value;
    DISC.q=$('#dp-q').value.trim(); go('discover');
  };
  $('#dp-plat').onchange=rerun; $('#dp-sort').onchange=rerun; $('#dp-go').onclick=rerun;
  $('#dp-q').onkeydown=e=>{if(e.key==='Enter')rerun();};
  if(!DISC.platform){
    $('#d-out').innerHTML='<div class="empty">Choose a platform to browse its games.</div>';
    return;
  }
  const items=[];
  // Game titles with a save in flight, and whether a page is loading: both
  // survive redraws, so a rebuilt button cannot send the same request twice.
  const saving=new Set();
  let page=0, providerLabel='', providerType='', more=false, loading=false, pageError='';
  const tile=(g,i)=>{
    const st=g.state||'';
    const href=gameHref(DISC.platform,'',g.title);
    const busy=saving.has(g.title)?' disabled':'';
    return `<div class="tile">
      <a href="${esc(href)}"><div class="art" style="background-image:url('${esc(g.cover_url||'')}')"></div></a>
      <div class="nm" title="${esc(g.summary||'')}">${esc(g.title)}</div>
      <div class="pf">${esc((g.released||'').slice(0,4))}${g.rating?' · ★'+Number(g.rating).toFixed(1):''}</div>
      ${st?`<div class="pf" style="padding-top:0"><span class="pill">${esc(stateLabel[st]||st)}</span></div>`
        :`<div class="rowact" style="margin-top:4px">
          <button data-dpadd="${i}" data-search="1"${busy}>${busy?'Saving…':'Want + search'}</button>
          <button data-dpadd="${i}" data-search="0"${busy}>Wishlist</button></div>`}</div>`;
  };
  const draw=()=>{
    $('#d-out').innerHTML=`<p class="help">${fmt(items.length)} game(s) from
        ${esc(providerLabel||'a metadata provider')}'s catalogue for this platform.
        Badges show what is already in your library or Wanted.</p>
      <div class="grid">${items.map(tile).join('')}</div>
      ${pageError?`<p class="help" role="alert">${esc(pageError)}</p>`:''}
      ${more?`<div class="row" style="margin-top:10px"><button class="btn ghost" id="dp-more"${loading?' disabled':''}>${
        loading?'Loading…':pageError?'Try again':'Load more'}</button></div>`:''}`;
    document.querySelectorAll('[data-dpadd]').forEach(b=>b.onclick=async()=>{
      const g=items[Number(b.dataset.dpadd)], search=b.dataset.search==='1';
      if(!g||saving.has(g.title))return;
      saving.add(g.title); draw();
      const r=await j('/api/v1/wanted/add',{method:'POST',
        headers:{'content-type':'application/json'},
        body:JSON.stringify({game:g.title,platform:DISC.platform,monitored:search,search})})
        .catch(()=>({ok:false,error:'Could not save'}));
      saving.delete(g.title);
      refreshCounts();
      if(!current())return;
      if(r.ok)g.state=r.state||(search?'monitored':'unmonitored');
      toast(r.ok?(r.search?.ok?'Download started':search?'No release yet; monitoring is on':'Saved to wishlist')
        :(r.error||'Could not save'));
      draw();
    });
    const btn=$('#dp-more'); if(btn) btn.onclick=load;
  };
  const load=async()=>{
    if(loading)return;
    loading=true; if(items.length)draw();
    const d=await j('/api/v1/discover/platform?platform='+encodeURIComponent(DISC.platform)
      +'&sort='+encodeURIComponent(DISC.sort)+'&q='+encodeURIComponent(DISC.q)
      +'&page='+(page+1)+'&limit=40'
      +(providerType?'&provider='+encodeURIComponent(providerType):''))
      .catch(()=>({items:[],error:'Browse failed'}));
    loading=false;
    if(!current())return;
    const rows=d.items||[];
    if(!rows.length){
      if(!items.length){
        $('#d-out').innerHTML=`<div class="empty">${esc(d.error||'Nothing to show.')}</div>`;
        return;
      }
      // Keep what is loaded and offer the same page again.
      pageError=d.error||'The next page did not load.';
      if(!d.error)more=false;
      draw();
      return;
    }
    page+=1; pageError='';
    providerLabel=d.provider_label||providerLabel;
    providerType=providerType||d.provider||'';
    items.push(...rows);
    more=!!d.has_more;
    draw();
  };
  $('#d-out').innerHTML='<div class="empty">Browsing…</div>';
  await load();
}

RENDER.peers=async()=>{
  const d=await j('/api/v1/peer').catch(()=>({peers:[]}));
  const list=d.peers||[];
  const hx=await j('/api/v1/hashes').catch(()=>({count:0}));
  const scopeLabel={none:'Nothing',platforms:'Named platforms only',
    verified:'Verified dumps only',libraries:'Chosen libraries only',all:'Everything'};
  const accessLabel={catalogue:'See titles only',stream:'Play here',
    fetch:'Download from me'};
  $('#page').innerHTML=`<div class="card">
      <div class="row" style="justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:6px">
        <h3 style="margin:0">Friends &amp; Library Peering</h3>
        <div class="row" style="gap:8px;flex-wrap:wrap">
          <button class="btn" id="p-invite">Invite Friend</button>
          <button class="btn ghost" id="p-redeem">Redeem Invite</button>
          <button class="btn ghost" id="p-romm">Add RomM Server</button>
        </div>
      </div>
      <p class="help">Invite-only library sharing &amp; SHA-1 dump matching across ROMarr, RomM, Gaseous, and Retrom. Peering shares nothing until you choose scope &amp; access.</p>
      <div class="row" style="justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;padding-top:8px;border-top:1px solid var(--line-soft)">
        <div class="dim" style="font-size:12px">${hx.count
          ? `<span class="pill imported">${hx.count.toLocaleString()} SHA-1 hashes</span> across ${Object.keys(hx.platforms||{}).length} platform(s) ready for netplay verification`
          : `<span class="pill failed">0 hashes indexed</span> — rescan your library server to enable SHA-1 netplay matching`}</div>
        <button class="mini" id="p-seed">Rescan Hashes</button>
      </div>
      <div id="p-seedlive"></div>
      <div id="p-seedout"></div>
      <div id="p-out" style="margin-top:10px"></div></div>
    <div class="card" id="np-suite-card">
      <div class="row" style="justify-content:space-between;align-items:center;margin-bottom:6px">
        <h3 style="margin:0">Netplay Invitations</h3>
        <button type="button" class="btn" id="np-toggle-composer">+ New Invite</button>
      </div>
      <p class="help">Shareable RSVP links, SHA-1 dump proof, and Discord cards for RetroArch, Fightcade, Dolphin, PPSSPP, Wolf/Moonlight, Parsec, RomM/JellyEmu, or LAN.</p>
      <details class="disclosure" id="np-composer">
        <summary>Create a Netplay or Co-op Invite</summary>
        <div class="panels" style="margin-top:6px">
          <div class="field"><label>Game Title</label><input id="np-game" placeholder="e.g. Super Smash Bros. Melee"></div>
          <div class="field"><label>Platform</label><input id="np-plat" placeholder="e.g. gamecube, snes, arcade, ps2"></div>
          <div class="field"><label>Session Type</label>
            <select id="np-type">
              <option value="retroarch">RetroArch Netplay</option>
              <option value="fightcade">Fightcade (GGPO Rollback)</option>
              <option value="dolphin">Dolphin Netplay (GC / Wii)</option>
              <option value="ppsspp">PPSSPP Ad-Hoc (PSP)</option>
              <option value="wolf_moonlight">Wolf / Moonlight / Sunshine</option>
              <option value="parsec">Parsec Co-op</option>
              <option value="web_session">RomM / JellyEmu Web</option>
              <option value="custom_lan">Custom / LAN / Revival</option>
            </select>
          </div>
          <div class="field"><label>Room Code / Lobby / Host:Port</label><input id="np-room" placeholder="Room code, lobby, or IP:Port"></div>
          <div class="field"><label>Join URL (optional)</label><input id="np-url" placeholder="https://parsec.app/g/... or web URL"></div>
          <div class="field"><label>Core / Emulator (optional)</label><input id="np-core" placeholder="e.g. snes9x, fbneo, dolphin"></div>
          <div class="field"><label>Discord Link (optional)</label><input id="np-discord" placeholder="https://discord.gg/..."></div>
          <div class="field"><label>Max Players &amp; Expiry (hrs)</label>
            <div class="row" style="gap:6px"><input id="np-max" type="number" min="2" max="32" value="4" style="width:76px"><input id="np-ttl" type="number" min="1" max="168" value="8" style="width:84px"></div>
          </div>
        </div>
        <div class="field" style="margin-top:4px;max-width:none"><label>Note (optional)</label><input id="np-note" placeholder="Region/version notes, voice channel, start time..."></div>
        <div class="row" style="gap:8px;margin-top:8px">
          <button type="button" class="btn" id="np-create">Create &amp; Share Invite</button>
          <button type="button" class="btn ghost" id="np-find-discord">Find Discord for Game</button>
        </div>
        <div id="np-create-msg" style="margin-top:8px"></div>
      </details>
      <div id="np-invites-list" class="compact-list" style="margin-top:10px"><div class="dim">Loading invitations&hellip;</div></div>
    </div>
    <div class="card" id="dd-card">
      <div class="row" style="justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px">
        <div class="row" style="gap:8px;align-items:center">
          <h3 style="margin:0">Community Finder</h3>
          <div class="row" style="gap:4px">
            <button type="button" class="chip on" id="dd-tab-discords">Discords (1,200+)</button>
            <button type="button" class="chip" id="dd-tab-web">Reddits, Forums &amp; Sites</button>
            <button type="button" class="chip" id="dd-tab-trailers">Game Trailers</button>
          </div>
        </div>
        <button type="button" class="btn ghost" id="dd-toggle-submit">+ Submit a Community</button>
      </div>
      <p class="help">Search 1,200+ curated &amp; live-verified Discords, Subreddits, Forums, PCGamingWiki, StrategyWiki, and Steam Hubs for any game or your library.</p>
      <details class="disclosure" id="dd-submit-box">
        <summary>Submit your Discord, Subreddit, Forum, Wiki, or Fan Site</summary>
        <div class="panels" style="margin-top:6px">
          <div class="field"><label>Community Type</label>
            <select id="dd-sub-kind">
              <option value="discord">Discord Server</option>
              <option value="reddit">Subreddit (Reddit)</option>
              <option value="forum">Forum</option>
              <option value="wiki">Wiki / Guide</option>
              <option value="site">Fan Site / Hub</option>
            </select>
          </div>
          <div class="field"><label>URL / Invite Link</label><input id="dd-sub-url" placeholder="https://discord.gg/... or https://reddit.com/r/..."></div>
          <div class="field"><label>Name (auto-detected for Discord)</label><input id="dd-sub-name" placeholder="e.g. r/MyGame or Diablo II Classic Co-op"></div>
          <div class="field"><label>Games / Keywords (comma-separated)</label><input id="dd-sub-kw" placeholder="e.g. diablo, arpg, co-op"></div>
          <div class="field"><label>Platform (optional)</label><input id="dd-sub-plat" placeholder="e.g. pc, gamecube, ps2"></div>
          <div class="field"><label>Category (for Discord)</label>
            <select id="dd-sub-cat">
              <option value="franchise">Game &amp; Franchise</option>
              <option value="netplay">Netplay &amp; Co-op</option>
              <option value="emulator">Emulators</option>
              <option value="platform">Platforms &amp; Handhelds</option>
              <option value="modding">Modding &amp; ROM Hacks</option>
              <option value="speedrun">Speedrunning</option>
              <option value="achievements">Achievements</option>
              <option value="community">Ecosystem &amp; General</option>
            </select>
          </div>
          <div class="field"><label>Description (optional)</label><input id="dd-sub-desc" placeholder="What this community is great for..."></div>
        </div>
        <div class="row" style="gap:10px;margin-top:6px;align-items:center;flex-wrap:wrap">
          <label class="check" style="margin:0"><input type="checkbox" id="dd-sub-netplay"><span>Has Netplay / Multiplayer</span></label>
          <button type="button" class="btn" id="dd-sub-save">Verify &amp; Save Community</button>
        </div>
        <div id="dd-sub-msg" style="margin-top:8px"></div>
      </details>
      <div class="compact-bar" style="margin-top:6px">
        <input id="dd-game" placeholder="Game or keyword (e.g. Melee, Diablo, Halo 2)">
        <input id="dd-plat" placeholder="Platform (optional)" style="max-width:170px">
        <select id="dd-cat" style="max-width:175px">
          <option value="">All Categories</option>
          <option value="netplay">Netplay &amp; Co-op</option>
          <option value="franchise">Game &amp; Franchise</option>
          <option value="emulator">Emulators</option>
          <option value="platform">Platforms &amp; Handhelds</option>
          <option value="modding">Modding &amp; ROM Hacks</option>
          <option value="speedrun">Speedrunning</option>
          <option value="achievements">Achievements</option>
          <option value="community">Ecosystem &amp; General</option>
        </select>
        <button type="button" class="btn" id="dd-search">Search</button>
        <button type="button" class="btn ghost" id="dd-library">Match Library</button>
      </div>
      <label class="check" style="margin:8px 0 0;font-size:12px"><input type="checkbox" id="dd-netplay"><span>Netplay / Multiplayer only</span></label>
      <div id="dd-results" class="compact-list" style="margin-top:10px"><div class="dim">Search for a game or platform above, or click <b>Match Library</b> to find communities for your games.</div></div>
    </div>
    ${list.length?`<div class="card"><h3>Your friends</h3>
      <table><thead><tr><th>Name</th><th>You share (scope)</th><th>You allow (access)</th>
        <th>State</th><th></th></tr></thead><tbody>
      ${list.map((p,i)=>`<tr><td><b>${esc(p.name)}</b>
        ${p.kind==='romm'?' <span class="pill">RomM</span>':''}
        <div style="color:var(--dim);font-size:11.5px">${esc(p.url||'')}</div></td>
        <td>${esc(scopeLabel[p.scope]||p.scope)}${
          p.scope==='platforms'&&(p.platforms||[]).length
            ?`<div style="color:var(--dim);font-size:11.5px">${esc(p.platforms.join(', '))}</div>`:''}${
          p.scope==='libraries'&&(p.libraries||[]).length
            ?`<div style="color:var(--dim);font-size:11.5px">${esc(p.libraries.join(', '))}</div>`:''}${
          p.share_emulators?' <span class="pill">emulators &amp; BIOS</span>':''}</td>
        <td>${p.access==='fetch'?'<span class="pill imported">Download from me</span>':esc(accessLabel[p.access]||p.access)}${
          p.delegate_users?' <span class="pill">their users too</span>':''}</td>
        <td>${p.confirmed?'<span class="pill imported">confirmed</span>'
          :'<span class="pill failed">awaiting your confirmation</span>'}</td>
        <td style="text-align:right"><div class="rowact">
          ${p.confirmed?`<button class="accent" data-pbrowse="${esc(p.peer_id)}"${
             p.url?'':' disabled title="Their invitation carried no address, '
                     +'so there is nowhere to call. Ask them to set their '
                     +'public URL and send a fresh invitation."'}
             >Browse &amp; Pull</button>
            ${p.kind==='romm'?'':`<button data-pemu="${esc(p.peer_id)}">Emulators</button>`}
            <button data-pedit="${i}">Sharing</button>`
            :`<button data-pconfirm="${esc(p.peer_id)}">Confirm</button>`}
          <button data-prevoke="${esc(p.peer_id)}">Remove</button>
        </div></td></tr>`).join('')}</tbody></table>
      <div class="row" style="gap:10px;align-items:center;flex-wrap:wrap;margin-top:10px;font-size:12px">
        <label class="check" style="margin:0"><input type="checkbox" id="p-ready"${d.ready_to_play?' checked':''}>
          <span>Set up the emulator for games I copy, so they are ready to play</span></label>
        <span class="dim">${d.emulators_folder
          ?`Emulators folder you can share: <code>${esc(d.emulators_folder)}</code>`
          :'No <code>emulators</code> folder found beside your libraries to share.'}</span>
      </div>
      <div class="row" style="gap:8px;align-items:center;flex-wrap:wrap;margin-top:8px;font-size:12px">
        <label for="p-bios" class="dim">BIOS folder</label>
        <input type="text" id="p-bios" style="flex:1;min-width:240px" value="${esc(d.bios_folder_setting||'')}"
          placeholder="${esc(d.bios_folder||'\\\\nas\\games\\bios  (one folder per platform)')}">
        <button class="mini" id="p-bios-save">Save</button>
        <span class="dim" id="p-bios-found">${d.bios_folder?'Using <code>'+esc(d.bios_folder)+'</code>':''}</span>
      </div>
      <div id="p-transfers" style="margin-top:14px"></div>
      <div id="p-emus"></div>
      <div id="p-shelf"></div></div>`
      :'<div class="empty">No friends yet. Invite someone, or paste an invitation they sent you.</div>'}`;

  //: Two halves, shown as two halves. The link is safe to paste anywhere a
  //: link goes because it authorises nothing; the code is the credential and
  //: is never in it. Presenting them side by side with the reason written
  //: down is the only thing that stops somebody pasting both into the same
  //: message and wondering why we bothered.
  $('#p-invite').onclick=async()=>{
    const r=await j('/api/v1/peer/invite',{method:'POST',
      headers:{'content-type':'application/json'},body:'{}'});
    $('#p-out').innerHTML=`<div class="card" style="margin:0">
      <h3>Send your friend two things</h3>
      <p class="help">${esc(r.note||'')}</p>
      ${r.warning?`<div class="panel panel-warn">${esc(r.warning)}</div>`:''}
      ${r.link?`<div class="field"><label>1. The link — send it anywhere</label>
        <input type="text" id="p-link" readonly value="${esc(r.link)}"
          style="width:100%;font:12px/1.5 ui-monospace,Menlo,monospace">
        <p class="help" style="margin-top:6px">Carries no secret. Chat, mail,
          a preview card in someone's group thread — none of it matters,
          because on its own this opens nothing.</p></div>`:''}
      <div class="field"><label>2. The claim code — send it separately</label>
        <div id="p-code" style="font:700 26px/1.2 ui-monospace,Menlo,monospace;
          letter-spacing:.12em;padding:12px 0">${esc(r.code||'')}</div>
        <p class="help">This one <b>is</b> the secret. Say it out loud, text
          it, use a different app — anything that is not the same message as
          the link. It works once and expires in
          <b id="p-codeleft">${Math.max(0,Math.round((r.code_expires_in||0)/60))} min</b>.</p></div>
      <div class="row" style="gap:8px">
        <button class="btn ghost" id="p-copy">Copy the link</button>
        <button class="btn ghost" id="p-copycode">Copy the code</button></div>
      <details style="margin-top:14px"><summary class="help"
        style="cursor:pointer">Your friend's ROMarr is older than invitation
        links</summary>
        <p class="help">The one-piece form. It contains the long secret, so
          send it the way you would send a password — and prefer the link and
          code above, which exist because this was easy to mishandle.</p>
        <textarea rows="4" readonly style="width:100%;font:12px/1.5
          ui-monospace,Menlo,monospace">${esc(JSON.stringify(r.invite||{}))}</textarea>
      </details></div>`;
    const copy=async(text,said)=>{
      try{await navigator.clipboard.writeText(text); toast(said);}
      catch{toast('Select it and copy it');}
    };
    $('#p-copy').onclick=()=>copy(r.link||'','Link copied');
    $('#p-copycode').onclick=()=>copy(r.code||'','Code copied');
    //: Counting down rather than showing a timestamp: the operator is deciding
    //: right now whether to resend, and "4 min" answers that where "expires at
    //: 19:42" makes them do arithmetic.
    let left=r.code_expires_in||0;
    const tick=setInterval(()=>{
      const el=$('#p-codeleft');
      if(!el){ clearInterval(tick); return; }
      left-=10;
      if(left<=0){
        clearInterval(tick);
        el.textContent='— expired';
        const code=$('#p-code');
        if(code) code.style.opacity='.35';
      } else el.textContent=Math.max(1,Math.round(left/60))+' min';
    },10000);
  };

  //: Prefilled from the /link landing page, which stashes the invitation in
  //: sessionStorage rather than the URL. Read once and cleared: an invitation
  //: sitting in a tab's storage after it has been used is a thing to explain
  //: later rather than a feature.
  const claimForm=(pre)=>{
    $('#p-out').innerHTML=`<div class="card" style="margin:0">
      <h3>Redeem an invitation</h3>
      <div class="field"><label>The link your friend sent</label>
        <input type="text" id="p-link-in" value="${esc(pre&&pre.link||'')}"
          placeholder="https://their-server.example/link#i=…"
          style="width:100%;font:12px/1.5 ui-monospace,Menlo,monospace"></div>
      <div class="field"><label>The claim code they sent separately</label>
        <input type="text" id="p-code-in" autocomplete="off" maxlength="12"
          placeholder="K7RM-9TFQ" style="max-width:220px;
          font:700 18px/1.2 ui-monospace,Menlo,monospace;letter-spacing:.1em">
        <p class="help" style="margin-top:6px">Eight characters. Case, spaces
          and the dash do not matter.</p></div>
      <div id="p-claim-target"></div>
      <button class="btn" id="p-claim-go">Become friends</button>
      <details style="margin-top:14px"><summary class="help"
        style="cursor:pointer">They sent one long block of JSON instead</summary>
        <p class="help">An older ROMarr, or an invitation minted before this
          version. Paste the whole block.</p>
        <textarea id="p-blob" rows="4" style="width:100%;font:12px/1.5
          ui-monospace,Menlo,monospace"
          placeholder='{"peer_id":"...","secret":"..."}'></textarea>
        <button class="btn ghost" id="p-go" style="margin-top:8px">Redeem the
          pasted invitation</button></details></div>`;
    if(pre&&pre.link) $('#p-code-in').focus();
    //: The address is shown before anything is sent to it. A link is a thing
    //: somebody else wrote, and the one fact worth reading off it is whose
    //: server it points at.
    const showTarget=()=>{
      const el=$('#p-claim-target');
      let host='';
      try{ host=new URL($('#p-link-in').value.trim()).origin; }catch{}
      const frag=($('#p-link-in').value.match(/[#&]u=([^&]*)/)||[])[1];
      if(frag){ try{ host=new URL(decodeURIComponent(frag)).origin; }catch{} }
      el.innerHTML=host?`<div class="panel" style="margin-bottom:12px">ROMarr
        will send this code to <b>${esc(host)}</b>.</div>`:'';
    };
    $('#p-link-in').oninput=showTarget; showTarget();
    $('#p-claim-go').onclick=async()=>{
      const b=$('#p-claim-go');
      b.disabled=true; b.textContent='Talking to their server…';
      const r=await j('/api/v1/peer/claim',{method:'POST',
        headers:{'content-type':'application/json'},
        body:JSON.stringify({link:$('#p-link-in').value.trim(),
                             code:$('#p-code-in').value.trim()})});
      b.disabled=false; b.textContent='Become friends';
      if(!r.ok){ toast(r.error||'That invitation was refused'); return; }
      if(r.warning) toast(r.warning);
      toast(r.detail||'Friend added — they confirm on their side');
      go('peers');
    };
    $('#p-go').onclick=async()=>{
      let blob;
      try{ blob=JSON.parse($('#p-blob').value); }
      catch{ toast('That is not a valid invitation'); return; }
      const r=await j('/api/v1/peer/redeem',{method:'POST',
        headers:{'content-type':'application/json'},
        body:JSON.stringify({invite:blob})});
      if(r.error){toast(r.error);return;}
      toast('Friend added — they confirm on their side');
      go('peers');
    };
  };
  $('#p-redeem').onclick=()=>claimForm(null);

  let waiting=null;
  try{ waiting=JSON.parse(sessionStorage.getItem('romarr-invite')||'null'); }
  catch{}
  if(waiting&&waiting.peer_id&&waiting.url){
    try{ sessionStorage.removeItem('romarr-invite'); }catch{}
    claimForm({link:waiting.url.replace(/\/+$/,'')+'/link#i='
      +encodeURIComponent(waiting.peer_id)
      +'&u='+encodeURIComponent(waiting.url)});
    $('#p-out').scrollIntoView({block:'nearest'});
  }

  document.querySelectorAll('[data-pconfirm]').forEach(b=>b.onclick=async()=>{
    await j('/api/v1/peer/confirm',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({peer_id:b.dataset.pconfirm})});
    toast('Confirmed'); go('peers');
  });
  document.querySelectorAll('[data-prevoke]').forEach(b=>b.onclick=async()=>{
    if(!confirm('Remove this friend? They lose access immediately and do '
      +'not have to agree.')) return;
    await fetch('/api/v1/peer/'+b.dataset.prevoke,{method:'DELETE'});
    toast('Removed'); go('peers');
  });
  document.querySelectorAll('[data-pedit]').forEach(b=>b.onclick=()=>
    sharingEditor(list[Number(b.dataset.pedit)]));
  document.querySelectorAll('[data-pbrowse]').forEach(b=>b.onclick=()=>
    friendShelf(b.dataset.pbrowse));
  document.querySelectorAll('[data-pemu]').forEach(b=>b.onclick=()=>
    friendEmulators(b.dataset.pemu, d.emulator_source));
  const biosSave=$('#p-bios-save');
  if(biosSave) biosSave.onclick=async()=>{
    const r=await j('/api/v1/peer/bios-folder',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({path:$('#p-bios').value})});
    if(r.ok){
      $('#p-bios-found').innerHTML=r.folder?'Using <code>'+esc(r.folder)+'</code>':'No BIOS folder found';
      toast('BIOS folder saved');
    }else toast(r.error||'Could not use that folder');
  };
  const ready=$('#p-ready');
  if(ready) ready.onchange=async()=>{
    const r=await j('/api/v1/friends/emulators/source',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({ready_to_play:ready.checked})});
    toast(r.ready_to_play?'Copied games will be set up ready to play':'Copied games are imported only');
  };

  //: Poll while the background read is running, so the page shows it moving
  //: rather than looking stuck. Stops itself when the page changes.
  const seedPoll=async()=>{
    if(location.hash.replace('#','')!=='peers') return;
    const s=await j('/api/v1/hashes').catch(()=>null);
    if(!s) return;
    const st=s.seed||{};
    const live=$('#p-seedlive');
    if(!live) return;
    if(st.running){
      live.innerHTML=`<div class="panel" style="margin-top:10px">
        Reading your library — <b>${(st.seen||0).toLocaleString()}</b> entries
        checked, <b>${(st.added||0).toLocaleString()}</b> with a hash so far.
        You can leave this page.</div>`;
      setTimeout(seedPoll,2000);
    } else if(st.status==='done'&&st.seen){
      live.innerHTML=`<div class="panel" style="margin-top:10px">${
        esc(st.detail||'')}</div>`;
    } else if(st.status==='failed'){
      live.innerHTML=`<div class="panel panel-warn" style="margin-top:10px">${
        esc(st.error||'The library read failed.')}</div>`;
    }
  };
  seedPoll();
  refreshPeerTransfers();

  $('#p-seed').onclick=async()=>{
    const b=$('#p-seed');
    b.disabled=true; b.textContent='Starting…';
    const r=await j('/api/v1/hashes/seed',{method:'POST',
      headers:{'content-type':'application/json'},body:'{}'});
    b.disabled=false; b.textContent='Read them again now';
    toast(r.detail||r.error||'');
    seedPoll();
  refreshPeerTransfers();
  };

  $('#p-romm').onclick=()=>{
    const m=document.createElement('div');
    m.className='modal';
    m.innerHTML=`<div class="box">
      <h3>Add a friend who runs RomM</h3>
      <div class="sub">They do not need ROMarr, and nothing has to be
        installed on their server. Ask them to make you an account on their
        RomM — read-only is enough.</div>
      <div class="field"><label>Their RomM address</label>
        <input type="text" data-f="url" placeholder="https://romm.their-server.com"></div>
      <div class="field"><label>Username they gave you</label>
        <input type="text" data-f="username" autocomplete="off"></div>
      <div class="field"><label>Password</label>
        <input type="password" data-f="password" autocomplete="off"></div>
      <div class="field"><label>Call them (optional)</label>
        <input type="text" data-f="name" placeholder="Dave's RomM"></div>
      <div class="panel">ROMarr reads their library through RomM's own API,
        including the SHA1 RomM stores for every ROM — which is what lets
        netplay agree on the bytes with a server that has never heard of this
        protocol.</div>
      <div class="row" style="justify-content:flex-end;gap:8px;margin-top:14px">
        <button class="btn ghost" data-close="1">Cancel</button>
        <button class="btn" id="rm-go">Connect</button></div></div>`;
    document.body.appendChild(m);
    const close=()=>m.remove();
    m.querySelector('[data-close]').onclick=close;
    m.onclick=e=>{ if(e.target===m) close(); };
    m.querySelector('#rm-go').onclick=async()=>{
      const val=f=>m.querySelector(`[data-f="${f}"]`).value.trim();
      const btn=m.querySelector('#rm-go');
      btn.disabled=true; btn.textContent='Connecting…';
      const r=await j('/api/v1/peer/romm',{method:'POST',
        headers:{'content-type':'application/json'},
        body:JSON.stringify({url:val('url'),username:val('username'),
          password:val('password'),name:val('name')})});
      btn.disabled=false; btn.textContent='Connect';
      if(r.error){ toast(r.error); return; }
      close(); toast(r.detail||'Connected'); go('peers');
    };
  };

  const loadInvites=async()=>{
    const box=$('#np-invites-list');
    if(!box) return;
    const res=await j('/api/v1/netplay/invites').catch(()=>({ok:false,invites:[]}));
    const invs=(res&&res.invites)||[];
    if(!invs.length){
      box.innerHTML='<div class="dim">No active invitations yet. Click <b>+ New Invite</b> to start a session.</div>';
      return;
    }
    box.innerHTML=invs.map(inv=>{
      const fullUrl=location.origin+(inv.invite_path||'');
      const roster=(inv.rsvps||[]).map(r=>`<span class="pill">${esc(r.player)}: ${esc(r.status)}</span>`).join(' ');
      return `<div class="compact-item">
        <div class="row" style="justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <div><b>${esc(inv.game)}</b> <span class="pill">${esc(inv.session_short||inv.session_type)}</span>
            ${inv.platform?`<span class="pill">${esc(inv.platform)}</span>`:''}
            <span class="pill">${esc(inv.status)}</span>
            ${inv.direction==='incoming'?'<span class="pill">Incoming</span>':''}</div>
          <div class="dim">${inv.going_count||0}/${inv.max_players||4} players &middot; Host: ${esc(inv.host_name||'Host')}</div>
        </div>
        ${inv.join_instructions?`<div class="dim" style="margin-top:4px">${esc(inv.join_instructions)}</div>`:''}
        ${inv.sha1?`<div class="dim" style="font-size:11.5px">SHA-1: <code>${esc(inv.sha1)}</code></div>`:''}
        ${inv.discord_url?`<div style="margin-top:4px"><a href="${esc(inv.discord_url)}" target="_blank" rel="noopener">Discord Server</a></div>`:''}
        ${roster?`<div style="margin-top:6px">${roster}</div>`:''}
        <div class="row" style="gap:6px;margin-top:8px;flex-wrap:wrap">
          <button type="button" class="mini accent" data-np-copy-link="${esc(fullUrl)}">Copy Link</button>
          <button type="button" class="mini" data-np-copy-discord="${esc(inv.discord_message||'')}">Discord Card</button>
          <button type="button" class="mini" data-np-rsvp="${esc(inv.id)}" data-np-rsvp-st="in_lobby">In Lobby</button>
          <button type="button" class="mini" data-np-status="${esc(inv.id)}" data-np-st="${inv.status==='live'?'closed':'live'}">${inv.status==='live'?'Close':'Reopen'}</button>
          <button type="button" class="mini" data-np-del="${esc(inv.id)}">Delete</button>
        </div>
      </div>`;
    }).join('');
    box.querySelectorAll('[data-np-copy-link]').forEach(btn=>btn.onclick=async()=>{
      try{await navigator.clipboard.writeText(btn.dataset.npCopyLink);toast('Invite link copied');}catch{toast(btn.dataset.npCopyLink);}
    });
    box.querySelectorAll('[data-np-copy-discord]').forEach(btn=>btn.onclick=async()=>{
      try{await navigator.clipboard.writeText(btn.dataset.npCopyDiscord);toast('Discord card copied');}catch{toast('Copied');}
    });
    box.querySelectorAll('[data-np-rsvp]').forEach(btn=>btn.onclick=async()=>{
      await j('/api/v1/netplay/invites/'+encodeURIComponent(btn.dataset.npRsvp)+'/rsvp',{method:'POST',headers:{'content-type':'application/json'},
        body:JSON.stringify({status:btn.dataset.npRsvpSt})}).catch(()=>null);
      loadInvites();
    });
    box.querySelectorAll('[data-np-status]').forEach(btn=>btn.onclick=async()=>{
      await j('/api/v1/netplay/invites/'+encodeURIComponent(btn.dataset.npStatus)+'/status',{method:'POST',headers:{'content-type':'application/json'},
        body:JSON.stringify({status:btn.dataset.npSt})}).catch(()=>null);
      loadInvites();
    });
    box.querySelectorAll('[data-np-del]').forEach(btn=>btn.onclick=async()=>{
      await j('/api/v1/netplay/invites/'+encodeURIComponent(btn.dataset.npDel),{method:'DELETE'}).catch(()=>null);
      loadInvites();
    });
  };
  let ddTab='discords';
  const runDiscoverDiscords=async(mode)=>{
    const box=$('#dd-results');
    if(!box) return;
    if(ddTab==='trailers'){
      const g=$('#dd-game')?.value.trim()||'';
      const pl=$('#dd-plat')?.value.trim()||'';
      if(!g){
        box.innerHTML='<div class="dim">Enter a game title above and click <b>Search</b> to watch official HD trailers &amp; retro commercials.</div>';
        return;
      }
      box.innerHTML='<div class="dim">Finding trailers&hellip;</div>';
      const qs=new URLSearchParams({game:g});
      if(pl) qs.set('platform',pl);
      const res=await j('/api/v1/trailers/search?'+qs.toString()).catch(()=>({ok:false}));
      const items=(res&&res.results)||[];
      if(!items.length){
        box.innerHTML='<div class="dim">No trailers found for that title.</div>';
        return;
      }
      box.innerHTML=items.map(t=>`<div class="compact-item">
        <div class="row" style="justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <div><b>${esc(t.title)}</b> <span class="pill">${esc(t.source||'Trailer')}</span></div>
          <a class="mini accent" href="${esc(t.url)}" target="_blank" rel="noopener">Open ↗</a>
        </div>
        ${t.playable&&t.video_url?`<video controls preload="none" ${t.thumbnail?`poster="${esc(t.thumbnail)}"`:''} style="width:100%;max-width:560px;border-radius:var(--r-sm);margin-top:8px;background:#000"><source src="${esc(t.video_url)}"></video>`:''}
      </div>`).join('');
      return;
    }
    if(ddTab==='web'){
      box.innerHTML='<div class="dim">Searching Reddits, Forums, Wikis &amp; Sites&hellip;</div>';
      const qs=new URLSearchParams();
      if(mode==='library') qs.set('mode','library');
      else{
        const g=$('#dd-game')?.value.trim()||'';
        const pl=$('#dd-plat')?.value.trim()||'';
        if(g) qs.set('game',g);
        if(pl) qs.set('platform',pl);
      }
      const res=await j('/api/v1/communities/discover?'+qs.toString()).catch(()=>({ok:false}));
      const items=(res&&res.results)||[];
      if(!items.length){
        box.innerHTML='<div class="dim">No matching subreddits, forums, or wikis found.</div>';
        return;
      }
      box.innerHTML=`<div class="dim" style="margin-bottom:4px">Showing ${items.length} community(s) across Reddit, Forums, Wikis &amp; Sites</div>`
        +items.map(c=>`<div class="compact-item">
          <div class="row" style="justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
            <div><b>${esc(c.name)}</b> <span class="pill">${esc(c.kind||'site')}</span>${c.live?' <span class="pill imported">Live</span>':''}</div>
            <a class="mini accent" href="${esc(c.url)}" target="_blank" rel="noopener">Open ↗</a>
          </div>
          <div class="dim" style="margin-top:4px">${esc(c.description||'')}</div>
          ${(c.match_reasons||[]).length?`<div class="dim" style="font-size:11.5px;margin-top:2px">${esc(c.match_reasons.join(' · '))}</div>`:''}
        </div>`).join('');
      return;
    }
    box.innerHTML='<div class="dim">Searching Discords&hellip;</div>';
    const qs=new URLSearchParams();
    if(mode==='library') qs.set('mode','library');
    else{
      const g=$('#dd-game')?.value.trim()||'';
      const pl=$('#dd-plat')?.value.trim()||'';
      const cat=$('#dd-cat')?.value||'';
      if(g) qs.set('game',g);
      if(pl) qs.set('platform',pl);
      if(cat) qs.set('category',cat);
      if($('#dd-netplay')?.checked) qs.set('netplay_only','1');
    }
    const res=await j('/api/v1/discords/discover?'+qs.toString()).catch(()=>({ok:false}));
    if(res&&res.installed===false){
      box.innerHTML=`<div class="panel panel-warn"><b>Discover Discords plugin not installed yet.</b>
        <div style="margin-top:6px"><button type="button" class="mini accent" id="dd-install-btn">Install Discover Discords from ROM Hub</button></div></div>`;
      const ib=$('#dd-install-btn');
      if(ib) ib.onclick=async()=>{
        ib.disabled=true; ib.textContent='Installing…';
        const ir=await j('/api/v1/hub/install',{method:'POST',headers:{'content-type':'application/json'},
          body:JSON.stringify({url:res.install_url})}).catch(()=>({ok:false}));
        if(ir&&ir.ok){toast('Discover Discords installed');runDiscoverDiscords(mode);}
        else{ib.disabled=false;ib.textContent='Install Discover Discords from ROM Hub';toast((ir&&ir.error)||'Install failed');}
      };
      return;
    }
    const items=(res&&res.results)||[];
    if(!items.length){
      box.innerHTML='<div class="dim">No matching Discord communities found. Try clearing filters.</div>';
      return;
    }
    box.innerHTML=`<div class="dim" style="margin-bottom:4px">Showing ${items.length} community(s)${res.games_analyzed?` matched against ${res.games_analyzed} library games`:''}</div>`
      +items.map(c=>`<div class="compact-item">
        <div class="row" style="justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <div><b>${esc(c.name)}</b> <span class="pill">${esc(c.category||'community')}</span>${c.netplay?' <span class="pill">Netplay</span>':''}</div>
          <div class="row" style="gap:6px">
            <a class="mini accent" href="${esc(c.url)}" target="_blank" rel="noopener">Open Discord</a>
            <button type="button" class="mini" data-dd-use="${esc(c.url)}">Use in Invite</button>
          </div>
        </div>
        <div class="dim" style="margin-top:4px">${esc(c.description||'')}</div>
        ${(c.match_reasons||[]).length?`<div class="dim" style="font-size:11.5px;margin-top:2px">Match: ${esc(c.match_reasons.join(' · '))}</div>`:''}
      </div>`).join('');
    box.querySelectorAll('[data-dd-use]').forEach(btn=>btn.onclick=()=>{
      if($('#np-composer')) $('#np-composer').open=true;
      if($('#np-discord')){$('#np-discord').value=btn.dataset.ddUse;toast('Discord link added to invite form');}
    });
  };
  if($('#np-toggle-composer')) $('#np-toggle-composer').onclick=()=>{
    const d=$('#np-composer');
    if(d){d.open=!d.open; if(d.open) $('#np-game')?.focus();}
  };
  if($('#np-create')) $('#np-create').onclick=async()=>{
    const msg=$('#np-create-msg');
    const game=$('#np-game')?.value.trim()||'';
    if(!game){msg.innerHTML='<div class="panel panel-warn">Enter a game title first.</div>';return;}
    const res=await j('/api/v1/netplay/invites',{method:'POST',headers:{'content-type':'application/json'},
      body:JSON.stringify({
        game,
        platform:$('#np-plat')?.value.trim()||'',
        session_type:$('#np-type')?.value||'retroarch',
        room_code:$('#np-room')?.value.trim()||'',
        join_url:$('#np-url')?.value.trim()||'',
        core:$('#np-core')?.value.trim()||'',
        discord_url:$('#np-discord')?.value.trim()||'',
        max_players:Number($('#np-max')?.value||4),
        expires_in_hours:Number($('#np-ttl')?.value||8),
        note:$('#np-note')?.value.trim()||'',
      })}).catch(()=>({ok:false,error:'Request failed'}));
    if(res&&res.ok){
      msg.innerHTML='<div class="panel">Invite created! Share the link or Discord card below.</div>';
      if($('#np-composer')) $('#np-composer').open=false;
      loadInvites();
    }else{
      msg.innerHTML=`<div class="panel panel-warn">${esc((res&&res.error)||'Could not create invite')}</div>`;
    }
  };
  if($('#np-find-discord')) $('#np-find-discord').onclick=()=>{
    if($('#dd-game')&&$('#np-game')) $('#dd-game').value=$('#np-game').value;
    if($('#dd-plat')&&$('#np-plat')) $('#dd-plat').value=$('#np-plat').value;
    runDiscoverDiscords('search');
    $('#dd-card')?.scrollIntoView({behavior:'smooth'});
  };
  if($('#dd-search')) $('#dd-search').onclick=()=>runDiscoverDiscords('search');
  if($('#dd-library')) $('#dd-library').onclick=()=>runDiscoverDiscords('library');
  if($('#dd-tab-discords')) $('#dd-tab-discords').onclick=()=>{
    ddTab='discords';
    $('#dd-tab-discords').classList.add('on');
    $('#dd-tab-web')?.classList.remove('on');
    $('#dd-tab-trailers')?.classList.remove('on');
    if(($('#dd-game')?.value.trim()||'')||($('#dd-plat')?.value.trim()||'')||($('#dd-cat')?.value||'')) runDiscoverDiscords('search');
    else if($('#dd-results')) $('#dd-results').innerHTML='<div class="dim">Search for a game or platform above, or click <b>Match Library</b> to find Discords for your games.</div>';
  };
  if($('#dd-tab-web')) $('#dd-tab-web').onclick=()=>{
    ddTab='web';
    $('#dd-tab-web').classList.add('on');
    $('#dd-tab-discords')?.classList.remove('on');
    $('#dd-tab-trailers')?.classList.remove('on');
    if(($('#dd-game')?.value.trim()||'')||($('#dd-plat')?.value.trim()||'')) runDiscoverDiscords('search');
    else if($('#dd-results')) $('#dd-results').innerHTML='<div class="dim">Search for a game or platform above, or click <b>Match Library</b> to find Subreddits, Forums &amp; Wikis for your games.</div>';
  };
  if($('#dd-tab-trailers')) $('#dd-tab-trailers').onclick=()=>{
    ddTab='trailers';
    $('#dd-tab-trailers').classList.add('on');
    $('#dd-tab-discords')?.classList.remove('on');
    $('#dd-tab-web')?.classList.remove('on');
    if($('#dd-game')?.value.trim()||'') runDiscoverDiscords('search');
    else if($('#dd-results')) $('#dd-results').innerHTML='<div class="dim">Enter a game title above and click <b>Search</b> to watch official HD trailers &amp; retro commercials.</div>';
  };
  if($('#dd-toggle-submit')) $('#dd-toggle-submit').onclick=()=>{
    const d=$('#dd-submit-box');
    if(d){d.open=!d.open; if(d.open) $('#dd-sub-url')?.focus();}
  };
  if($('#dd-sub-save')) $('#dd-sub-save').onclick=async()=>{
    const msg=$('#dd-sub-msg');
    const kind=$('#dd-sub-kind')?.value||'discord';
    const url=$('#dd-sub-url')?.value.trim()||'';
    if(!url){msg.innerHTML='<div class="panel panel-warn">Enter a valid URL (https://discord.gg/... or https://reddit.com/r/...).</div>';return;}
    msg.innerHTML='<div class="dim">Saving community&hellip;</div>';
    const isDiscord=kind==='discord';
    const endpoint=isDiscord?'/api/v1/discords/submit':'/api/v1/communities/submit';
    const payload=isDiscord?{
      url,
      name:$('#dd-sub-name')?.value.trim()||'',
      keywords:$('#dd-sub-kw')?.value.trim()||'',
      platform:$('#dd-sub-plat')?.value.trim()||'',
      category:$('#dd-sub-cat')?.value||'franchise',
      description:$('#dd-sub-desc')?.value.trim()||'',
      netplay:Boolean($('#dd-sub-netplay')?.checked),
    }:{
      url,
      name:$('#dd-sub-name')?.value.trim()||'',
      kind,
      keywords:$('#dd-sub-kw')?.value.trim()||'',
      platform:$('#dd-sub-plat')?.value.trim()||'',
      description:$('#dd-sub-desc')?.value.trim()||'',
    };
    const res=await j(endpoint,{method:'POST',headers:{'content-type':'application/json'},
      body:JSON.stringify(payload)}).catch(()=>({ok:false,error:'Request failed'}));
    if(res&&res.ok){
      const e=res.entry||{};
      msg.innerHTML=`<div class="panel"><b>Saved ${esc(e.name||'Community')}</b> to your local catalog${res.verified?' (live-verified)':''}! `
        +(res.upstream_submit_url?`<a class="mini accent" href="${esc(res.upstream_submit_url)}" target="_blank" rel="noopener" style="margin-left:8px">Share to Global Catalog ↗</a>`:'')
        +`</div>`;
      ddTab=isDiscord?'discords':'web';
      $('#dd-tab-discords')?.classList.toggle('on',isDiscord);
      $('#dd-tab-web')?.classList.toggle('on',!isDiscord);
      if($('#dd-game')&&e.name) $('#dd-game').value=e.name;
      runDiscoverDiscords('search');
    }else{
      msg.innerHTML=`<div class="panel panel-warn">${esc((res&&res.error)||'Could not save community')}</div>`;
    }
  };
  ['#dd-game','#dd-plat'].forEach(sel=>{
    const el=$(sel);
    if(el) el.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();runDiscoverDiscords('search');}};
  });
  loadInvites();
};

//: Live P2P transfer monitor on the Friends page.
let PEER_XFER_TIMER=null;
async function refreshPeerTransfers(){
  if(PEER_XFER_TIMER){clearTimeout(PEER_XFER_TIMER);PEER_XFER_TIMER=null;}
  const box=$('#p-transfers');
  if(!box||location.hash.replace('#','')!=='peers') return;
  const d=await j('/api/v1/friends/transfers').catch(()=>null);
  if(!box.isConnected||location.hash.replace('#','')!=='peers') return;
  if(!d||!d.ok){
    PEER_XFER_TIMER=setTimeout(refreshPeerTransfers,5000);
    return;
  }
  const rows=d.items||[];
  if(!rows.length){box.innerHTML='';return;}
  const mb=n=>n>=1073741824?(n/1073741824).toFixed(2)+' GB':n>=1048576?(n/1048576).toFixed(1)+' MB':n>0?(n/1024).toFixed(0)+' KB':'—';
  const pillCls=st=>st==='done'?'imported':st==='failed'||st==='cancelled'?'failed':'';
  box.innerHTML=`<div class="proof-bar">
    <div class="row" style="justify-content:space-between;align-items:center;margin-bottom:8px">
      <b>P2P Friend Transfers ${d.active?`(${d.active} active)`:''}</b>
      <div class="row" style="gap:6px">
        ${d.active?'<button class="mini" id="px-cancel-all">Cancel all</button>':''}
        <button class="mini" id="px-refresh">Refresh</button>
      </div>
    </div>
    <table><thead><tr><th>Game</th><th>Friend</th><th>Progress</th><th>State</th><th></th></tr></thead><tbody>
    ${rows.slice(0,25).map(t=>`<tr>
      <td><b>${esc(t.title)}</b> <span class="pill">${esc(t.platform||'')}</span>
        ${t.detail?`<div class="help" style="margin:2px 0 0">${esc(t.detail)}</div>`:''}</td>
      <td>${esc(t.friend||'')}</td>
      <td style="white-space:nowrap">${t.state==='downloading'
        ?`${t.percent||0}% · ${mb(t.bytes_done)} / ${mb(t.bytes_total)} · ${mb(t.speed_bps)}/s`
        :t.bytes_total?mb(t.bytes_total):'—'}</td>
      <td><span class="pill ${pillCls(t.state)}">${esc(t.state)}</span></td>
      <td>${['queued','downloading'].includes(t.state)
        ?`<button class="mini" data-pxcancel="${esc(t.id)}">Cancel</button>`
        :['failed','cancelled'].includes(t.state)
        ?`<button class="mini" data-pxretry="${esc(t.id)}">${t.resumable?'Resume':'Retry'}</button>`:''}</td>
    </tr>`).join('')}</tbody></table></div>`;
  const ref=$('#px-refresh'); if(ref) ref.onclick=refreshPeerTransfers;
  const call=$('#px-cancel-all');
  if(call) call.onclick=async()=>{
    await j('/api/v1/friends/transfers/cancel',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({all:true})});
    toast('Cancelled active P2P transfers'); refreshPeerTransfers();
  };
  box.querySelectorAll('[data-pxretry]').forEach(b=>b.onclick=async()=>{
    const r=await j('/api/v1/friends/transfers/retry',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({id:b.dataset.pxretry})});
    if(r&&r.error) toast(r.error);
    refreshPeerTransfers();
  });
  box.querySelectorAll('[data-pxcancel]').forEach(b=>b.onclick=async()=>{
    await j('/api/v1/friends/transfers/cancel',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({id:b.dataset.pxcancel})});
    refreshPeerTransfers();
  });
  if(d.active>0) PEER_XFER_TIMER=setTimeout(refreshPeerTransfers,2000);
}

//: Emulators a linked ROMarr shares -- normally your own server's emulators
//: folder. Installing one copies it, checks every file and writes the
//: recommended settings, so a game copied next is ready to play.
async function friendEmulators(peerId, source){
  const box=$('#p-emus');
  if(!box) return;
  box.innerHTML='<div class="dim" style="margin-top:12px">Asking for their emulators…</div>';
  const d=await j('/api/v1/friends/emulators?peer_id='+encodeURIComponent(peerId)).catch(()=>null);
  if(!box.isConnected) return;
  if(!d||!d.ok){
    box.innerHTML=`<div class="panel panel-warn" style="margin-top:12px">${esc((d&&d.error)||'Could not read their emulators')}</div>`;
    return;
  }
  const mb=n=>n>=1073741824?(n/1073741824).toFixed(2)+' GB':(n/1048576).toFixed(1)+' MB';
  const rows=d.items||[];
  box.innerHTML=`<div class="proof-bar" style="margin-top:12px">
    <div class="row" style="justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px">
      <b>Emulators from ${esc(d.friend)}</b>
      <div class="row" style="gap:6px;flex-wrap:wrap">
        <label class="check" style="margin:0;font-size:12px"><input type="checkbox" id="pe-source"${d.source?' checked':''}>
          <span>Install missing emulators and BIOS from here first</span></label>
        <button class="mini accent" id="pe-all">Install all missing</button>
      </div>
    </div>
    ${rows.length?`<table><thead><tr><th>Package</th><th>Emulator</th><th>Size</th><th></th></tr></thead><tbody>
    ${rows.map(r=>`<tr><td><b>${esc(r.name)}</b>${r.host?` <span class="pill">${esc(r.host)}</span>`:''}</td>
      <td>${esc(r.slug||'not recognised')}</td><td>${mb(r.bytes||0)}</td>
      <td style="text-align:right">${r.installed?'<span class="pill imported">installed</span>'
        :r.kind==='installer'?'<span class="dim">installer: run it yourself</span>'
        :!r.fits_this_computer?'<span class="dim">for another system</span>'
        :r.slug?`<button class="mini" data-peinst="${esc(r.entry)}">Install</button>`:''}</td></tr>`).join('')}
    </tbody></table>`:'<div class="dim">They have not shared any emulators with you.</div>'}
    <div id="pe-out"></div></div>`;
  const out=$('#pe-out');
  const install=async(body,label)=>{
    out.innerHTML=`<div class="dim" style="margin-top:8px">${esc(label)}…</div>`;
    const r=await j('/api/v1/friends/emulators/install',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({peer_id:peerId,...body})}).catch(()=>null);
    if(!out.isConnected) return;
    if(r&&r.ok){
      toast(r.detail||('Installed '+(r.slug||'emulator')));
      friendEmulators(peerId, source);
    }else{
      const failed=(r&&r.failed)||[];
      out.innerHTML=`<div class="panel panel-warn" style="margin-top:8px">${esc((r&&r.error)||
        failed.map(f=>f.entry+': '+f.error).join(' · ')||'Install failed')}</div>`;
    }
  };
  $('#pe-all').onclick=()=>install({all:true},'Installing every missing emulator');
  box.querySelectorAll('[data-peinst]').forEach(b=>b.onclick=()=>
    install({entry:b.dataset.peinst},'Installing '+b.dataset.peinst));
  $('#pe-source').onchange=async e=>{
    const r=await j('/api/v1/friends/emulators/source',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({peer_id:e.target.checked?peerId:''})});
    toast(r.error||(e.target.checked?'Missing emulators will come from '+d.friend+' first':'Emulators come from their official downloads'));
  };
}

//: Browsing a friend's library. Their shelf is fetched once and filtered
//: here, so typing in the search box does not bill somebody else's server
//: for every keystroke.
const FSHELF={peer:'',q:'',platform:'',offset:0};
let FSHELF_REQ=0;

async function friendShelf(peerId, opts){
  Object.assign(FSHELF, {peer:peerId}, opts||{});
  const out=$('#p-shelf');
  if(!out) return;
  const reqId=++FSHELF_REQ, ver=(typeof pageVersion==='number'?pageVersion:0);
  const stale=()=>reqId!==FSHELF_REQ||!out.isConnected||
    (typeof pageVersion==='number'&&ver!==pageVersion)||
    (typeof activePage!=='undefined'&&activePage&&activePage!=='peers');
  out.innerHTML='<div class="empty">Asking your friend’s server…</div>';
  const p=new URLSearchParams({peer_id:FSHELF.peer, q:FSHELF.q,
    platform:FSHELF.platform, offset:FSHELF.offset, limit:100});
  const r=await j('/api/v1/friends/shelf?'+p.toString()).catch(()=>({}));
  if(stale()) return;
  if(!r.ok){
    out.innerHTML=`<div class="panel panel-warn" style="margin-top:14px">${
      esc(r.error||'Could not reach that friend.')}</div>`;
    return;
  }
  const rows=r.items||[];
  const pages=Math.ceil((r.total||0)/100);
  const page=Math.floor(FSHELF.offset/100)+1;
  const isRomM=r.kind==='romm';
  const canFetch=r.access==='fetch'&&!isRomM;
  const platNames=r.platform_names||{};
  const platName=pl=>Object.prototype.hasOwnProperty.call(platNames,pl)?platNames[pl]:pl;
  const sortedPlats=(r.platforms||[]).slice().sort((a,b)=>platName(a).localeCompare(platName(b),undefined,{sensitivity:'base',numeric:true}));
  out.innerHTML=`<div style="margin-top:18px;border-top:1px solid var(--line);
      padding-top:16px">
    <div class="row" style="justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:6px">
      <h3 style="margin:0">${esc(r.friend||'Your friend')}’s library</h3>
      <div class="row" style="gap:6px">
        ${isRomM?'<span class="pill">RomM account</span>':canFetch
          ?'<span class="pill imported">✓ They allow Direct P2P Download</span>'
          :'<span class="pill">They allow: '+esc(r.access||'catalogue')+' (ask them to set Sharing → Download from me)</span>'}
      </div>
    </div>
    <p class="help">${r.total||0} of ${r.shelf_total||0} shared title(s).
      ${isRomM?'Open a game in RomM to play there, or download and import a file your account can access. To share your library back, send a ROMarr invite.':canFetch
        ? 'You can download individual games directly P2P or pull an entire missing platform collection below.'
        : 'You can add anything here to your own Wanted list — your indexers fetch it, not your friend.'}
      ${r.stale?' <b>Showing the last copy — their server did not answer.</b>':''}</p>
    ${sortedPlats.length&&!isRomM?`<div class="proof-bar" style="margin-bottom:12px">
      <div class="row" style="align-items:center;flex-wrap:wrap;gap:8px">
        <b>Bulk Platform Recovery / Missing Sync:</b>
        <select id="fs-sync-plat" aria-label="Platform to compare">
          ${sortedPlats.map(pl=>`<option value="${esc(pl)}"${pl===FSHELF.platform?' selected':''}>${esc(platName(pl))}</option>`).join('')}
        </select>
        <button class="btn ghost" id="fs-sync-preview">Compare Missing</button>
        ${canFetch?'<button class="btn" id="fs-sync-pull">Pull Missing from '+esc(r.friend||'Friend')+'</button>':''}
      </div>
      <div id="fs-sync-out" style="margin-top:8px"></div>
    </div>`:''}
    <div class="row" style="flex-wrap:wrap;gap:8px;margin-bottom:10px">
      <input type="text" id="fs-q" placeholder="Search their library"
        value="${esc(FSHELF.q)}" style="flex:1;min-width:200px">
      <select id="fs-plat"><option value="">All platforms</option>
        ${sortedPlats.map(pl=>`<option value="${esc(pl)}"${
          pl===FSHELF.platform?' selected':''}>${esc(platName(pl))}</option>`).join('')}
      </select>
      <button class="btn ghost" id="fs-refresh">Refresh from them</button>
    </div>
    ${rows.length?`<table><thead><tr><th>Title</th><th>Platform</th>
      <th>Year</th><th>Verified</th><th></th></tr></thead><tbody>
      ${rows.map(g=>`<tr>
        <td>${esc(g.title||'')}</td>
        <td>${esc(platName(g.platform||''))}</td>
        <td>${g.year||''}</td>
        <td>${g.verified?'<span class="pill imported">verified</span>':''}</td>
        <td style="text-align:right"><div class="rowact">
          ${isRomM&&g.play_url?`<a class="btn ghost" href="${esc(g.play_url)}"
            target="_blank" rel="noopener noreferrer">Open in RomM</a>`:''}
          ${canFetch||(isRomM&&g.downloadable)?`<button class="accent" data-ffetch="${esc(g.title||'')}"
            data-ffplat="${esc(g.platform||'')}" data-rom-id="${esc(g.rom_id||'')}"${isRomM&&!g.sha1?' title="ROMarr needs a matching DAT entry to verify and import this game."':''}>${isRomM?(g.sha1?'Download &amp; import':'Download &amp; verify with DAT'):'Download P2P'}</button>`:''}
          <button data-fwant="${esc(g.title||'')}"
            data-fplat="${esc(g.platform||'')}">Add to Wanted</button>
          <button data-fplay="${esc(g.title||'')}"
            data-fpplat="${esc(g.platform||'')}">Play together</button>
        </div></td></tr>`).join('')}</tbody></table>
      ${pages>1?`<div class="row" style="gap:8px;margin-top:10px">
        <button class="btn ghost" id="fs-prev"${page<=1?' disabled':''}>Previous</button>
        <span style="color:var(--dim);font-size:12px;align-self:center"
          >Page ${page} of ${pages}</span>
        <button class="btn ghost" id="fs-next"${page>=pages?' disabled':''}>Next</button>
      </div>`:''}`
      :'<div class="empty">Nothing matches. They may not share this platform.</div>'}
    <div id="fs-out"></div></div>`;

  enhancePlatformSelect($('#fs-plat'));
  const reload=o=>friendShelf(peerId,o);
  $('#fs-q').onchange=e=>reload({q:e.target.value,offset:0});
  $('#fs-plat').onchange=e=>reload({platform:e.target.value,offset:0});
  $('#fs-refresh').onclick=async()=>{
    const rp=new URLSearchParams({peer_id:peerId,refresh:'1',limit:1});
    await j('/api/v1/friends/shelf?'+rp.toString()).catch(()=>({}));
    if(stale()) return;
    reload({});
  };
  if($('#fs-prev')) $('#fs-prev').onclick=()=>reload({offset:Math.max(0,FSHELF.offset-100)});
  if($('#fs-next')) $('#fs-next').onclick=()=>reload({offset:FSHELF.offset+100});

  let syncSeq=0, netplaySeq=0;
  const syncPrev=$('#fs-sync-preview'), syncPull=$('#fs-sync-pull');
  if(syncPrev) syncPrev.onclick=async()=>{
    const plat=$('#fs-sync-plat').value;
    const sout=$('#fs-sync-out'), seq=++syncSeq;
    sout.innerHTML='<span class="help">Comparing your library with '+esc(r.friend||'friend')+'…</span>';
    const res=await j('/api/v1/friends/sync',{method:'POST',headers:{'content-type':'application/json'},
      body:JSON.stringify({peer_id:peerId,platform:plat,dry_run:true})}).catch(()=>({error:'Compare failed'}));
    if(stale()||!sout.isConnected||seq!==syncSeq) return;
    if(!res.ok){sout.innerHTML='<span style="color:var(--bad)">'+esc(res.error||'Compare failed')+'</span>';return;}
    sout.innerHTML=`<div class="help" style="margin:0"><b>${esc(res.friend)}</b> has <b>${res.remote_total}</b> ${esc(plat)} title(s): you already have <b>${res.already_have}</b> and are missing <b>${res.missing_count}</b>.`
      +(res.missing_count?` Sample: ${res.missing.slice(0,5).map(m=>esc(m.title)).join(', ')}${res.missing_count>5?'…':''}`:' Everything is already in your library!')
      +`</div>`;
  };
  if(syncPull) syncPull.onclick=async()=>{
    const plat=$('#fs-sync-plat').value;
    if(!confirm(`Pull all missing ${plat} games directly P2P from ${r.friend||'your friend'}? Existing games in your library are skipped automatically.`)) return;
    syncPull.disabled=true; syncPull.textContent='Queueing…';
    const res=await j('/api/v1/friends/sync',{method:'POST',headers:{'content-type':'application/json'},
      body:JSON.stringify({peer_id:peerId,platform:plat,dry_run:false})}).catch(()=>({error:'Sync failed'}));
    syncPull.disabled=false; syncPull.textContent='Pull Missing from '+(r.friend||'Friend');
    toast(res.ok?(res.detail||'Queued'):(res.error||'Could not start sync'));
    if(res.ok||res.queued>0) refreshPeerTransfers();
  };

  document.querySelectorAll('[data-ffetch]').forEach(b=>b.onclick=async()=>{
    b.disabled=true; b.textContent='Queueing…';
    const res=await j('/api/v1/friends/fetch',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({peer_id:peerId,title:b.dataset.ffetch,
        platform:b.dataset.ffplat,rom_id:b.dataset.romId||''})}).catch(()=>({error:'Request failed'}));
    b.disabled=false; b.textContent=res.ok?'Queued ✓':isRomM?'Download & import':'Download P2P';
    toast(res.ok?(res.detail||'Queued P2P download'):(res.error||'Could not start download'));
    if(res.ok) refreshPeerTransfers();
  });
  document.querySelectorAll('[data-fwant]').forEach(b=>b.onclick=async()=>{
    const r=await j('/api/v1/friends/want',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({peer_id:peerId,title:b.dataset.fwant,
        platform:b.dataset.fplat})});
    toast(r.ok?('Added — '+(r.detail||'')):(r.error||'Could not add'));
  });
  document.querySelectorAll('[data-fplay]').forEach(b=>b.onclick=async()=>{
    const peer=peerId;
    const fsOut=$('#fs-out'), seq=++netplaySeq;
    fsOut.innerHTML='<div class="empty">Comparing dumps…</div>';
    const nv=await j('/api/v1/friends/netplay',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({peer_id:peer,title:b.dataset.fplay,
        platform:b.dataset.fpplat})});
    if(stale()||!fsOut.isConnected||seq!==netplaySeq) return;
    fsOut.innerHTML=netplayVerdict(nv, (canFetch&&nv.their_sha1) ? {peer_id:peer,title:b.dataset.fplay,platform:b.dataset.fpplat,sha1:nv.their_sha1} : null);
    const cp=$('#np-copy-room');
    if(cp) cp.onclick=async()=>{try{await navigator.clipboard.writeText(nv.room||'');toast('Room code copied');}catch{toast(nv.room||'');}};
    const npf=$('#np-fetch-dump');
    if(npf) npf.onclick=async()=>{
      const origLabel=npf.textContent;
      npf.disabled=true; npf.textContent='Queueing…';
      const res=await j('/api/v1/friends/fetch',{method:'POST',headers:{'content-type':'application/json'},
        body:JSON.stringify({peer_id:peer,title:b.dataset.fplay,platform:b.dataset.fpplat,sha1:nv.their_sha1})}).catch(()=>({ok:false,error:'Request failed'}));
      if(res&&res.ok){
        npf.textContent='Queued ✓';
        toast('Queued matching dump from friend');
        refreshPeerTransfers();
      }else{
        npf.disabled=false; npf.textContent=origLabel;
        toast((res&&res.error)||'Failed');
      }
    };
  });
}

//: Netplay never reports a bare success. Each verdict says what was compared
//: and what it means, because "mismatch" is the one people otherwise spend an
//: evening blaming on their connection.
function netplayVerdict(r, fetchCtx){
  const cls=r.ok?'panel':'panel panel-warn';
  const head={
    ready:'Ready — you both have the same dump',
    unverified:'Playable, with a caveat',
    mismatch:'Same game, different dumps',
    missing:'They do not have this dump',
    unhashed:'ROMarr has not hashed your copy yet',
    error:'Could not ask'
  }[r.status]||r.status||'No answer';
  let extra='';
  if(r.room){
    extra=`<div class="row" style="margin-top:8px;align-items:center;gap:8px">
      <span>Room <code>${esc(r.room)}</code> — both servers derive this independently, so you and
      ${esc(r.friend||'your friend')} can join it without a lobby.</span>
      <button type="button" class="mini accent" id="np-copy-room">Copy room code</button></div>`;
  }
  if(fetchCtx&&(r.status==='mismatch'||r.status==='missing'||r.status==='unhashed')){
    extra+=`<div style="margin-top:8px"><button type="button" class="mini accent" id="np-fetch-dump">Fetch exact dump from ${esc(r.friend||'friend')} (P2P)</button></div>`;
  }
  if(r.sha1){
    extra+=`<div style="margin-top:6px;color:var(--dim);font-size:11.5px">
      Compared on SHA1 <code>${esc(r.sha1)}</code>, not the title.</div>`;
  }
  return `<div class="${cls}" style="margin-top:12px"><b>${esc(head)}</b>
    ${r.detail?`<div style="margin-top:6px">${esc(r.detail)}</div>`:''}
    ${extra}</div>`;
}

function sharingEditor(peer){
  const m=document.createElement('div');
  m.className='modal';
  const opt=(v,cur,label)=>`<option value="${v}"${v===cur?' selected':''}>${label}</option>`;
  m.innerHTML=`<div class="box">
    <h3>What ${esc(peer.name)} can see</h3>
    <div class="sub">Seeing and fetching are separate on purpose.</div>
    <div class="field"><label>They see</label>
      <select data-f="scope">
        ${opt('none',peer.scope,'Nothing (peered for netplay only)')}
        ${opt('platforms',peer.scope,'Only the platforms I name')}
        ${opt('verified',peer.scope,'Only DAT-verified dumps')}
        ${opt('libraries',peer.scope,'Only the libraries I pick')}
        ${opt('all',peer.scope,'Everything in my library')}
      </select></div>
    <div class="field"><label>Platforms (comma separated, for "Only the platforms I name")</label>
      <input type="text" data-f="platforms" data-list="1"
        value="${esc((peer.platforms||[]).join(', '))}" placeholder="snes, n64"></div>
    <div class="field"><label>Libraries (for "Only the libraries I pick")</label>
      <div id="p-libs" class="dim" style="font-size:12px">Loading your libraries…</div></div>
    <div class="field"><label>They may</label>
      <select data-f="access">
        ${opt('catalogue',peer.access,'See titles only — they acquire it themselves')}
        ${opt('stream',peer.access,'Play it here, no file transfer')}
        ${opt('fetch',peer.access,'Download the file from me')}
      </select>
      <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
        Download makes your server a source for this person. Choose it
        deliberately.</div></div>
    <label class="check"><input type="checkbox" data-f="delegate_users"
      ${peer.delegate_users?'checked':''}><span>Their users get this too,
      not just them</span></label>
    <label class="check"><input type="checkbox" data-f="share_emulators"
      ${peer.share_emulators?'checked':''}><span>They may install the emulators
      and BIOS files on this server</span></label>
    <div class="field"><label>Their address on your home network (optional)</label>
      <input type="text" data-f="lan_url" value="${esc(peer.lan_url||'')}"
        placeholder="http://192.168.1.20:6868">
      <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
        Tried first, so copies run at home-network speed when you are home.</div></div>
    <div class="foot">
      <button class="btn ghost" id="p-mine" title="Share everything, allow downloads and emulators">This is my own device</button>
      <button class="btn ghost sp" data-close>Cancel</button>
      <button class="btn" id="p-save">Save</button></div></div>`;
  document.body.append(m);
  j('/api/v1/library/config').catch(()=>({items:[]})).then(cfg=>{
    const box=m.querySelector('#p-libs');
    if(!box||!box.isConnected) return;
    const names=[...new Set((cfg.items||[]).map(l=>l.name).filter(Boolean))];
    const chosen=new Set(peer.libraries||[]);
    box.innerHTML=names.length?names.map(n=>`<label class="check" style="margin:2px 0">
      <input type="checkbox" data-lib="${esc(n)}"${chosen.has(n)?' checked':''}><span>${esc(n)}</span></label>`).join('')
      :'No named libraries are configured.';
  });
  m.querySelector('#p-mine').onclick=()=>{
    m.querySelector('[data-f="scope"]').value='all';
    m.querySelector('[data-f="access"]').value='fetch';
    m.querySelector('[data-f="share_emulators"]').checked=true;
    toast('Set to share everything with your own device. Press Save to keep it.');
  };
  m.onclick=e=>{ if(e.target===m||e.target.dataset.close!==undefined) closeModal(); };
  m.querySelector('#p-save').onclick=async()=>{
    const f=readForm();
    const r=await j('/api/v1/peer/policy',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({peer_id:peer.peer_id,scope:f.scope,
        access:f.access,platforms:f.platforms,
        delegate_users:f.delegate_users,share_emulators:f.share_emulators,
        lan_url:f.lan_url||'',
        libraries:[...m.querySelectorAll('[data-lib]:checked')].map(x=>x.dataset.lib)})});
    closeModal(); toast(r.error||'Saved'); go('peers');
  };
}

RENDER.portal=async()=>{
  if(window._portalTab==='mcp'){window._portalTab='shell'; go('agents'); return;}
  const version=pageVersion;
  const current=()=>version===pageVersion&&activePage==='portal';
  let fleet=null;
  const fleetRequest=j('/api/v1/hub/fleet').catch(()=>({profiles:[],kinds:{},igir:{}}));
  const libs=await j('/api/v1/library/config').catch(()=>({items:[]}));
  if(!current()) return;
  const servers=(libs.items||[]).filter(l=>l.url).map(l=>({...l}));
  if(libs.ggrequestz_url&&!servers.some(s=>s.url===libs.ggrequestz_url)){
    servers.push({name:'GG Requestz',type:'ggrequestz',url:libs.ggrequestz_url,path:libs.library_path||'/roms'});
  }
  let tab=window._portalTab||'shell';
  let currentUrl=window._portalTargetUrl||(servers[0]&&servers[0].url)||'';
  let currentName=window._portalTargetName||(servers[0]&&servers[0].name)||'Library Server';
  let useProxy=window._portalUseProxy!==undefined?window._portalUseProxy:true;
  let showShieldHelp=false;

  const isConfiguredOrigin=(u)=>{
    if(!u) return false;
    try{
      const target=new URL(u).origin;
      return servers.some(s=>{try{return new URL(s.url).origin===target;}catch{return false;}});
    }catch{return false;}
  };

  let viewGen=0, planSeq=0;
  const draw=()=>{
    viewGen++;
    const tabBar=`<div class="cat-bar" style="margin-bottom:14px">
      <span class="chip${tab==='shell'?' on':''}" data-ptab="shell">Library app</span>
      <span class="chip${tab==='fleet'?' on':''}" data-ptab="fleet">Devices</span>
    </div>`;

    if(tab==='shell'){
      const srvBtns=servers.map(s=>
        `<button class="chip${currentUrl===s.url?' on':''}" data-srvurl="${esc(s.url)}" data-srvname="${esc(s.name)}">
          ${esc(s.name)} <span class="n">(${esc(s.type||'library')})</span>
        </button>`
      ).join(' ');
      const activeSrv=servers.find(s=>s.url===currentUrl)||null;
      const canProxy=isConfiguredOrigin(currentUrl);
      const effectiveProxy=useProxy&&canProxy;
      const frameSrc=currentUrl
        ? (effectiveProxy ? ('/api/v1/portal/proxy?url='+encodeURIComponent(currentUrl)+'&_v='+viewGen) : currentUrl)
        : '';
      const popOutHref=effectiveProxy?frameSrc:(activeSrv?(activeSrv.public_url||activeSrv.url):currentUrl);

      $('#page').innerHTML=`<div class="card">
        <h3>Your library app</h3>
        <p class="help">Open your configured library frontend (<b>RomM</b>, <b>Jellyfin / JellyEmu</b>, <b>Retrom</b>, <b>Gaseous</b>, <b>Gameyfin</b>, or <b>GG Requestz</b>) right inside ROMarr, or pop it out in a new tab. Add or edit library servers in <a href="#libraries">Settings → Libraries</a>.</p>
        ${tabBar}
        <div class="row" style="margin-bottom:10px">
          ${srvBtns||'<span class="help">No library server configured yet — add one in <a href="#libraries">Settings → Libraries</a> or enter a URL below.</span>'}
          <input id="portal-url" placeholder="http://192.168.1.50:8080" value="${esc(currentUrl)}" style="flex:1;min-width:220px;padding:7px 11px;background:var(--bg);color:var(--fg);border:1px solid var(--line);border-radius:var(--r-sm)">
          <button class="btn" id="portal-load">Open</button>
          <button class="btn ghost" id="portal-rescan">Refresh Library</button>
          ${currentUrl?`<a class="btn ghost" id="portal-popout" href="${esc(popOutHref)}" target="_blank" rel="noopener noreferrer">Open in New Tab ↗</a>`:''}
        </div>
        <details class="adv" style="margin-bottom:10px"><summary>Advanced library actions (1G1R preview, Netplay hash seed, Same-Origin proxy toggle)</summary>
          <div class="row" style="margin-top:8px;flex-wrap:wrap">
            <button class="btn ghost" id="portal-1g1r">Preview 1G1R (Igir)</button>
            <button class="btn ghost" id="portal-hashes">Seed Netplay Hashes</button>
            <button class="btn ${effectiveProxy?'':'ghost'}" id="portal-shield" title="Toggle Same-Origin Authenticated Proxy">${effectiveProxy?'Proxy: Same-Origin (ON)':'Mode: Direct Iframe'}</button>
          </div>
        </details>
        <div id="portal-status"></div>
        ${currentUrl&&!canProxy?`<div class="panel-note" style="margin-bottom:12px">
          <b>Direct iframe mode:</b> <code>${esc(currentUrl)}</code> is not in <a href="#libraries">Settings → Libraries</a>, so ROMarr loads it directly in your browser instead of routing through <code>/api/v1/portal/proxy</code> (which only proxies configured library origins).
        </div>`:''}
        ${showShieldHelp?`<div class="panel-note" style="margin-bottom:12px">
          <b>Same-Origin Authenticated Proxy (${effectiveProxy?'Active':'Direct URL Mode'}):</b> For servers configured in <a href="#libraries">Settings → Libraries</a>, ROMarr can relay requests through <code>/api/v1/portal/proxy</code>, attaching your stored library credentials and removing frame-blocking headers so cross-origin cookies and mixed-content blocks do not break the embedded view.
          ${canProxy?`<button class="btn ghost sm" id="portal-toggle-mode" style="margin-left:8px">${useProxy?'Switch to Direct Iframe URL':'Switch to Same-Origin Proxy'}</button>`:''}
        </div>`:''}
        ${currentUrl
          ? `<div style="border:1px solid var(--line);border-radius:var(--r-md);overflow:hidden;background:#0d1117;height:74vh">
               <iframe id="portal-frame" src="${esc(frameSrc)}" style="width:100%;height:100%;border:0"
                 allow="fullscreen; gamepad; autoplay; clipboard-read; clipboard-write"></iframe>
             </div>`
          : `<div class="empty-cat"><b>No library server selected</b>Choose a configured library above, add one in <a href="#libraries">Settings → Libraries</a>, or paste a URL to open it here.</div>`}
      </div>`;

      if(effectiveProxy) $('#portal-popout').addEventListener('click',e=>{
        try{
          const opened=new URL($('#portal-frame').contentWindow.location.href);
          if(opened.origin!==location.origin||opened.pathname==='/api/v1/portal/proxy')return;
          const path=opened.pathname+opened.search;
          e.currentTarget.href=frameSrc+'&path='+encodeURIComponent(path)+opened.hash;
        }catch(_){ /* The default link opens the selected library. */ }
      });
      document.querySelectorAll('[data-srvurl]').forEach(b=>b.onclick=()=>{
        currentUrl=b.dataset.srvurl; currentName=b.dataset.srvname;
        window._portalTargetUrl=currentUrl; window._portalTargetName=currentName;
        draw();
      });
      $('#portal-load').onclick=()=>{
        currentUrl=$('#portal-url').value.trim();
        window._portalTargetUrl=currentUrl;
        draw();
      };
      $('#portal-shield').onclick=()=>{ showShieldHelp=!showShieldHelp; draw(); };
      const modeBtn=$('#portal-toggle-mode');
      if(modeBtn) modeBtn.onclick=()=>{ useProxy=!useProxy; window._portalUseProxy=useProxy; draw(); };
      $('#portal-rescan').onclick=async()=>{
        $('#portal-status').innerHTML='<div class="panel-note">Triggering library rescan across connected backends…</div>';
        const r=await fetch('/api/v1/command',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:'RefreshLibrary'})}).then(x=>x.json()).catch(()=>({}));
        const msg=r.message||r.error||'Library rescan triggered.';
        $('#portal-status').innerHTML='<div class="panel-note" style="border-left-color:var(--ok)">'+esc(msg)+'</div>';
      };
      $('#portal-hashes').onclick=async()=>{
        $('#portal-status').innerHTML='<div class="panel-note">Seeding Netplay SHA-256 hashes from library server…</div>';
        const r=await fetch('/api/v1/hashes/seed',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'}).then(x=>x.json()).catch(()=>({}));
        const msg=r.detail||r.error||JSON.stringify(r);
        $('#portal-status').innerHTML='<div class="panel-note" style="border-left-color:var(--ok)"><b>Netplay Hash Seed:</b> '+esc(msg)+'</div>';
      };
      $('#portal-1g1r').onclick=async()=>{
        const srv=servers.find(s=>s.url===currentUrl)||servers[0]||{};
        const libPath=srv.path||libs.library_path||'/roms';
        $('#portal-status').innerHTML='<div class="panel-note">Building Igir 1G1R verification preview for <code>'+esc(libPath)+'</code>…</div>';
        const r=await fetch('/api/v1/hub/igir',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({input_dirs:[libPath],output_dir:libPath+'/{romm}',dry_run:true,preview_only:true})}).then(x=>x.json()).catch(()=>({}));
        $('#portal-status').innerHTML='<div class="panel-note" style="border-left-color:var(--ok)"><b>Igir 1G1R Preview Command (changes nothing):</b><br><code>'+esc(r.command||'')+'</code></div>';
      };
    } else if(!fleet){
      $('#page').innerHTML=`<div class="card">${tabBar}<p class="help" role="status">Loading devices…</p></div>`;
    } else if(tab==='fleet'){
      const profiles=fleet.profiles||[];
      const fileProfiles=profiles.filter(p=>(p.kind||'files')==='files');
      const appProfiles=profiles.filter(p=>p.kind==='app');
      const selectedId=window._fleetDeviceId||(fileProfiles[0]&&fileProfiles[0].id)||(profiles[0]&&profiles[0].id)||'es-de';
      const selected=profiles.find(p=>p.id===selectedId)||profiles[0]||{id:'es-de',kind:'files',default_path:'~/ROMs',default_ssh_host:'user@device.local',igir_token:'{es}'};
      const isApp=selected.kind==='app';
      const defaultLibUrl=(servers[0]&&(servers[0].public_url||servers[0].url))||location.origin;
      const defaultSrc=libs.library_path||'/roms';
      const igirInfo=fleet.igir||{};
      const igirBadge=igirInfo.available
        ? `<span class="pill" style="border-color:var(--ok);color:var(--ok)">Igir ${esc(igirInfo.version||'installed')} ready</span>`
        : `<span class="pill" title="Run the plan on a machine that has Igir">Igir not installed here: <code>${esc(igirInfo.install_cmd||'npm install -g igir')}</code></span>`;

      const opts=[
        `<optgroup label="Copy games onto the device's ROM folder">`,
        ...fileProfiles.map(p=>`<option value="${esc(p.id)}"${p.id===selected.id?' selected':''}>${esc(p.name)}</option>`),
        `</optgroup>`,
        `<optgroup label="App on the device connects to your library server">`,
        ...appProfiles.map(p=>`<option value="${esc(p.id)}"${p.id===selected.id?' selected':''}>${esc(p.name)}</option>`),
        `</optgroup>`
      ].join('');

      const renderCard=(p)=>`<div class="pcard" data-pickdev="${esc(p.id)}" style="cursor:pointer;${p.id===selected.id?'border-color:var(--acc)':''}">
        <h4>${esc(p.name)}</h4>
        <div class="meta">
          <span class="pill">${esc(p.kind==='app'?'App / Feed':'ROM Folder')}</span>
          <span class="pill">${esc(p.category)}</span>
          <span class="pill">${esc(p.protocol)}</span>
          ${p.kind==='files'?`<span class="pill">Folder layout: ${esc(p.igir_token)}</span>`:''}
        </div>
        <div class="desc">${esc(p.description)}</div>
        ${p.default_path?`<div class="help">Default ROM folder: <code>${esc(p.default_path)}</code></div>`:''}
      </div>`;

      $('#page').innerHTML=`<div class="card">
        <div class="row" style="justify-content:space-between;align-items:center">
          <h3 style="margin:0">Put games on your devices</h3>
          ${igirBadge}
        </div>
        <p class="help" style="margin-top:6px">Get games onto handhelds, living-room boxes, and consoles in two ways: <b>copy verified ROMs into a device's ROM folder</b> (ES-DE, RetroPie, Batocera, EmuDeck, Android handhelds), or <b>point a device app at your library server</b> (Argosy, Grout, DeckRommSync, RetroArch cloud saves, console feeds). Plans are <b>non-destructive by default</b> — existing files on the device are never deleted unless Mirror is checked.</p>
        ${tabBar}
        <div class="panels" style="margin-top:8px">
          <div class="field"><label>Device or App</label>
            <select id="fl-dev" style="padding:9px 12px;background:var(--bg);color:var(--fg);border:1px solid var(--line);border-radius:var(--r-sm)">${opts}</select>
          </div>
          ${isApp?`
            <div class="field"><label>Your Library Server URL (RomM or ROMarr)</label>
              <input id="fl-liburl" value="${esc(window._fleetLibUrl||defaultLibUrl)}" placeholder="http://192.168.1.50:8080">
            </div>
          `:`
            <div class="field"><label>How ROMarr Reaches the Device</label>
              <select id="fl-trans" style="padding:9px 12px;background:var(--bg);color:var(--fg);border:1px solid var(--line);border-radius:var(--r-sm)">
                <option value="local">Local folder or mounted SMB / NFS share / SD card</option>
                <option value="ssh">SSH + rsync over LAN or Tailscale (RetroPie / Batocera / Steam Deck)</option>
                <option value="rclone">rclone remote (WebDAV / S3 / Nextcloud / cloud drive)</option>
              </select>
            </div>
            <div class="field"><label>Device ROM Folder (Igir adds <code>${esc(selected.igir_token)}</code> per platform)</label>
              <input id="fl-path" value="${esc(selected.default_path)}">
            </div>
            <div class="field"><label>SSH Host (when using SSH + rsync)</label>
              <input id="fl-host" value="${esc(selected.default_ssh_host||'pi@retropie.local')}">
            </div>
            <div class="field"><label>Source ROM Library Folder</label>
              <input id="fl-src" value="${esc(defaultSrc)}">
            </div>
            <div class="field"><label>1G1R Region Priority</label>
              <input id="fl-reg" value="USA,WORLD,EUR,JPN">
            </div>
          `}
        </div>
        ${isApp?'':`
          <div class="row" style="margin-top:8px;gap:16px">
            <label style="display:flex;align-items:center;gap:6px"><input type="checkbox" id="fl-1g1r" checked> One game, one ROM (1G1R preferred region)</label>
            <label style="display:flex;align-items:center;gap:6px"><input type="checkbox" id="fl-mirror"> Mirror folder (delete device files not in this set)</label>
          </div>
        `}
        <div class="row" style="margin-top:10px">
          <button class="btn" id="fl-plan">${isApp?'Show Setup Steps':'Build Device Sync Plan'}</button>
          ${isApp?'':`
            <a class="btn ghost" href="/api/v1/frontend/export?format=esde" target="_blank">Export ES-DE / RetroPie gamelist.xml</a>
            <a class="btn ghost" href="/api/v1/frontend/export?format=playnite" target="_blank">Export Playnite JSON</a>
            <a class="btn ghost" href="/api/v1/frontend/export?format=launchbox" target="_blank">Export LaunchBox XML</a>
          `}
        </div>
        <div id="fl-out"></div>
      </div>
      <div class="card">
        <h3>Copy Games to a Device's ROM Folder</h3>
        <p class="help">Frontends and OS images that read ROMs from a folder. Click a device to configure its sync plan.</p>
        <div class="pgrid">${fileProfiles.map(renderCard).join('')}</div>
      </div>
      <div class="card">
        <h3>Apps & Feeds That Connect to Your Library Server</h3>
        <p class="help">Companion apps, WebDAV save sync, and console homebrew installers that talk to RomM or ROMarr directly — no ROM folder copy needed.</p>
        <div class="pgrid">${appProfiles.map(renderCard).join('')}</div>
      </div>`;

      const runPlan=async()=>{
        const gen=viewGen, seq=++planSeq;
        const payload=isApp
          ? {device_id:$('#fl-dev').value, library_url:($('#fl-liburl')&&$('#fl-liburl').value.trim())||defaultLibUrl}
          : {
              device_id:$('#fl-dev').value,
              transport:$('#fl-trans').value,
              target_path:$('#fl-path').value.trim(),
              ssh_host:$('#fl-host').value.trim(),
              source_path:$('#fl-src').value.trim(),
              prefer_regions:$('#fl-reg').value.split(',').map(s=>s.trim()).filter(Boolean),
              single_1g1r:$('#fl-1g1r')?$('#fl-1g1r').checked:true,
              mirror:$('#fl-mirror')?$('#fl-mirror').checked:false
            };
        const r=await fetch('/api/v1/hub/fleet',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)}).then(x=>x.json()).catch(e=>({ok:false,error:String(e)}));
        if(gen!==viewGen||seq!==planSeq||!current()) return;
        if(!r.ok){
          $('#fl-out').innerHTML=`<div class="panel-note" style="margin-top:12px;border-left-color:var(--bad)"><b>Could not build the plan:</b> ${esc(r.error||'no answer from ROMarr')}</div>`;
          return;
        }
        if(r.kind==='app'){
          const stepsHtml=(r.setup||[]).map((s,i)=>`<div style="margin-top:6px"><b>${i+1}.</b> ${esc(s)}</div>`).join('');
          $('#fl-out').innerHTML=`<div class="panel-note" style="margin-top:12px">
            <b>Setup for ${esc((r.device&&r.device.name)||selected.name)}:</b>
            ${stepsHtml}
          </div>`;
        } else {
          const warnHtml=(r.warnings||[]).map(w=>`<div class="panel-note" style="margin-top:10px;border-left-color:var(--warn)"><b>Caution:</b> ${esc(w)}</div>`).join('');
          const stepsHtml=(r.steps||[]).map((st,i)=>`<div style="margin-top:10px">
            <b>${i+1}. ${esc(st.title)}:</b><br>
            ${st.command?`<code>${esc(st.command)}</code> <button class="btn ghost sm" data-copycmd="${esc(st.command)}">Copy</button>`:''}
            ${st.url?`<a href="${esc(st.url)}" target="_blank">${esc(st.url)}</a>`:''}
          </div>`).join('');
          $('#fl-out').innerHTML=warnHtml+`<div class="panel-note" style="margin-top:12px">
            <b>Sync plan for ${esc((r.device&&r.device.name)||selected.name)}</b> (target folder: <code>${esc(r.output_path||r.target_path||'')}</code>)
            ${stepsHtml}
            <div class="help" style="margin-top:10px">Run these on the machine that holds your library. Step 1 only reads; nothing changes until step 2.</div>
          </div>`;
          document.querySelectorAll('[data-copycmd]').forEach(b=>b.onclick=async()=>{
            try{await navigator.clipboard.writeText(b.dataset.copycmd);toast('Copied');}catch{toast('Copy failed');}
          });
        }
      };

      $('#fl-dev').onchange=()=>{
        window._fleetDeviceId=$('#fl-dev').value;
        draw();
      };
      document.querySelectorAll('[data-pickdev]').forEach(card=>card.onclick=()=>{
        window._fleetDeviceId=card.dataset.pickdev;
        draw();
      });
      const invalidatePlan=()=>{
        planSeq++;
        const out=$('#fl-out');
        if(out) out.innerHTML='';
      };
      ['#fl-mirror','#fl-1g1r','#fl-trans','#fl-path','#fl-host','#fl-src','#fl-reg','#fl-liburl'].forEach(sel=>{
        const el=$(sel);
        if(!el) return;
        el.onchange=invalidatePlan;
        if(el.tagName==='INPUT'&&el.type!=='checkbox') el.oninput=invalidatePlan;
      });
      $('#fl-plan').onclick=runPlan;
      runPlan();
    }

    document.querySelectorAll('[data-ptab]').forEach(c=>c.onclick=()=>{
      tab=c.dataset.ptab; window._portalTab=tab; draw();
    });
  };
  draw();
  fleetRequest.then(data=>{
    fleet=data;
    if(current()&&tab==='fleet')draw();
  });
};

// Chat Agent: provider setup and a streaming chat with ROMarr's own tools.
// Replies stream as NDJSON; tool calls and their results render inline, and
// actions that change something wait for the Confirm button here.
let CHAT_BUSY=false;
const chatCurrent=v=>activePage==='assistant'&&pageVersion===v;
const chatJson=s=>{try{return JSON.stringify(JSON.parse(s),null,2);}catch(_){return String(s||'');}};
function chatToolHtml(name,args,result,ok){
  const state=result===undefined?'running…':(ok?'done':'failed');
  return `<details class="chat-tool"><summary><code>${esc(name)}</code> <span class="pill">${esc(state)}</span></summary>`
    +`<div class="help">Arguments</div><pre class="chat-pre">${esc(JSON.stringify(args||{},null,2))}</pre>`
    +(result===undefined?'':`<div class="help">Result</div><pre class="chat-pre">${esc(chatJson(result))}</pre>`)+`</details>`;
}
function chatAppend(html,cls){
  const log=$('#chat-log'); if(!log) return null;
  const div=document.createElement('div'); div.className='chat-msg '+(cls||''); div.innerHTML=html;
  log.appendChild(div); log.scrollTop=log.scrollHeight; return div;
}
function chatConfirmCard(ev,version){
  const card=chatAppend(`<div class="panel-note${ev.destructive?' panel-warn':''}"><b>${ev.destructive?'Confirm removal':'Confirm action'}:</b> ${esc(ev.summary)}`
    +`<div class="row" style="margin-top:8px;gap:8px"><button class="btn" data-chat-ok>Confirm</button>`
    +`<button class="btn ghost" data-chat-no>Cancel</button></div></div>`,'chat-confirm');
  if(!card) return;
  const answer=approve=>{card.querySelectorAll('button').forEach(b=>b.disabled=true);
    chatSend('/api/v1/chat/confirm',{id:ev.id,approve},version);};
  card.querySelector('[data-chat-ok]').onclick=()=>answer(true);
  card.querySelector('[data-chat-no]').onclick=()=>answer(false);
}
// A stored tool result failed only if it carries a real error, refusal or
// cancellation. Every successful search result has `"error": null`, and the
// word alone used to mark it failed.
function chatToolFailed(content){
  try{const o=JSON.parse(content);
    return !!(o&&typeof o==='object'&&(o.error||o.declined||o.cancelled));}
  catch(_){return /"(error|declined|cancelled)"\s*:\s*(true|"[^"])/.test(String(content||''));}
}
function chatRenderHistory(messages,pending,version){
  const log=$('#chat-log'); if(!log) return; log.innerHTML='';
  const results={};
  messages.forEach(m=>{if(m.role==='tool')results[m.tool_call_id]=m;});
  messages.forEach(m=>{
    if(m.role==='user') chatAppend(esc(m.content),'chat-user');
    else if(m.role==='assistant'){
      if(m.content) chatAppend(mdLite(m.content),'chat-bot chat-md');
      (m.tool_calls||[]).forEach(c=>{const r=results[c.id];
        chatAppend(chatToolHtml(c.name,c.arguments,r?r.content:undefined,r?!chatToolFailed(r.content):false),'chat-bot');});
    }
  });
  (pending||[]).forEach(ev=>chatConfirmCard(ev,version));
  if(!messages.length) chatAppend('<span class="help">Ask about your library: “what is missing from my SNES set?”, “find Chrono Trigger for snes”, “why was that release refused?”.</span>','chat-bot');
}
async function chatSend(url,payload,version){
  if(CHAT_BUSY) return; CHAT_BUSY=true;
  const send=$('#chat-send'); if(send) send.disabled=true;
  let bot=null, tools={};
  const textNode=()=>{if(!bot) bot=chatAppend('','chat-bot'); return bot;};
  try{
    const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    if(!r.ok||!r.body){const e=await r.json().catch(()=>({}));throw new Error(e.error||('HTTP '+r.status));}
    const reader=r.body.getReader(), dec=new TextDecoder(); let buf='';
    for(;;){
      const {value,done}=await reader.read(); if(done) break;
      if(!chatCurrent(version)){reader.cancel();return;}
      buf+=dec.decode(value,{stream:true}); let nl;
      while((nl=buf.indexOf('\n'))>=0){
        const line=buf.slice(0,nl).trim(); buf=buf.slice(nl+1); if(!line) continue;
        let ev; try{ev=JSON.parse(line);}catch(_){continue;}
        if(ev.type==='text'){const n=textNode(); n.classList.add('chat-md'); n.dataset.raw=(n.dataset.raw||'')+ev.delta; n.innerHTML=mdLite(n.dataset.raw);}
        else if(ev.type==='tool_call'){bot=null; tools[ev.id]=chatAppend(chatToolHtml(ev.name,ev.arguments),'chat-bot');}
        else if(ev.type==='tool_result'){const n=tools[ev.id]; if(n) n.innerHTML=chatToolHtml(ev.name,(JSON.parse(n.querySelector('pre').textContent||'{}')),ev.result,ev.ok);}
        else if(ev.type==='confirm'){bot=null; chatConfirmCard(ev,version);}
        else if(ev.type==='notice'){chatAppend(`<span class="help">${esc(ev.message)}</span>`,'chat-bot');}
        else if(ev.type==='error'){bot=null; chatAppend(`<div class="panel-note panel-warn">${esc(ev.message)}</div>`,'chat-bot');}
      }
      const log=$('#chat-log'); if(log) log.scrollTop=log.scrollHeight;
    }
  }catch(err){chatAppend(`<div class="panel-note panel-warn">${esc(err.message||err)}</div>`,'chat-bot');}
  finally{CHAT_BUSY=false; const s=$('#chat-send'); if(s) s.disabled=false;}
}
function chatForm(){
  const v=k=>$('#chat-'+k);
  return {enabled:v('enabled').checked,provider:v('provider').value,base_url:v('base_url').value.trim(),
    model:v('model').value.trim(),api_key:v('api_key').value,tool_mode:v('tool_mode').value,
    max_steps:Number(v('max_steps').value),max_tokens:Number(v('max_tokens').value),
    token_budget:Number(v('token_budget').value)};
}
RENDER.assistant=async()=>{
  const version=pageVersion;
  $('#page').innerHTML='<div class="empty">Loading the chat agent…</div>';
  let cfg,hist;
  try{
    [cfg,hist]=await Promise.all([j('/api/v1/chat/config'),j('/api/v1/chat/history')]);
  }catch(_){ if(chatCurrent(version)) $('#page').innerHTML='<div class="empty">Could not load the chat agent. Reopen the page to retry.</div>'; return; }
  if(!chatCurrent(version)) return;
  const opt=(val,label,cur)=>`<option value="${esc(val)}"${val===cur?' selected':''}>${esc(label)}</option>`;
  const num=(k,label)=>`<div class="field"><label>${label}</label><input id="chat-${k}" type="number" min="${cfg.limits[k][0]}" max="${cfg.limits[k][1]}" value="${esc(cfg[k])}"></div>`;
  $('#page').innerHTML=`
  <style>#chat-log{max-height:60vh;overflow:auto;display:flex;flex-direction:column;gap:8px;padding:4px}
  .chat-msg{max-width:92%;white-space:pre-wrap;line-height:1.45}.chat-md{white-space:normal}.chat-md p{margin:0 0 8px}.chat-md ul,.chat-md ol{margin:4px 0 8px 18px}.chat-md .pd-table{font-size:13px}.chat-user{align-self:flex-end;background:var(--bg);padding:8px 12px;border-radius:10px}
  .chat-bot{align-self:flex-start}.chat-pre{white-space:pre-wrap;max-height:240px;overflow:auto;font-size:12px;margin:4px 0}
  .chat-tool summary{cursor:pointer}</style>
  <details class="card" ${cfg.enabled&&cfg.model?'':'open'}><summary><b>Provider settings</b> <span class="pill">${cfg.enabled?'enabled':'disabled'}</span></summary>
    <p class="help">Talk to your own model: a local Ollama, any OpenAI-compatible endpoint (LiteLLM, LM Studio, vLLM, OpenRouter…), or Anthropic. Actions that change your library always ask you to confirm here first.</p>
    <label class="check"><input id="chat-enabled" type="checkbox"${cfg.enabled?' checked':''}> Enable the chat agent</label>
    <div class="field"><label>Provider</label><select id="chat-provider">${cfg.providers.map(p=>opt(p.id,p.label,cfg.provider)).join('')}</select></div>
    <div class="field"><label>Base URL</label><input id="chat-base_url" type="text" value="${esc(cfg.base_url)}" placeholder="${esc((cfg.providers.find(p=>p.id===cfg.provider)||{}).default_url||'')}"></div>
    <div class="field"><label>API key</label><input id="chat-api_key" type="password" autocomplete="off" value="" placeholder="${cfg.api_key_set?'Saved — leave blank to keep it':'Not needed for a local Ollama'}"></div>
    <div class="field"><label>Model</label><div class="row" style="gap:8px"><input id="chat-model" type="text" list="chat-models" value="${esc(cfg.model)}" placeholder="e.g. qwen2.5:7b" style="flex:1"><button class="btn ghost" id="chat-load">Load models</button></div><datalist id="chat-models"></datalist></div>
    <div class="field"><label>Tool calling</label><select id="chat-tool_mode">${opt('auto','Auto (native, JSON fallback)',cfg.tool_mode)}${opt('native','Native tool calls only',cfg.tool_mode)}${opt('json','JSON mode (small models)',cfg.tool_mode)}</select></div>
    <div class="row" style="gap:10px;flex-wrap:wrap">${num('max_steps','Max steps')}${num('max_tokens','Max tokens per reply')}${num('token_budget','Token budget per message')}</div>
    <div class="row" style="gap:8px"><button class="btn" id="chat-save">Save</button><button class="btn ghost" id="chat-test">Test</button></div>
    <div id="chat-msg" class="testline"></div>
  </details>
  <div class="card"><div class="row" style="justify-content:space-between"><b>Chat</b><button class="btn ghost" id="chat-clear">Clear conversation</button></div>
    <div id="chat-log" aria-live="polite"></div>
    <div class="row" style="gap:8px;margin-top:10px"><textarea id="chat-input" rows="2" maxlength="4000" style="flex:1" placeholder="${hist.enabled?'Ask ROMarr…':'Enable the chat agent above first'}"></textarea><button class="btn" id="chat-send">Send</button></div>
  </div>`;
  chatRenderHistory(hist.messages||[],hist.pending||[],version);
  const say=t=>{const m=$('#chat-msg'); if(m) m.textContent=t;};
  const post=(url,body)=>fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}).then(r=>r.json());
  $('#chat-load').onclick=async()=>{say('Asking the provider…');
    const r=await post('/api/v1/chat/models',chatForm()).catch(e=>({ok:false,error:String(e)}));
    if(!chatCurrent(version)) return;
    if(!r.ok){say(r.error||'Could not list models.');return;}
    $('#chat-models').innerHTML=r.models.map(m=>`<option value="${esc(m)}">`).join('');
    say(r.models.length?`${r.models.length} model(s) found; pick one in the Model box.`:'The provider lists no models.');};
  $('#chat-test').onclick=async()=>{say('Testing…');
    const r=await post('/api/v1/chat/test',chatForm()).catch(e=>({ok:false,error:String(e)}));
    if(chatCurrent(version)) say(r.ok?r.message:(r.error||'Test failed.'));};
  $('#chat-save').onclick=async()=>{
    const r=await fetch('/api/v1/chat/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(chatForm())});
    const d=await r.json().catch(()=>({}));
    if(!chatCurrent(version)) return;
    if(!r.ok){say(d.error||'Could not save.');return;}
    say('Saved.'); go('assistant');};
  $('#chat-clear').onclick=async()=>{await fetch('/api/v1/chat/history',{method:'DELETE'});
    if(chatCurrent(version)) chatRenderHistory([],[],version);};
  const submit=()=>{const box=$('#chat-input'); const text=box.value.trim(); if(!text||CHAT_BUSY) return;
    box.value=''; chatAppend(esc(text),'chat-user'); chatSend('/api/v1/chat',{message:text},version);};
  $('#chat-send').onclick=submit;
  $('#chat-input').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();submit();}};
};
// Cloud & File Hosts (romarr/cloud_storage.py, cloud_jobs.py, premium_hosts.py).
const CLOUD_GUIDE='https://github.com/BlizzHacker/romarr/blob/main/docs/CLOUD-STORAGE.md';
let CLOUD_TIMER=null, CLOUD_SIGNIN_TIMER=null, CLOUD_PROVIDERS=null, CLOUD_BROWSE={remote:'',path:''};
const cloudCur=v=>activePage==='cloud'&&pageVersion===v;
const cloudPost=(path,body)=>fetch('/api/v1/cloud/'+path,{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify(body||{})}).then(async r=>{const d=await r.json().catch(()=>({}));
  if(!r.ok) throw new Error(d.error||('HTTP '+r.status)); return d;});
const cloudBytes=n=>{if(n==null||n==='') return '—'; n=Number(n); const u=['B','KB','MB','GB','TB','PB'];
  let i=0; while(n>=1024&&i<u.length-1){n/=1024;i++;} return (i?n.toFixed(1):n)+' '+u[i];};
const cloudSay=(id,t,bad)=>{const m=$('#'+id); if(m){m.textContent=t; m.style.color=bad?'var(--bad)':'';}};
const cloudField=(id,label,val,ph,type)=>`<div class="field"><label for="${id}">${label}</label><input id="${id}" type="${type||'text'}" value="${esc(val||'')}" placeholder="${esc(ph||'')}" autocomplete="off"></div>`;
function cloudProviderForm(p,showAdv){
  if(!p||!p.options) return '';
  return p.options.filter(o=>(showAdv||!o.advanced)&&!['client_id','client_secret'].includes(o.name)).map(o=>{
    const id='cp-'+o.name, ex=(o.examples||[]).filter(e=>e.value!=='');
    const label=esc(o.name.replace(/_/g,' '))+(o.required?' *':'')+(o.provider?` <span class="help">(${esc(o.provider.slice(0,40))})</span>`:'');
    if(o.type==='bool') return `<label class="check"><input type="checkbox" data-opt="${esc(o.name)}" id="${id}"${String(o.default)==='true'?' checked':''}> ${label} <span class="help">${esc(o.help)}</span></label>`;
    const list=ex.length?`<datalist id="${id}-dl">${ex.map(e=>`<option value="${esc(e.value)}">${esc(e.help)}</option>`).join('')}</datalist>`:'';
    return `<div class="field"><label for="${id}">${label}</label><input id="${id}" data-opt="${esc(o.name)}" type="${o.secret?'password':'text'}" autocomplete="off" placeholder="${esc(o.default||'')}"${ex.length?` list="${id}-dl"`:''}>${list}<div class="help">${esc(o.help)}</div></div>`;
  }).join('');
}
function cloudParams(){const out={};
  document.querySelectorAll('#cloud-opts [data-opt]').forEach(el=>{
    const v=el.type==='checkbox'?(el.checked?'true':'false'):el.value.trim();
    if(v!=='') out[el.dataset.opt]=v;}); return out;}
RENDER.cloud=async()=>{
  const version=pageVersion;
  if(CLOUD_TIMER){clearInterval(CLOUD_TIMER);CLOUD_TIMER=null;}
  if(CLOUD_SIGNIN_TIMER){clearInterval(CLOUD_SIGNIN_TIMER);CLOUD_SIGNIN_TIMER=null;}
  $('#page').innerHTML='<div class="empty">Loading cloud storage…</div>';
  let st;
  try{ st=await j('/api/v1/cloud'); if(st.error) throw new Error(st.error); }
  catch(e){ if(cloudCur(version)) $('#page').innerHTML=`<div class="empty">Could not load cloud storage: ${esc(e.message)}</div>`; return; }
  if(!cloudCur(version)) return;
  if(!CLOUD_PROVIDERS&&st.rclone.available){ const p=await j('/api/v1/cloud/providers').catch(()=>({rclone:[]})); CLOUD_PROVIDERS=p.rclone||[]; }
  if(!cloudCur(version)) return;
  const provs=CLOUD_PROVIDERS||[];
  const remotes=st.remotes||[];
  const ropt=(sel,filter)=>remotes.filter(filter||(()=>true)).map(r=>`<option value="${esc(r.id)}"${r.id===sel?' selected':''}>${esc(r.label)} (${esc(r.type)})</option>`).join('');
  const popt=sel=>'<option value="">Detect from the file</option>'+PLATFORMS.map(p=>`<option value="${esc(p.slug)}"${p.slug===sel?' selected':''}>${esc(p.name)}</option>`).join('');
  const kindOpt=Object.entries(st.kinds||{}).map(([k,l])=>`<option value="${k}">${esc(l)}</option>`).join('');
  const provOpt=provs.map(p=>`<option value="r:${esc(p.type)}">${esc(p.description||p.type)}${p.oauth?' — browser sign-in':''}</option>`).join('')
    +Object.entries(st.native_types||{}).map(([k,l])=>`<option value="n:${k}">${esc(l)}</option>`).join('');
  const runRow=r=>`<tr><td>${esc(r.label)}</td><td><span class="pill">${esc(r.state)}</span></td><td>${r.files||0} file(s), ${cloudBytes(r.bytes)}${r.total_bytes?' of '+cloudBytes(r.total_bytes):''}</td><td>${esc(r.started)}</td><td class="help">${esc(r.message)}</td></tr>`;
  $('#page').innerHTML=`
  <div class="card"><div class="row" style="justify-content:space-between"><b>Cloud &amp; File Hosts</b><a href="${CLOUD_GUIDE}" target="_blank" rel="noopener">Guide</a></div>
    <p class="help">Connect Google Drive, OneDrive, Dropbox, MEGA, Box, pCloud, S3/B2/Wasabi and dozens more. Back up or offload library folders, import games from a cloud folder or a Google Drive share link, back up ROMarr's settings, or mount a cloud folder as a library root. Premium Rapidgator and 1fichier accounts are used for file-host downloads; MultiUp links are split into their mirrors.</p>
    <div class="row" style="gap:16px;flex-wrap:wrap">
      <div><b>rclone</b> ${st.rclone.available?`<span class="pill">${esc(st.rclone.version||'found')}</span> <span class="help">${esc(st.rclone.path)}</span>`:'<span class="pill" style="background:var(--bad);color:#2a0b0b">not installed</span> <span class="help">Built-in Google Drive and OneDrive still work. Install rclone for every other provider (see the guide).</span>'}</div>
      <div><b>Mounts</b> ${st.fuse.available?'<span class="pill">FUSE available</span>':`<span class="pill">unavailable</span> <span class="help">${esc(st.fuse.reason)}</span>`}</div>
    </div>
    <p class="help">ROMarr uses the rclone on this server's PATH, or the one <code>ROMARR_RCLONE</code> names.${st.secrets_problem?` <b style="color:var(--bad)">${esc(st.secrets_problem)}</b>`:''}</p>
  </div>
  <div class="card"><b>Connections</b>
    ${remotes.length?`<table class="pd-table"><tr><th>Name</th><th>Provider</th><th>Engine</th><th>Space</th><th></th></tr>${remotes.map(r=>`<tr><td>${esc(r.label)}<div class="help">${esc(r.id)}</div></td><td>${esc(r.type)}</td><td>${esc(r.engine)}</td><td id="cl-q-${esc(r.id)}"><button class="btn ghost" data-quota="${esc(r.id)}">Check</button></td><td><button class="btn ghost" data-browse="${esc(r.id)}">Browse</button> <button class="btn danger" data-rdel="${esc(r.id)}">Remove</button></td></tr>`).join('')}</table>`:'<p class="help">No connections yet.</p>'}
    <details ${remotes.length?'':'open'}><summary><b>Add a connection</b></summary>
      <div class="field"><label for="cl-prov">Provider</label><select id="cl-prov">${provOpt}</select></div>
      <div class="row" style="gap:10px;flex-wrap:wrap">${cloudField('cl-name','Name (letters, digits, - and _)','','gdrive')}${cloudField('cl-label','Label','','My Google Drive')}</div>
      <div id="cl-own" class="hide"><label class="check"><input type="checkbox" id="cl-ownapp"> Use my own OAuth app (saved below) instead of rclone's shared one</label></div>
      <div id="cl-redir" class="hide"><div class="field"><label for="cl-redirect">After approving, send the browser to</label><select id="cl-redirect"><option value="paste">127.0.0.1 (I paste the address back; works anywhere)</option><option value="callback">This ROMarr's callback URL</option></select></div></div>
      <div id="cloud-opts"></div>
      <label class="check" id="cl-advwrap"><input type="checkbox" id="cl-adv"> Show advanced options</label>
      <div class="row" style="gap:8px"><button class="btn" id="cl-add">Sign in</button></div>
      <div id="cl-paste" class="hide"><ol class="help" style="margin:6px 0 10px 18px">
          <li>Approve access in the sign-in tab that just opened.</li>
          <li>That tab then shows <b>"This site can't be reached — 127.0.0.1 refused to connect"</b>. <b>That means it worked</b>: the address points at this server, not your computer.</li>
          <li>Copy the whole address from that tab's address bar (it starts <code>http://127.0.0.1:53682/</code> or <code>http://localhost:53682/</code>), come back here and press <b>Paste from clipboard</b>, or paste it into the box, then <b>Finish sign-in</b>.</li></ol>
        <div class="row" style="gap:8px;flex-wrap:wrap"><input id="cl-addr" type="text" placeholder="${esc(st.paste_redirect)}?state=…&amp;code=…" style="flex:1;min-width:240px"><button class="btn ghost" id="cl-clip">Paste from clipboard</button><button class="btn" id="cl-finish">Finish sign-in</button><button class="btn ghost" id="cl-cancel">Cancel</button></div>
        <div class="help" id="cl-left"></div></div>
      <div id="cl-msg" class="testline"></div>
    </details>
  </div>
  <div class="card"><b>Browse and import</b>
    <div class="row" style="gap:8px;flex-wrap:wrap"><select id="cl-br-remote">${ropt(CLOUD_BROWSE.remote)}</select><input id="cl-br-path" type="text" value="${esc(CLOUD_BROWSE.path)}" placeholder="folder/sub-folder" style="flex:1"><button class="btn ghost" id="cl-br-go">Open</button><button class="btn ghost" id="cl-br-up">Up</button></div>
    <div class="field"><label for="cl-br-plat">Import into platform</label><select id="cl-br-plat">${popt('')}</select></div>
    <div id="cl-br-list" class="help">Choose a connection and press Open.</div>
    <div class="row" style="gap:8px;margin-top:10px"><input id="cl-link" type="text" placeholder="https://drive.google.com/file/d/… or /drive/folders/…" style="flex:1"><button class="btn ghost" id="cl-link-go">Import share link</button></div>
    <div id="cl-br-msg" class="testline"></div>
  </div>
  <div class="card"><b>Jobs</b>
    ${(st.jobs||[]).length?`<table class="pd-table"><tr><th>Job</th><th>Kind</th><th>Connection</th><th>Every</th><th>Last run</th><th></th></tr>${st.jobs.map(x=>`<tr><td>${esc(x.name)}<div class="help">${esc(x.local_path||'')}${x.local_path?' → ':''}${esc(x.remote)}:${esc(x.remote_path||'/')}</div></td><td>${esc(x.kind)}</td><td>${esc(x.remote)}</td><td>${x.interval_hours?esc(x.interval_hours)+' h':'manual'}</td><td class="help">${esc(x.last_result||'never')}</td><td><button class="btn ghost" data-jrun="${esc(x.id)}">Run now</button> <button class="btn danger" data-jdel="${esc(x.id)}">Delete</button></td></tr>`).join('')}</table>`:'<p class="help">No jobs yet.</p>'}
    <details><summary><b>Add a job</b></summary>
      <div class="row" style="gap:10px;flex-wrap:wrap"><div class="field"><label for="cj-kind">Kind</label><select id="cj-kind">${kindOpt}</select></div>${cloudField('cj-name','Name','','Back up SNES')}<div class="field"><label for="cj-remote">Connection</label><select id="cj-remote">${ropt('')}</select></div></div>
      <div class="row" style="gap:10px;flex-wrap:wrap">${cloudField('cj-rpath','Cloud folder','','ROMarr/snes')}<span id="cj-localw">${cloudField('cj-local','Local folder','','/library/roms/snes')}</span><span id="cj-platw" class="hide"><div class="field"><label for="cj-plat">Platform</label><select id="cj-plat">${popt('')}</select></div></span>${cloudField('cj-hours','Run every (hours, 0 = manual)','0','24','number')}<span id="cj-keepw" class="hide">${cloudField('cj-keep','Keep newest','14','14','number')}</span></div>
      <label class="check hide" id="cj-confw"><input type="checkbox" id="cj-confirm"> I understand offload deletes each local file after it is uploaded and checked</label>
      <button class="btn" id="cj-save">Save job</button><div id="cj-msg" class="testline"></div>
    </details>
    <div id="cl-runs">${(st.runs||[]).length?`<table class="pd-table"><tr><th>Run</th><th>State</th><th>Progress</th><th>Started</th><th>Result</th></tr>${st.runs.map(runRow).join('')}</table>`:''}</div>
  </div>
  <div class="card"><b>Mounts</b> <span class="help">An rclone mount makes a cloud folder a local folder, usable as a library root (Settings → Libraries).</span>
    ${!st.fuse.available?`<p class="help" style="color:var(--warn)"><b>FUSE is unavailable on this server:</b> ${esc(st.fuse.reason||'Grant /dev/fuse and SYS_ADMIN to mount cloud folders.')}</p>`:''}
    ${remotes.length&&!remotes.some(r=>r.engine==='rclone')?`<p class="help" style="color:var(--warn)">Your current cloud connection uses the built-in engine (for browsing, backups and imports). To mount a cloud folder as a local filesystem path, add a connection using an <b>rclone</b> provider above.</p>`:''}
    ${(st.mounts||[]).length?`<table class="pd-table"><tr><th>Folder</th><th>Cloud</th><th>Cache</th><th>State</th><th></th></tr>${st.mounts.map(m=>`<tr><td>${esc(m.mount_point)}</td><td>${esc(m.remote)}:${esc(m.remote_path||'/')}</td><td>${esc(m.cache_mode)}</td><td>${(st.mount_states||{})[m.id]?'<span class="pill">mounted</span>':'not mounted'}</td><td><button class="btn ghost" data-mon="${esc(m.id)}">${(st.mount_states||{})[m.id]?'Unmount':'Mount'}</button> <button class="btn danger" data-mdel="${esc(m.id)}">Delete</button></td></tr>`).join('')}</table>`:''}
    <div id="cm-msg" class="testline"></div>
    <details><summary><b>Add a mount</b></summary>
      <div class="row" style="gap:10px;flex-wrap:wrap"><div class="field"><label for="cm-remote">Connection</label><select id="cm-remote">${ropt('',r=>r.engine==='rclone')}</select></div>${cloudField('cm-rpath','Cloud folder','','ROMs')}${cloudField('cm-point','Mount folder (empty)','','/mnt/cloud-roms')}<div class="field"><label for="cm-cache">Cache</label><select id="cm-cache"><option>full</option><option>writes</option><option>minimal</option><option>off</option></select></div>${cloudField('cm-max','Cache limit (GB)','10','10','number')}</div>
      <label class="check"><input type="checkbox" id="cm-auto" checked> Mount when ROMarr starts</label> <label class="check"><input type="checkbox" id="cm-other"> Let other users (RomM, Plex) read it (needs user_allow_other in /etc/fuse.conf)</label>
      <button class="btn" id="cm-save">Save mount</button>
    </details>
  </div>
  <div class="card"><b>Your own OAuth apps</b> <span class="help">Optional for rclone; required for the built-in Google Drive and OneDrive. Register the paste-back address (Google: <code>${esc(st.paste_redirects.gdrive)}</code>, Microsoft: <code>${esc(st.paste_redirects.onedrive)}</code>) and, for the direct return, <code>${esc(location.origin)}/api/v1/cloud/oauth/callback</code></span>
    ${['gdrive','onedrive'].map(p=>`<div class="row" style="gap:10px;flex-wrap:wrap;align-items:flex-end"><b style="min-width:110px">${p==='gdrive'?'Google':'Microsoft'}</b>${cloudField('ca-id-'+p,'Client id',st.apps[p].client_id,'')}${cloudField('ca-sec-'+p,'Client secret','',st.apps[p].secret_set?'Saved — leave blank to keep it':(p==='onedrive'?'Not needed for a public client':''),'password')}<button class="btn ghost" data-app="${p}">Save</button></div>`).join('')}
    <div id="ca-msg" class="testline"></div>
  </div>
  <div class="card"><b>File-host accounts</b> <span class="help">Used when a release links to the host. Debrid services are set up under Download Clients.</span>
    <div class="row" style="gap:10px;flex-wrap:wrap;align-items:flex-end"><b style="min-width:110px">Rapidgator ${st.hosts.rapidgator.set?'<span class="pill">saved</span>':''}</b>${cloudField('ch-rg-login','E-mail',st.hosts.rapidgator.login,'')}${cloudField('ch-rg-pass','Password','',st.hosts.rapidgator.set?'Saved — leave blank to keep it':'','password')}${cloudField('ch-rg-code','2FA code (if enabled)','','')}<button class="btn ghost" id="ch-rg-save">Save &amp; test</button>${st.hosts.rapidgator.set?'<button class="btn danger" data-hdel="rapidgator">Remove</button>':''}</div>
    <div class="row" style="gap:10px;flex-wrap:wrap;align-items:flex-end"><b style="min-width:110px">1fichier ${st.hosts['1fichier'].set?'<span class="pill">saved</span>':''}</b>${cloudField('ch-1f-key','API key','',st.hosts['1fichier'].set?'Saved — leave blank to keep it':'Premium accounts: My account → Parameters','password')}<button class="btn ghost" id="ch-1f-save">Save &amp; test</button>${st.hosts['1fichier'].set?'<button class="btn danger" data-hdel="1fichier">Remove</button>':''}</div>
    <p class="help">MultiUp links need no account: ROMarr reads the mirrors behind each link and tries them in turn.</p>
    <div id="ch-msg" class="testline"></div>
  </div>`;
  const reload=()=>{ if(cloudCur(version)) go('cloud'); };
  const act=async(fn,msgId,okText,thenReload)=>{try{const r=await fn(); if(!cloudCur(version)) return r; cloudSay(msgId,r&&r.warning?r.warning:(okText||'Done.')); if(thenReload) setTimeout(reload,600); return r;}
    catch(e){ if(cloudCur(version)) cloudSay(msgId,e.message,true); }};
  // provider form
  const pick=(keep)=>{const v=$('#cl-prov').value||''; const [eng,type]=v.split(':');
    const p=eng==='r'?provs.find(x=>x.type===type):null;
    const typed=keep?cloudParams():{};
    $('#cloud-opts').innerHTML=eng==='r'?cloudProviderForm(p,$('#cl-adv').checked):'';
    document.querySelectorAll('#cloud-opts [data-opt]').forEach(el=>{const k=el.dataset.opt;
      if(!(k in typed)) return; if(el.type==='checkbox') el.checked=typed[k]==='true'; else el.value=typed[k];});
    $('#cl-advwrap').classList.toggle('hide',eng!=='r');
    $('#cl-own').classList.toggle('hide',!(eng==='r'&&(type==='drive'||type==='onedrive')));
    $('#cl-redir').classList.toggle('hide',eng!=='n');
    $('#cl-add').textContent=(eng==='n'||(p&&p.oauth))?'Sign in':'Save connection';
    if(!$('#cl-name').value) $('#cl-name').placeholder=(type||'cloud').replace(/[^A-Za-z0-9_-]/g,'');};
  if($('#cl-prov')){ $('#cl-prov').onchange=()=>pick(false); $('#cl-adv').onchange=()=>pick(true); pick(false); }
  $('#cl-add')&&($('#cl-add').onclick=async()=>{const [eng,type]=($('#cl-prov').value||'').split(':');
    const p=eng==='r'?provs.find(x=>x.type===type):null;
    const name=$('#cl-name').value.trim()||$('#cl-name').placeholder, label=$('#cl-label').value.trim();
    const params=cloudParams();
    // A Drive service account or a Box JWT config signs in without a browser.
    if(eng==='r'&&p&&(!p.oauth||params.service_account_file||params.service_account_credentials||params.box_config_file)){
      return act(()=>cloudPost('remotes',{name,label,type,params}),'cl-msg','Connected.',true); }
    const tab=window.open('about:blank','_blank');
    try{const r=await cloudPost('signin/start',{engine:eng==='n'?'native':'rclone',type,name,label,params,
        use_own_app:$('#cl-ownapp').checked,redirect:$('#cl-redirect').value,base_url:location.origin});
      if(tab) tab.location.href=r.url; else window.open(r.url,'_blank');
      if(!cloudCur(version)) return;
      if(r.mode==='paste'){ $('#cl-paste').classList.remove('hide'); cloudSay('cl-msg','Waiting for you to approve and paste the address…');
        // Its own handle: CLOUD_TIMER may be polling a running job.
        const until=Date.now()+600000; if(CLOUD_SIGNIN_TIMER) clearInterval(CLOUD_SIGNIN_TIMER);
        const tick=setInterval(()=>{const el=$('#cl-left'); if(!cloudCur(version)||!el){clearInterval(tick);if(CLOUD_SIGNIN_TIMER===tick)CLOUD_SIGNIN_TIMER=null;return;}
          const s=Math.max(0,Math.round((until-Date.now())/1000));
          el.textContent=s?`This sign-in waits ${Math.floor(s/60)}:${String(s%60).padStart(2,'0')} more.`:'This sign-in expired: press Sign in again.';
          if(!s){clearInterval(tick);if(CLOUD_SIGNIN_TIMER===tick)CLOUD_SIGNIN_TIMER=null;return;}
          // A browser that reaches the server's listener directly finishes the
          // sign-in with nothing pasted: notice it and show the new connection.
          if(s%3===0) j('/api/v1/cloud').then(now=>{ if(!cloudCur(version)||CLOUD_SIGNIN_TIMER!==tick) return;
            const done=now&&now.last_signin||{};
            if(done.remote){clearInterval(tick);CLOUD_SIGNIN_TIMER=null;cloudSay('cl-msg','Signed in and saved.');setTimeout(reload,800);}
            else if(done.error){clearInterval(tick);CLOUD_SIGNIN_TIMER=null;cloudSay('cl-msg',done.error,true);}
          }).catch(()=>{});},1000);
        CLOUD_SIGNIN_TIMER=tick; }
      else cloudSay('cl-msg','Approve in the new tab; it comes back here when done.');
    }catch(e){ if(tab) tab.close(); if(cloudCur(version)) cloudSay('cl-msg',e.message,true); }});
  $('#cl-clip')&&($('#cl-clip').onclick=async()=>{const form=$('#cl-paste');
    try{const t=(await navigator.clipboard.readText()).trim();
      if(!cloudCur(version)||$('#cl-paste')!==form) return;   // the page was re-rendered meanwhile
      if(!/^http:[/][/](127[.]0[.]0[.]1|localhost):53682[/]/.test(t)){cloudSay('cl-msg','The clipboard does not hold the 127.0.0.1:53682 address yet; copy it from the sign-in tab first.',true);return;}
      $('#cl-addr').value=t; $('#cl-finish').click();}
    catch(e){if(cloudCur(version)&&$('#cl-paste')===form) cloudSay('cl-msg','The browser would not share the clipboard; paste into the box instead.',true);}});
  $('#cl-finish')&&($('#cl-finish').onclick=()=>act(()=>cloudPost('signin/finish',{address:$('#cl-addr').value.trim()}),'cl-msg','Signed in and saved.',true));
  $('#cl-cancel')&&($('#cl-cancel').onclick=()=>act(()=>cloudPost('signin/cancel'),'cl-msg','Cancelled.',true));
  document.querySelectorAll('[data-rdel]').forEach(b=>b.onclick=()=>{ if(confirm('Remove this connection? Files in the cloud are not touched.')) act(()=>cloudPost('remotes/delete',{id:b.dataset.rdel}),'cl-msg','Removed.',true);});
  document.querySelectorAll('[data-quota]').forEach(b=>b.onclick=async()=>{const cell=$('#cl-q-'+b.dataset.quota); cell.textContent='…';
    try{const a=await j('/api/v1/cloud/about?remote='+encodeURIComponent(b.dataset.quota)); if(a.error) throw new Error(a.error);
      cell.textContent=(a.used==null&&a.total==null&&a.free==null)?'Not reported by this provider'
        :`${cloudBytes(a.used)} used of ${a.total?cloudBytes(a.total):'unlimited'}${a.free!=null?' ('+cloudBytes(a.free)+' free)':''}`;}
    catch(e){cell.textContent=e.message;}});
  // browse
  let browseSeq=0;
  const browse=async()=>{const remote=$('#cl-br-remote').value, path=$('#cl-br-path').value.trim().replace(/^\/+|\/+$/g,'');
    CLOUD_BROWSE={remote,path}; if(!remote) return; $('#cl-br-list').textContent='Loading…';
    const mine=++browseSeq;
    const d=await j('/api/v1/cloud/browse?remote='+encodeURIComponent(remote)+'&path='+encodeURIComponent(path)).catch(e=>({error:String(e)}));
    if(!cloudCur(version)||mine!==browseSeq) return;   // a newer browse owns the list now
    if(d.error){ $('#cl-br-list').textContent=d.error; return; }
    const isRclone=(remotes.find(r=>r.id===remote)||{}).engine==='rclone';
    $('#cl-br-list').innerHTML=d.entries.length?`<table class="pd-table">${d.entries.map(e=>`<tr><td>${e.is_dir?'📁 <a href="#" data-open="'+esc(e.path)+'">'+esc(e.name)+'</a>':esc(e.name)}</td><td>${e.is_dir?'':cloudBytes(e.size)}</td><td><button class="btn ghost" data-imp="${esc(e.path)}">Import${e.is_dir?' folder':''}</button>${isRclone?` <button class="btn ghost" data-share="${esc(e.path)}">Share link</button>`:''}</td></tr>`).join('')}</table>${d.truncated?'<p class="help">Showing the first 5,000.</p>':''}`:'<p class="help">Empty folder.</p>';
    document.querySelectorAll('[data-open]').forEach(a=>a.onclick=ev=>{ev.preventDefault(); $('#cl-br-path').value=a.dataset.open; browse();});
    document.querySelectorAll('[data-imp]').forEach(b=>b.onclick=()=>act(()=>cloudPost('import',{remote,path:b.dataset.imp,platform:$('#cl-br-plat').value}),'cl-br-msg','Import started; see Jobs → runs below.',true));
    document.querySelectorAll('[data-share]').forEach(b=>b.onclick=async()=>{const r=await act(()=>cloudPost('link',{remote,path:b.dataset.share}),'cl-br-msg','');
      if(r&&r.url) cloudSay('cl-br-msg','Share link: '+r.url);});};
  $('#cl-br-go').onclick=browse;
  document.querySelectorAll('[data-browse]').forEach(b=>b.onclick=()=>{$('#cl-br-remote').value=b.dataset.browse;
    $('#cl-br-path').value=''; browse(); $('#cl-br-remote').scrollIntoView({behavior:'smooth',block:'center'});});
  $('#cl-br-up').onclick=()=>{const p=$('#cl-br-path').value.replace(/\/+$/,''); $('#cl-br-path').value=p.includes('/')?p.slice(0,p.lastIndexOf('/')):''; browse();};
  if(CLOUD_BROWSE.remote&&remotes.some(r=>r.id===CLOUD_BROWSE.remote)) browse();
  $('#cl-link-go').onclick=()=>act(()=>cloudPost('import',{remote:$('#cl-br-remote').value,link:$('#cl-link').value.trim(),platform:$('#cl-br-plat').value}),'cl-br-msg','Import started; see Jobs → runs below.',true);
  // jobs
  const kind=()=>{const k=$('#cj-kind').value; $('#cj-localw').classList.toggle('hide',k==='import'||k==='settings');
    $('#cj-platw').classList.toggle('hide',k!=='import'); $('#cj-keepw').classList.toggle('hide',k!=='settings');
    $('#cj-confw').classList.toggle('hide',k!=='offload');};
  $('#cj-kind').onchange=kind; kind();
  $('#cj-save').onclick=()=>act(()=>cloudPost('jobs',{kind:$('#cj-kind').value,name:$('#cj-name').value.trim(),remote:$('#cj-remote').value,
    remote_path:$('#cj-rpath').value.trim(),local_path:$('#cj-local').value.trim(),platform:$('#cj-plat').value,
    interval_hours:Number($('#cj-hours').value||0),keep:Number($('#cj-keep').value||14),confirm:$('#cj-confirm').checked}),'cj-msg','Saved.',true);
  document.querySelectorAll('[data-jrun]').forEach(b=>b.onclick=()=>act(()=>cloudPost('jobs/run',{id:b.dataset.jrun}),'cj-msg','Started.',true));
  document.querySelectorAll('[data-jdel]').forEach(b=>b.onclick=()=>{ if(confirm('Delete this job? Nothing in the cloud or the library is touched.')) act(()=>cloudPost('jobs/delete',{id:b.dataset.jdel}),'cj-msg','Deleted.',true);});
  // mounts
  $('#cm-save').onclick=()=>act(()=>cloudPost('mounts',{remote:$('#cm-remote').value,remote_path:$('#cm-rpath').value.trim(),mount_point:$('#cm-point').value.trim(),
    cache_mode:$('#cm-cache').value,cache_max_gb:Number($('#cm-max').value||10),auto:$('#cm-auto').checked,allow_other:$('#cm-other').checked}),'cm-msg','Saved.',true);
  document.querySelectorAll('[data-mon]').forEach(b=>b.onclick=async()=>{const on=(st.mount_states||{})[b.dataset.mon];
    b.disabled=true; cloudSay('cm-msg',on?'Unmounting…':'Mounting…');
    const r=await act(()=>cloudPost(on?'mounts/unmount':'mounts/mount',{id:b.dataset.mon}),'cm-msg',on?'Unmounted.':'Mounted.',true);
    if(!r&&cloudCur(version)) b.disabled=false;});
  document.querySelectorAll('[data-mdel]').forEach(b=>b.onclick=()=>{ if(confirm('Delete this mount? It is unmounted first; cloud files are not touched.')) act(()=>cloudPost('mounts/delete',{id:b.dataset.mdel}),'cm-msg','Deleted.',true);});
  // apps and hosts
  document.querySelectorAll('[data-app]').forEach(b=>b.onclick=()=>{const p=b.dataset.app;
    act(()=>cloudPost('apps',{provider:p,client_id:$('#ca-id-'+p).value.trim(),client_secret:$('#ca-sec-'+p).value}),'ca-msg','Saved.',true);});
  $('#ch-rg-save').onclick=async()=>{const r=await act(()=>cloudPost('hosts',{kind:'rapidgator',login:$('#ch-rg-login').value.trim(),password:$('#ch-rg-pass').value,code:$('#ch-rg-code').value.trim()}),'ch-msg','');
    if(r) {cloudSay('ch-msg',`Rapidgator signed in${r.premium?' (premium)':' — the account is not premium, so downloads will be refused'}.`); setTimeout(reload,1500);}};
  $('#ch-1f-save').onclick=async()=>{const r=await act(()=>cloudPost('hosts',{kind:'1fichier',api_key:$('#ch-1f-key').value.trim()}),'ch-msg','');
    if(r) {cloudSay('ch-msg',`1fichier key accepted${r.premium?' (premium)':' — downloads need a premium account'}.`); setTimeout(reload,1500);}};
  document.querySelectorAll('[data-hdel]').forEach(b=>b.onclick=()=>{ if(confirm('Remove this account from ROMarr?')) act(()=>cloudPost('hosts/delete',{kind:b.dataset.hdel}),'ch-msg','Removed.',true);});
  // live run progress
  if((st.runs||[]).some(r=>r.state==='running')){
    CLOUD_TIMER=setInterval(async()=>{ if(!cloudCur(version)){clearInterval(CLOUD_TIMER);CLOUD_TIMER=null;return;}
      const d=await j('/api/v1/cloud/runs').catch(()=>null); if(!d||!cloudCur(version)) return;
      $('#cl-runs').innerHTML=`<table class="pd-table"><tr><th>Run</th><th>State</th><th>Progress</th><th>Started</th><th>Result</th></tr>${d.runs.map(runRow).join('')}</table>`;
      if(!d.runs.some(r=>r.state==='running')){clearInterval(CLOUD_TIMER);CLOUD_TIMER=null;}},3000);
  }
};
RENDER.agents=async()=>{
  const version=pageVersion;
  const mcp=await j('/api/v1/mcp').catch(()=>({tools:[],mcp_client_config:{}}));
  if(version!==pageVersion||activePage!=='agents') return;
    const endpoint=location.origin+'/api/v1/mcp';
    const configs={
      claude:JSON.stringify({mcpServers:{romarr:{type:'http',url:endpoint,headers:{'X-Api-Key':'<YOUR_ROMARR_API_KEY>'}}}},null,2),
      codex:'[mcp_servers.romarr]\nurl = '+JSON.stringify(endpoint)+'\nbearer_token_env_var = "ROMARR_API_KEY"\n',
      hermes:'mcp_servers:\n  romarr:\n    url: '+JSON.stringify(endpoint)+'\n    headers:\n      X-Api-Key: "<YOUR_ROMARR_API_KEY>"\n',
      antigravity:JSON.stringify({mcpServers:{romarr:{serverUrl:endpoint,headers:{'X-Api-Key':'<YOUR_ROMARR_API_KEY>'}}}},null,2),
      stdio:JSON.stringify({mcpServers:{romarr:{command:'<PYTHON_WITH_ROMARR>',args:['<ABSOLUTE_PATH_TO_ROMARR_MCP_PY>'],env:{ROMARR_URL:location.origin,ROMARR_API_KEY:'<YOUR_ROMARR_API_KEY>'}}}},null,2)
    };
    const toolCards=(mcp.tools||[]).map(t=>`<div class="pcard"><h4><code>${esc(t.name)}</code></h4><div class="desc">${esc(t.description)}</div></div>`).join('');
    $('#page').innerHTML=`<div class="card"><h3>Connect an AI agent to your ROMarr</h3>
      <p class="help">Use your own server address and API key with Claude, Codex, Hermes, Antigravity, or another MCP client. Read-only tools show cached library, activity, history, platforms and counts.</p>
      <p><b>Your MCP endpoint:</b> <code>${esc(endpoint)}</code></p>
      <p class="help">Replace the key placeholder in your client settings. Your key is never included in this example. Use HTTPS for connections outside this device, or an SSH tunnel.</p>
      <label>Client <select id="mcp-client"><option value="claude">Claude Code</option><option value="codex">Codex</option><option value="hermes">Hermes</option><option value="antigravity">Antigravity</option><option value="stdio">Other clients using stdio</option></select></label>
      <pre id="mcp-config" style="white-space:pre-wrap;overflow-wrap:anywhere"></pre>
      <button class="btn" id="mcp-copy">Copy connection example</button>
      <p class="help">Codex reads ROMARR_API_KEY from its environment. Stdio needs Python with ROMarr's requests dependency and a local ROMarr checkout, or the standalone bridge file. See the <a href="https://github.com/BlizzHacker/romarr/blob/main/docs/MCP.md" target="_blank" rel="noopener">connection guide</a> for setup and supported transports.</p>
      <p class="help">Writes are disabled by default. A server owner may explicitly allow adding Wanted entries and requesting a background library refresh. This connector does not run shell commands, browse files, control your desktop, or forward arbitrary API calls.</p>
    </div><div class="card"><h3>Available read tools</h3><div class="pgrid">${toolCards}</div></div>
    <div class="card"><h3>Optional desktop control</h3><p class="help"><a href="https://github.com/BlizzHacker/open-eyes" target="_blank" rel="noopener">Open-Eyes</a> is a separate desktop-control integration. It is optional and is not needed to connect to ROMarr.</p></div>`;
    const config=()=>configs[$('#mcp-client').value];
    $('#mcp-client').onchange=()=>{$('#mcp-config').textContent=config();};
    $('#mcp-client').onchange();
    $('#mcp-copy').onclick=async()=>{try{await navigator.clipboard.writeText(config());toast('Copied connection example');}catch{toast('Copy failed');}};
};

// Handheld Sync: the built-in plugin that brings RetroBridge's curate, project
// and deploy workflow to ROMarr. Every RomM read, projection and push is a job
// on the server; this page starts jobs and polls /api/v1/handheld/job.
let HH_TIMER=null, HH_TAB='overview';
const hhCur=v=>activePage==='handheld'&&pageVersion===v;
const hhPost=(url,body)=>fetch(url,{method:'POST',headers:{'content-type':'application/json'},
  body:JSON.stringify(body||{})}).then(async r=>{const d=await r.json().catch(()=>({}));
  if(!r.ok) throw new Error(d.error||('HTTP '+r.status)); return d;});
const hhList=v=>String(v||'').split(/[\s,]+/).map(s=>s.trim()).filter(Boolean);
const hhJson=(text,fallback)=>{const t=String(text||'').trim(); if(!t) return fallback; return JSON.parse(t);};
RENDER.handheld=async()=>{
  const version=pageVersion;
  if(HH_TIMER){clearInterval(HH_TIMER);HH_TIMER=null;}
  $('#page').innerHTML='<div class="empty">Loading Handheld Sync…</div>';
  const cat=await j('/api/v1/plugins/builtin').catch(()=>({plugins:[]}));
  if(!hhCur(version)) return;
  const plugin=(cat.plugins||[]).find(p=>p.slug==='handheld-sync')||{};
  const about=`<p class="help">${esc(plugin.summary||'')}</p>
    <p class="help">${esc(plugin.credit||'')} ${esc(plugin.licence_note||'')}</p>`;
  if(!plugin.enabled){
    $('#page').innerHTML=`<div class="card"><h3>Handheld Sync</h3>${about}
      <div class="row"><button class="btn" id="hh-on">Turn on Handheld Sync</button>
      <a class="btn ghost" href="${esc(plugin.upstream_url||'https://github.com/gerpy/retrobridge')}" target="_blank" rel="noopener noreferrer">RetroBridge on GitHub</a></div></div>`;
    $('#hh-on').onclick=async()=>{try{await hhPost('/api/v1/plugins/builtin/toggle',{slug:'handheld-sync',enabled:true});toast('Handheld Sync is on');RENDER.handheld();}catch(e){toast(e.message);}};
    return;
  }
  let st, presets, tables;
  try{
    [st,presets,tables]=await Promise.all([j('/api/v1/handheld/status'),j('/api/v1/handheld/presets'),j('/api/v1/handheld/mappings')]);
    if(st.error) throw new Error(st.error);
  }catch(e){ if(hhCur(version)) $('#page').innerHTML=`<div class="empty">Could not load Handheld Sync: ${esc(e.message)}</div>`; return; }
  if(!hhCur(version)) return;
  const names=(tables.tables||[]).map(t=>t.name);
  const opts=(list,sel)=>list.map(n=>`<option value="${esc(n)}"${n===sel?' selected':''}>${esc(n)}</option>`).join('');
  const tabs=[['overview','Overview'],['project','Projections'],['deploy','Deploy'],['mappings','Mappings'],['tools','Collection tools'],['audits','Audits']];
  const jobBox=`<div class="card" id="hh-job-card"><h3>Current job</h3><div id="hh-job" class="help">No job yet.</div>
    <div class="row"><button class="btn ghost" id="hh-cancel">Cancel job</button><button class="btn ghost" id="hh-reset">Reset stuck job</button></div></div>`;
  const presetRows=(kind)=>(presets[kind]||[]).map(p=>`<tr><td>${esc(p.name)}</td>
    <td>${esc(p.target||p.source||'')}</td><td>${esc(p.mapping||(p.endpoints&&((p.endpoints.lan||{}).host||(p.endpoints.wan||{}).host))||'')}</td>
    <td class="rowact" style="flex-wrap:wrap;gap:4px">
    <button class="btn ghost" data-hh-edit="${esc(kind)}" data-name="${esc(p.name)}">Edit</button>
    ${kind.startsWith('project')?`<button class="btn ghost" data-hh-plan="${esc(kind)}" data-name="${esc(p.name)}">Dry run</button>
      <button class="btn" data-hh-apply="${esc(kind)}" data-name="${esc(p.name)}">Apply</button>`
     :`<button class="btn ghost" data-hh-test="${esc(kind)}" data-name="${esc(p.name)}">Test SFTP</button>
      <button class="btn ghost" data-hh-dry="${esc(kind)}" data-name="${esc(p.name)}">Dry run</button>
      <button class="btn" data-hh-push="${esc(kind)}" data-name="${esc(p.name)}">Push</button>`}
    <button class="btn ghost" data-hh-copy="${esc(kind)}" data-name="${esc(p.name)}">Copy for ${kind.endsWith('rom')?'BIOS':'ROMs'}</button>
    <button class="btn ghost" data-hh-del="${esc(kind)}" data-name="${esc(p.name)}">Delete</button></td></tr>`).join('')
    ||'<tr><td colspan="4" class="help">No presets yet.</td></tr>';
  const projectForm=(kind)=>`<details class="adv"><summary>New or edited ${kind==='project-rom'?'ROM':'BIOS'} projection preset</summary>
    <div class="grid2">
      <label>Name<input id="${kind}-name"></label>
      <label>Folder under the projections folder<input id="${kind}-target" placeholder="RG35XX"></label>
      <label>Mapping table<select id="${kind}-mapping">${opts(names.filter(n=>n.startsWith(kind==='project-rom'?'roms-':'bios-')))}</select></label>
      <label>Platforms<select id="${kind}-pmode"><option value="all">All platforms</option><option value="include">Only these</option><option value="exclude">All but these</option></select></label>
      <label>Platform slugs (comma separated)<input id="${kind}-pslugs" placeholder="gba, snes, psx"></label>
      ${kind==='project-rom'?`<label>Multi-disc games<select id="${kind}-multi">
        <option value="folder">One folder per game</option><option value="folder-m3u">One folder per game, named Game.m3u (ES-DE)</option>
        <option value="m3u-root">.m3u at the system root, discs in a hidden folder</option><option value="flat">Flat, all files side by side</option></select></label>
      <label>Protected packs to switch off (comma separated)<input id="${kind}-packs" placeholder="frontends"></label>`:''}
    </div>
    ${kind==='project-rom'?`<label>Collections and arcade routing (JSON, optional)
      <textarea id="${kind}-adv" rows="6" placeholder='{"collections":{"blocks":[{"all":["Favourites"],"none":["Hacks"]}],"scope":"platforms"},"arcade":{"sources":{"mame":{"enabled":false}},"priority":["fbneo","mame"],"overrides":{}}}'></textarea></label>`:''}
    <div class="row"><button class="btn" data-hh-save="${kind}">Save preset</button></div></details>`;
  const deployForm=(kind)=>`<details class="adv"><summary>New or edited ${kind==='deploy-rom'?'ROM':'BIOS'} deploy preset</summary>
    <div class="grid2">
      <label>Name<input id="${kind}-name"></label>
      <label>Projection folder to push<input id="${kind}-source" placeholder="RG35XX"></label>
      <label>SSH user<input id="${kind}-user" placeholder="root"></label>
      <label>SSH password<input id="${kind}-pass" type="password" autocomplete="new-password" placeholder="leave empty to keep"></label>
      <label>Device folder<input id="${kind}-path" placeholder="${kind==='deploy-rom'?'/userdata/roms':'/userdata/bios'}"></label>
      <label>Address to use<select id="${kind}-use"><option value="lan">LAN</option><option value="wan">WAN</option></select></label>
      <label>LAN host<input id="${kind}-lanhost" placeholder="192.168.1.50"></label>
      <label>LAN port and bandwidth limit<input id="${kind}-lanport" placeholder="22, off"></label>
      <label>WAN host (Tailscale etc.)<input id="${kind}-wanhost"></label>
      <label>WAN port and bandwidth limit<input id="${kind}-wanport" placeholder="22, 2M"></label>
      ${kind==='deploy-rom'?`<label>Stop if more than this many deletes<input id="${kind}-maxdel" type="number" value="200"></label>`:''}
      <label>Exclude templates<span>${Object.keys(st.templates||{}).map(t=>`<label class="inline"><input type="checkbox" data-hh-tpl="${kind}" value="${esc(t)}"> ${esc(t)}</label>`).join(' ')}</span></label>
    </div>
    <label>Per-system excludes (JSON, optional)<textarea id="${kind}-excl" rows="3" placeholder='{"psx":["*.sbi"]}'></textarea></label>
    <div class="row"><button class="btn" data-hh-save="${kind}">Save preset</button></div></details>`;
  const table=(kind,title,cols)=>`<div class="card"><h3>${title}</h3>
    <table class="tbl"><thead><tr><th>Name</th><th>${cols[0]}</th><th>${cols[1]}</th><th></th></tr></thead><tbody>${presetRows(kind)}</tbody></table>
    ${kind.startsWith('project')?projectForm(kind):deployForm(kind)}</div>`;
  const s=st.settings||{};
  const views={
    overview:()=>`<div class="card"><h3>Handheld Sync</h3>${about}
      <div class="grid2"><label>Projections folder (same disk as the library)<input id="hh-root" value="${esc(s.projections_root)}" placeholder="${esc(s.suggested_projections_root)}"></label>
      <label>RomM address (optional; ROMarr's RomM is used when empty)<input id="hh-romm" value="${esc(s.romm_url)}"></label>
      <label>RomM API token (optional, needs collections.write to create collections)<input id="hh-token" type="password" autocomplete="off" placeholder="${s.romm_token_set?'saved; type to replace':''}"></label></div>
      <div class="row"><button class="btn" id="hh-save-settings">Save</button>
      <button class="btn ghost" id="hh-health">Run health check</button><button class="btn ghost" id="hh-purge">Purge temp files and history</button>
      <button class="btn ghost" id="hh-off">Turn off Handheld Sync</button></div>
      <div id="hh-health-out"></div></div>`,
    project:()=>table('project-rom','ROM projections',['Folder','Mapping'])+table('project-bios','BIOS projections',['Folder','Mapping']),
    deploy:()=>(st.rclone?'':'<div class="panel-note">rclone is not installed, so pushing to a device is off.</div>')
      +table('deploy-rom','ROM deploys',['Pushes','Host'])+table('deploy-bios','BIOS deploys',['Pushes','Host']),
    mappings:()=>`<div class="card"><h3>OS folder mapping tables</h3>
      <p class="help">One line per platform: RomM slug, a tab, the device folder. BIOS tables use <code>.</code> for the BIOS root and <code>-</code> to skip.</p>
      <div class="row"><select id="hh-table">${opts(names)}</select><input id="hh-newtable" placeholder="roms-mydevice"></div>
      <textarea id="hh-table-text" rows="16" spellcheck="false"></textarea>
      <div class="row"><button class="btn" id="hh-table-save">Save table</button><button class="btn ghost" id="hh-table-restore">Restore default</button>
      <button class="btn ghost" id="hh-table-del">Delete table</button></div></div>
      <div class="card"><h3>Protected folders</h3><p class="help">Folders on the device that are never written to or deleted, grouped in <code>[packs]</code>.</p>
      <textarea id="hh-prot" rows="10" spellcheck="false"></textarea>
      <div class="row"><button class="btn" id="hh-prot-save">Save</button><button class="btn ghost" id="hh-prot-restore">Restore default</button></div></div>`,
    tools:()=>`<div class="card"><h3>Lists and set maths</h3>
      <p class="help">A selection is a JSON expression: <code>{"collection":"Favourites"}</code>, <code>{"platform":"gba"}</code>, or <code>{"op":"and|or|not","of":[...]}</code>. Empty means the whole catalogue.</p>
      <div class="grid2"><label>Selection A<input id="hh-a" placeholder='{"collection":"Favourites"}'></label>
      <label>Selection B<input id="hh-b" placeholder='{"platform":"gba"}'></label>
      <label>Operation<select id="hh-op"><option value="a-b">A minus B</option><option value="b-a">B minus A</option><option value="and">In both</option><option value="or">In either</option></select></label>
      <label>Match games<select id="hh-mode"><option value="strict">Strict (same RomM entry)</option><option value="editorial">Editorial (same game)</option></select></label>
      <label>Format<select id="hh-fmt"><option value="txt">Text list</option><option value="tsv">TSV</option></select></label></div>
      <div class="row"><button class="btn ghost" id="hh-export">Export selection A</button><button class="btn" id="hh-setops">Compare A and B</button></div></div>
      <div class="card"><h3>Build a collection from sets</h3>
      <div class="row">${Object.keys(st.templates_builder||{}).map(t=>`<span class="chip" data-hh-tplb="${esc(t)}">${esc(t)}</span>`).join('')}</div>
      <textarea id="hh-expr" rows="5" spellcheck="false"></textarea>
      <div class="grid2"><label>Only these platforms (optional)<input id="hh-bplat"></label><label>New collection name<input id="hh-bname"></label></div>
      <div class="row"><button class="btn ghost" id="hh-bprev">Preview</button><button class="btn" id="hh-bmake">Create in RomM</button></div></div>
      <div class="card"><h3>Import a list as a collection</h3>
      <p class="help">One game per line as <code>[platform] file name | title</code>, or a TSV with a platform column. Lines starting with # are skipped.</p>
      <textarea id="hh-list" rows="8" spellcheck="false"></textarea>
      <div class="grid2"><label class="inline"><input type="checkbox" id="hh-strict"> Exact file names only</label><label>New collection name<input id="hh-iname"></label></div>
      <div class="row"><button class="btn ghost" id="hh-iprev">Check the list</button><button class="btn" id="hh-imake">Create in RomM</button></div></div>`,
    audits:()=>`<div class="card"><h3>Audits</h3><p class="help">Read-only checks of the RomM catalogue and library. Results appear under Current job.</p>
      <div class="row"><button class="btn ghost" data-hh-audit="coverage">Coverage and orphans</button>
      <button class="btn ghost" data-hh-audit="duplicates">Duplicates</button><button class="btn ghost" data-hh-audit="hygiene">Catalogue hygiene</button>
      <button class="btn ghost" data-hh-audit="arcade-sources">Arcade sources and clashes</button></div>
      <div class="grid2"><label>Arcade source A<input id="hh-arc-a" placeholder="fbneo"></label><label>Arcade source B<input id="hh-arc-b" placeholder="mame"></label></div>
      <div class="row"><button class="btn" data-hh-audit="arcade">Compare arcade sources</button></div></div>`,
  };
  const paint=()=>{
    $('#page').innerHTML=`<div class="card"><div class="cat-bar" style="border-bottom:0;margin-bottom:0;padding-bottom:0">${tabs.map(([id,label])=>
      `<span class="chip${HH_TAB===id?' on':''}" data-hh-tab="${id}">${esc(label)}</span>`).join('')}</div></div>${views[HH_TAB]()}${jobBox}`;
    wire();
  };
  const showJob=d=>{
    const el=$('#hh-job'); if(!el) return;
    const job=d.job;
    if(!job){el.textContent='No job yet.';return;}
    const prog=Array.isArray(job.progress)?` ${job.progress[0]}/${job.progress[1]??'?'}`:(job.progress&&job.progress.bytes!=null?` ${Math.round(job.progress.bytes/1048576)} MB of ${Math.round((job.progress.totalBytes||0)/1048576)} MB`:'');
    let out=`<b>${esc(job.name)}</b>: ${esc(job.state)}${esc(prog)} ${esc(job.message||'')}`;
    const r=job.result;
    if(r&&typeof r==='object'){
      if(r.warning) out+=`<div class="panel-note">${esc(r.warning)}</div>`;
      if(r.text!=null){out+=`<p>${esc(r.count)} entries</p><textarea rows="10" readonly>${esc(r.text)}</textarea>`;}
      else out+=`<pre style="max-height:420px;overflow:auto;white-space:pre-wrap">${esc(JSON.stringify(r,null,1))}</pre>`;
    }
    el.innerHTML=out;
  };
  const poll=async()=>{
    if(!hhCur(version)){clearInterval(HH_TIMER);HH_TIMER=null;return;}
    const d=await j('/api/v1/handheld/job').catch(()=>null); if(!d||!hhCur(version)) return;
    showJob(d);
    if(!d.job||d.job.state!=='running'){clearInterval(HH_TIMER);HH_TIMER=null;}
  };
  const startPoll=()=>{if(HH_TIMER) clearInterval(HH_TIMER); HH_TIMER=setInterval(poll,2000); poll();};
  const go2=async(url,body,msg)=>{try{const d=await hhPost(url,body); if(msg) toast(msg); startPoll(); return d;}catch(e){toast(e.message);}};
  const reload=async()=>{presets=await j('/api/v1/handheld/presets'); tables=await j('/api/v1/handheld/mappings'); if(hhCur(version)) paint();};
  const fill=(kind,p)=>{
    const set=(id,v)=>{const el=$('#'+kind+'-'+id); if(el) el.value=v==null?'':v;};
    set('name',p.name);
    if(kind.startsWith('project')){
      set('target',p.target); set('mapping',p.mapping); set('pmode',(p.platforms||{}).mode||'all');
      set('pslugs',((p.platforms||{}).slugs||[]).join(', '));
      if(kind==='project-rom'){set('multi',p.multidisc||'folder'); set('packs',(p.disabled_packs||[]).join(', '));
        set('adv',JSON.stringify({collections:p.collections||{},arcade:p.arcade||{}},null,1));}
    }else{
      const e=p.endpoints||{}, lan=e.lan||{}, wan=e.wan||{};
      set('source',p.source); set('user',p.user); set('path',p.remote_path); set('use',p.use||'lan');
      set('lanhost',lan.host); set('lanport',[lan.port||22,lan.bwlimit||''].filter(Boolean).join(', '));
      set('wanhost',wan.host); set('wanport',[wan.port||22,wan.bwlimit||''].filter(Boolean).join(', '));
      set('maxdel',p.max_delete??200); set('excl',p.excludes?JSON.stringify(p.excludes):'');
      document.querySelectorAll(`[data-hh-tpl="${kind}"]`).forEach(c=>c.checked=(p.templates||[]).includes(c.value));
    }
    const det=$('#'+kind+'-name').closest('details'); if(det) det.open=true;
    $('#'+kind+'-name').dataset.previous=p.name;
  };
  const collect=kind=>{
    const v=id=>{const el=$('#'+kind+'-'+id); return el?el.value.trim():'';};
    const p={name:v('name')};
    if(kind.startsWith('project')){
      Object.assign(p,{target:v('target')||v('name'),mapping:v('mapping'),platforms:{mode:v('pmode'),slugs:hhList(v('pslugs'))}});
      if(kind==='project-rom'){Object.assign(p,{multidisc:v('multi'),disabled_packs:hhList(v('packs'))},hhJson(v('adv'),{}));}
      return p;
    }
    const ep=(host,portbw)=>{const [port,bw]=String(portbw||'').split(',').map(x=>x.trim()); return host?{host,port:Number(port||22),bwlimit:bw||''}:{};};
    Object.assign(p,{source:v('source'),user:v('user'),remote_path:v('path'),use:v('use'),
      endpoints:{lan:ep(v('lanhost'),v('lanport')),wan:ep(v('wanhost'),v('wanport'))},
      templates:[...document.querySelectorAll(`[data-hh-tpl="${kind}"]:checked`)].map(c=>c.value),
      excludes:hhJson(v('excl'),{})});
    if(kind==='deploy-rom') p.max_delete=Number(v('maxdel')||200);
    if(v('pass')) p.password=v('pass');
    return p;
  };
  const tool=body=>go2('/api/v1/handheld/tools',body,'Started');
  const wire=()=>{
    document.querySelectorAll('[data-hh-tab]').forEach(el=>el.onclick=()=>{HH_TAB=el.dataset.hhTab;paint();});
    $('#hh-cancel').onclick=()=>hhPost('/api/v1/handheld/job/cancel').then(()=>toast('Asked the job to stop')).catch(e=>toast(e.message));
    $('#hh-reset').onclick=()=>hhPost('/api/v1/handheld/job/reset').then(()=>{toast('Job reset');poll();}).catch(e=>toast(e.message));
    document.querySelectorAll('[data-hh-save]').forEach(el=>el.onclick=async()=>{
      const kind=el.dataset.hhSave; let preset;
      try{preset=collect(kind);}catch(e){toast('The JSON box is not valid JSON');return;}
      try{await hhPost('/api/v1/handheld/presets/save',{kind,preset,previous_name:$('#'+kind+'-name').dataset.previous||''});toast('Saved');reload();}catch(e){toast(e.message);}
    });
    document.querySelectorAll('[data-hh-edit]').forEach(el=>el.onclick=()=>{
      const kind=el.dataset.hhEdit; const p=(presets[kind]||[]).find(x=>x.name===el.dataset.name); if(p) fill(kind,p);});
    document.querySelectorAll('[data-hh-del]').forEach(el=>el.onclick=async()=>{
      if(!confirm(`Delete preset ${el.dataset.name}? Files already on disk or on the device stay.`)) return;
      try{await hhPost('/api/v1/handheld/presets/delete',{kind:el.dataset.hhDel,name:el.dataset.name});reload();}catch(e){toast(e.message);}});
    document.querySelectorAll('[data-hh-copy]').forEach(el=>el.onclick=async()=>{
      const kind=el.dataset.hhCopy, to=kind.endsWith('rom')?kind.replace('rom','bios'):kind.replace('bios','rom');
      const nn=prompt('Name for the copy',el.dataset.name+(to.endsWith('bios')?' BIOS':' ROMs')); if(!nn) return;
      try{await hhPost('/api/v1/handheld/presets/copy',{kind,name:el.dataset.name,to_kind:to,new_name:nn});toast('Copied; check its folders before using it');reload();}catch(e){toast(e.message);}});
    const projKind=k=>k==='project-bios'?'bios':'rom';
    document.querySelectorAll('[data-hh-plan]').forEach(el=>el.onclick=()=>go2('/api/v1/handheld/project',{kind:projKind(el.dataset.hhPlan),name:el.dataset.name,apply:false},'Dry run started'));
    document.querySelectorAll('[data-hh-apply]').forEach(el=>el.onclick=()=>{
      if(!confirm(`Apply ${el.dataset.name}? Files this preset made before and no longer selects are removed from the projection folder.`)) return;
      go2('/api/v1/handheld/project',{kind:projKind(el.dataset.hhApply),name:el.dataset.name,apply:true},'Apply started');});
    document.querySelectorAll('[data-hh-test]').forEach(el=>el.onclick=()=>go2('/api/v1/handheld/deploy/test',{kind:el.dataset.hhTest,name:el.dataset.name},'Testing'));
    document.querySelectorAll('[data-hh-dry]').forEach(el=>el.onclick=()=>go2('/api/v1/handheld/deploy',{kind:el.dataset.hhDry,name:el.dataset.name,dry_run:true},'Dry run started'));
    document.querySelectorAll('[data-hh-push]').forEach(el=>el.onclick=()=>{
      const rom=el.dataset.hhPush==='deploy-rom';
      if(!confirm(rom?`Push ${el.dataset.name}? Files on the device that are not in the projection are deleted (protected folders and excludes are left alone). Run a dry run first if unsure.`:`Copy the BIOS files of ${el.dataset.name} to the device?`)) return;
      go2('/api/v1/handheld/deploy',{kind:el.dataset.hhPush,name:el.dataset.name,dry_run:false},'Push started');});
    document.querySelectorAll('[data-hh-audit]').forEach(el=>el.onclick=()=>go2('/api/v1/handheld/audit',{audit:el.dataset.hhAudit,a:($('#hh-arc-a')||{}).value,b:($('#hh-arc-b')||{}).value},'Audit started'));
    if(HH_TAB==='overview'){
      $('#hh-save-settings').onclick=async()=>{const body={projections_root:$('#hh-root').value.trim(),romm_url:$('#hh-romm').value.trim()};
        if($('#hh-token').value) body.romm_api_token=$('#hh-token').value;
        try{await hhPost('/api/v1/handheld/settings',body);toast('Saved');}catch(e){toast(e.message);}};
      $('#hh-health').onclick=async()=>{const d=await j('/api/v1/handheld/health').catch(e=>({checks:[],error:e.message}));
        if(!hhCur(version)) return;
        $('#hh-health-out').innerHTML=`<table class="tbl"><tbody>${(d.checks||[]).map(c=>`<tr><td>${esc(c.check)}</td><td>${esc(c.state)}</td><td>${esc(c.detail)}</td></tr>`).join('')}</tbody></table>`;};
      $('#hh-purge').onclick=()=>hhPost('/api/v1/handheld/purge').then(d=>toast(`Removed ${d.temp_files_removed} temporary files`)).catch(e=>toast(e.message));
      $('#hh-off').onclick=async()=>{try{await hhPost('/api/v1/plugins/builtin/toggle',{slug:'handheld-sync',enabled:false});RENDER.handheld();}catch(e){toast(e.message);}};
    }
    if(HH_TAB==='mappings'){
      const load=async()=>{const n=$('#hh-table').value; if(!n) return; const d=await j('/api/v1/handheld/mapping?name='+encodeURIComponent(n)).catch(()=>({text:''})); if(hhCur(version)) $('#hh-table-text').value=d.text||'';};
      $('#hh-table').onchange=load; load();
      j('/api/v1/handheld/protected').then(d=>{if(hhCur(version)) $('#hh-prot').value=d.text||'';});
      const tname=()=>$('#hh-newtable').value.trim()||$('#hh-table').value;
      $('#hh-table-save').onclick=async()=>{try{const d=await hhPost('/api/v1/handheld/mappings/save',{name:tname(),text:$('#hh-table-text').value});
        if(d.ok===false){toast((d.errors||[]).slice(0,3).join('; '));return;} toast('Saved');reload();}catch(e){toast(e.message);}};
      $('#hh-table-restore').onclick=async()=>{try{const d=await hhPost('/api/v1/handheld/mappings/restore',{name:$('#hh-table').value});if(d.ok===false) toast(d.error); else load();}catch(e){toast(e.message);}};
      $('#hh-table-del').onclick=async()=>{if(!confirm('Delete this table?')) return; try{await hhPost('/api/v1/handheld/mappings/delete',{name:$('#hh-table').value});reload();}catch(e){toast(e.message);}};
      $('#hh-prot-save').onclick=()=>hhPost('/api/v1/handheld/protected/save',{text:$('#hh-prot').value}).then(()=>toast('Saved')).catch(e=>toast(e.message));
      $('#hh-prot-restore').onclick=()=>hhPost('/api/v1/handheld/protected/restore').then(()=>{toast('Restored');paint();}).catch(e=>toast(e.message));
    }
    if(HH_TAB==='tools'){
      const sel=id=>{try{return hhJson($('#'+id).value,null);}catch(e){toast('Selection '+id.slice(-1).toUpperCase()+' is not valid JSON');throw e;}};
      $('#hh-export').onclick=()=>{try{tool({tool:'export',selection:sel('hh-a'),format:$('#hh-fmt').value});}catch(e){}};
      $('#hh-setops').onclick=()=>{try{tool({tool:'setops',a:sel('hh-a'),b:sel('hh-b'),op:$('#hh-op').value,mode:$('#hh-mode').value,format:$('#hh-fmt').value});}catch(e){}};
      document.querySelectorAll('[data-hh-tplb]').forEach(el=>el.onclick=()=>{$('#hh-expr').value=JSON.stringify((st.templates_builder||{})[el.dataset.hhTplb],null,1);});
      const build=create=>{let expr; try{expr=JSON.parse($('#hh-expr').value);}catch(e){toast('The expression is not valid JSON');return;}
        tool({tool:create?'build-create':'build-preview',expression:expr,platforms:hhList($('#hh-bplat').value),mode:$('#hh-mode').value,name:$('#hh-bname').value.trim()});};
      $('#hh-bprev').onclick=()=>build(false); $('#hh-bmake').onclick=()=>build(true);
      const imp=create=>tool({tool:create?'import-create':'import-preview',text:$('#hh-list').value,strict:$('#hh-strict').checked,name:$('#hh-iname').value.trim()});
      $('#hh-iprev').onclick=()=>imp(false); $('#hh-imake').onclick=()=>imp(true);
    }
  };
  paint(); startPoll();
};
RENDER.ecosystem=async()=>{
  const d=await j('/api/v1/ecosystem').catch(()=>({categories:{}}));
  const igir=await j('/api/v1/hub/igir').catch(()=>({}));
  const cats=d.categories||{};
  let activeTab='all';
  const tabs=[
    ['all','All Ecosystem'],
    ['igir','Igir 1G1R (v5.8.1)'],
    ['first-party','First-Party Apps'],
    ['feeds','Console Feeds (CFW)'],
    ['retroarch','RetroArch WebDAV'],
    ['community','Community Apps'],
    ['build-your-own','Build Your Own'],
    ['servers','Library Servers'],
    ['players','Players & Frontends'],
    ['acquisition','Acquisition & DATs']
  ];
  const card=p=>`<div class="pcard"${p.is_self?' style="border-color:var(--accent)"':''}>
    <h4>${esc(p.name)}${p.is_self?' <span class="pill">you are here</span>':''}</h4>
    <div class="desc">${esc(p.blurb)}</div>
    <div class="rowact" style="margin-top:8px;flex-wrap:wrap;gap:6px">
      ${p.repo?`<a class="btn ghost" href="${esc(p.repo)}" target="_blank"
        rel="noopener noreferrer" style="text-decoration:none">GitHub</a>`:''}
      ${p.site?`<a class="btn ghost" href="${esc(p.site)}" target="_blank"
        rel="noopener noreferrer" style="text-decoration:none">Docs / Site</a>`:''}
      ${p.install?`<button class="btn ghost" data-copy="${esc(p.install)}"
        title="${esc(p.install)}">Copy install</button>`:''}
    </div></div>`;
  const paint=()=>{
    const tabChips=tabs.map(([id,label])=>
      `<span class="chip${activeTab===id?' on':''}" data-ecotab="${esc(id)}">${esc(label)}</span>`
    ).join('');
    const filtered=Object.entries(cats).map(([name,projects])=>{
      const kept=activeTab==='all'?projects:projects.filter(p=>
        activeTab==='acquisition'?(p.tab==='acquisition'||p.tab==='dats'):p.tab===activeTab);
      return [name,kept];
    }).filter(([,kept])=>kept.length>0);
    const igirCard=(activeTab==='all'||activeTab==='igir')?`
      <div class="card"><h3>Igir v5.8.1 — 1G1R Front-End & RomM Collection Manager</h3>
        <p class="help">ROMarr already follows a 1G1R (One Game, One ROM) verification basis; pairing it with
          <b>Igir v5.8.1</b> gives you a full visual front end for DAT-verified sorting, archive extraction,
          and native <code>{romm}</code> platform folder routing.</p>
        <div class="panel-note" style="margin-bottom:12px">
          <b>Status:</b> ${igir.available?`Installed (${esc(igir.version||'v5.8.1')})`:`Binary not detected on PATH — install via <code>${esc(igir.install_cmd||'npm install -g igir@5.8.1')}</code>`}
          <br><b>Default 1G1R Command:</b> <code>${esc(igir.command_preview||'igir test report --dat /config/dats --input /downloads/rom-hub --output /library/roms/{romm} --single --prefer-verified --prefer-good --prefer-region USA,WORLD,EUR,JPN')}</code>
        </div>
        <div class="row">
          <button class="btn" id="eco-open-hub">Open Igir 1G1R Runner in Hub</button>
          <button class="btn ghost" id="eco-open-portal">Library & Devices</button>
          <button class="btn ghost" data-copy="${esc(igir.install_cmd||'npm install -g igir@5.8.1')}">Copy Igir v5.8.1 Install</button>
          <a class="btn ghost" href="https://github.com/emmercm/igir/releases/tag/v5.8.1" target="_blank" rel="noopener">Igir v5.8.1 Release</a>
          <a class="btn ghost" href="https://docs.romm.app/latest/ecosystem/" target="_blank" rel="noopener">RomM Ecosystem Docs</a>
        </div>
      </div>`:'';
    $('#page').innerHTML=`<div class="card"><h3>The ecosystem ROMarr stands on</h3>
      <p class="help">ROMarr acquires ROMs, verifies 1G1R dumps, and files them into your library.
        Use the tabs below to explore First-Party RomM companions (Argosy, Grout, Playnite),
        Console Homebrew Feeds (Tinfoil, pkgj, pkgi, fpkgi, Kekatsu), RetroArch WebDAV Cloud Sync,
        Community Apps, Developer Sync Protocols, and the Igir v5.8.1 1G1R Engine.</p>
      <div class="cat-bar" style="border-bottom:0;margin-bottom:0;padding-bottom:0">${tabChips}</div></div>`
      +igirCard
      +filtered.map(([name,projects])=>
        `<div class="card"><h3>${esc(name)}</h3>
          <div class="pgrid">${projects.map(card).join('')}</div></div>`).join('');
    document.querySelectorAll('[data-ecotab]').forEach(el=>el.onclick=()=>{
      activeTab=el.dataset.ecotab; paint();
    });
    const openHub=$('#eco-open-hub');
    if(openHub) openHub.onclick=()=>go('hub');
    const openPortal=$('#eco-open-portal');
    if(openPortal) openPortal.onclick=()=>go('portal');
    document.querySelectorAll('[data-copy]').forEach(b=>b.onclick=async()=>{
      try{ await navigator.clipboard.writeText(b.dataset.copy);
        toast('Copied: '+b.dataset.copy); }
      catch{ toast(b.dataset.copy); }
    });
  };
  paint();
};


/* Present only verified backend identity and check state, never infer a release. */
const updateChannelName=channel=>({stable:'Stable',rc:'Release candidate',beta:'Beta',
  alpha:'Alpha',nightly:'Nightly'})[channel]||channel;
const updateVerdict=check=>{
  const state=check&&typeof check.state==='string'?check.state:'unknown';
  const nightly=check&&check.channel==='nightly';
  if(state==='available')return {state,label:'yes',note:''};
  if(state==='current')return {state,label:'no',note:nightly
    ?'The running Nightly revision matches the last verified official main revision.'
    :'The last successful comparison found this running release current.'};
  if(state==='error')return {state,label:'error',note:nightly
    ?'The Nightly revision check failed. No newer revision was verified.'
    :'The latest update check failed. Retained release information may be stale.'};
  if(state==='never_checked')return {state,label:'not checked',note:'No completed release comparison has been recorded.'};
  if(state==='unknown'){
    const note=nightly
      ?'Could not verify Nightly availability from the running build and official main history.'
      :'The running build or channel could not be compared reliably.';
    return {state,label:'unknown',note};
  }
  return {state:'unknown',label:'unknown',note:'Update status could not be verified.'};
};
const hasUpdateBuildIdentity=build=>!!build&&['release','development'].includes(build.type)
  &&typeof build.source_ref==='string'&&build.source_ref.startsWith('refs/')
  &&typeof build.source_revision==='string'&&/^[0-9a-f]{40}$/i.test(build.source_revision)
  &&typeof build.source_repository==='string'&&/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(build.source_repository);
const installedBuildIdentity=(build,runningVersion='',nightlyRevision='')=>{
  const known=hasUpdateBuildIdentity(build);
  if(known){
    const type=build.type==='release'?'Release'
      :build.source_repository==='BlizzHacker/romarr'&&build.source_ref==='refs/heads/main'?'Nightly':'Development';
    const revision=type==='Release'?build.source_ref.replace(/^refs\/tags\//,''):build.source_revision.slice(0,8);
    return {known,type,revision,label:type+' · '+(type==='Release'?displayStableVersion(revision):revision)};
  }
  const revision=nightlyRevision?nightlyRevision.slice(0,8)
    :build?.version_known!==false&&runningVersion&&runningVersion!=='0.0.0+unknown'?runningVersion:'';
  const label=nightlyRevision?'Nightly · '+revision:revision?displayStableVersion(revision)+' · channel unverified':'Unverified';
  return {known,type:'Unknown',revision,label};
};
const updateChannels=[['stable','Stable'],['rc','Release candidate'],['beta','Beta'],['alpha','Alpha'],['nightly','Nightly']];
const numericDate={year:'numeric',month:'numeric',day:'numeric'};
const localDay=new Intl.DateTimeFormat(undefined,numericDate);
const calendarDay=new Intl.DateTimeFormat(undefined,{...numericDate,timeZone:'UTC'});
const useUsDateSeparators=localDay.resolvedOptions().locale==='en-US';
const formatDay=(date,formatter=localDay)=>{
  const formatted=formatter.format(date);
  return useUsDateSeparators?formatted.replaceAll('/','-'):formatted;
};
const buildDate=(value,stamp)=>{
  if(typeof value!=='string'||!/^\d{4}-\d{2}-\d{2}$/.test(value))return {label:'—',instant:null};
  const date=_parseUtc(value+'T00:00:00Z');
  if(!date||date.toISOString().slice(0,10)!==value)return {label:'—',instant:null};
  const instant=typeof stamp==='string'&&stamp.startsWith(value+'T')?_parseUtc(stamp):null;
  return {label:instant?formatDay(instant):formatDay(date,calendarDay),instant};
};
const publicationBuildDate=value=>buildDate(typeof value==='string'?value.slice(0,10):'',value);
const installedBuildDate=(build,check)=>{
  const checked=buildDate(check.installed_build_date,check.installed_build_at);
  return checked.label==='—'
    ?publicationBuildDate(hasUpdateBuildIdentity(build)?build.source_committed_at:''):checked;
};
const buildIdentityLine=(build,runningVersion)=>{
  const {known,type,label}=installedBuildIdentity(build,runningVersion);
  return '<p class="help">Build: <b>'+esc(label)+'</b>'
    +(known?' &middot; <code>'+esc(build.source_ref)+'</code>':'')
    +(type==='Release'?' &middot; <code>'+esc(build.source_revision.slice(0,8))+'</code>':'')+'</p>';
};
const statusVersionLabel=(build,runningVersion,installedChannel,check)=>{
  const channel=updateChannels.find(([id])=>id===installedChannel)?.[1];
  const {known,type,revision}=installedBuildIdentity(build,runningVersion);
  const version=type==='Release'?displayStableVersion(revision)
    :runningVersion&&runningVersion!=='0.0.0+unknown'&&build?.version_known!==false
      ?displayStableVersion(runningVersion):'';
  if(!channel)return version||'—';
  const date=installedBuildDate(build,check).label;
  const detail=installedChannel==='stable'?version
    :date!=='—'?date:type==='Release'?version:known?build.source_revision.slice(0,8):'';
  return channel+(detail?' · '+detail:'');
};
const autoApplyDetail=(settings,install)=>{
  const st=settings||{},kind=(install||{}).kind;
  if(!st.auto_update)return 'not configured';
  if(st.auto_update_effective===true)return 'effective for this installation';
  if(kind==='docker')return 'configured only; this Docker image must be updated by its host';
  if(st.auto_update_effective===undefined)return 'effective capability not reported';
  const reasons={
    update_check_disabled:'scheduled checks are disabled',
    install_cannot_self_update:'this installation cannot self-update',
    nightly_revision_check_not_supported:'nightly auto-apply is not enabled',
    preview_channel_manual_apply:'preview channels require manual application',
    nightly_auto_apply_disabled:'Nightly auto-apply is not enabled',
    running_version_unknown:'running version is unknown',
    development_build:'development builds cannot auto-apply stable releases'
  };
  return 'configured but inactive: '+(reasons[st.auto_update_reason]||'not eligible');
};
const statsUpdateMessage=(stats,update)=>{
  if(!update||update.running_version!==stats.version)
    return '<div class="card"><h3>Update status unavailable</h3><p class="help">'
      +'Could not verify update state for this running version. Open System → Update to retry.'
      +'</p></div>';
  const verdict=updateVerdict(update.check_status);
  if(verdict.state==='current')return '';
  if(verdict.state!=='available')
    return '<div class="card"><h3>Update status: '+esc(verdict.label)
      +'</h3><p class="help">'+esc(verdict.note)+'</p></div>';
  const settings=update.settings||{},kind=(update.install||{}).kind;
  let action='Use the supported update method for this installation.';
  if(settings.auto_update_effective===true)
    action='Automatic application is enabled for a future eligible scheduled check.';
  else if(kind==='docker')
    action='Docker cannot apply its own image updates. Update through the Docker host.';
  else if(settings.update_check===false)
    action='Scheduled update checks are disabled. Use Check now for a manual check.';
  else if(settings.auto_update&&settings.auto_update_effective===false)
    action='Auto-update is configured but currently unavailable for this installation.';
  const check=update.check_status||{},nightly=check.channel==='nightly';
  const latest=nightly?((check.latest_revision||'').slice(0,8)||'unknown')
    :(update.latest_version||'unknown');
  const running=nightly?((check.running_revision||'').slice(0,8)||'unknown')
    :(stats.version||'unknown');
  return '<div class="card" style="border-color:var(--warn)">'
    +'<h3>Update available</h3><p class="help">ROMarr '
    +esc(latest)+(nightly?' (Nightly revision)':'')+' is available; this install is running '
    +esc(running)+'. '+esc(action)+'</p></div>';
};

const advancedToggleMarkup=prefix=>'<button class="btn ghost" type="button" id="'+prefix
  +'-advanced-toggle" aria-expanded="false" aria-controls="'+prefix+'-advanced-card">Show Advanced</button>';
const bindAdvancedToggle=(prefix,isCurrent)=>{
  $('#'+prefix+'-advanced-toggle').onclick=()=>{
    if(!isCurrent()||typeof ROMTHEME==='undefined')return;
    ROMTHEME.setUiMode(ROMTHEME.uiMode()==='advanced'?'simple':'advanced');
  };
};

const displayStableVersion=version=>version.replace(/^v(?=\d)/i,'').replace(/^(\d+\.\d+)\.0$/,'$1');

RENDER.stats=async()=>{
  const viewVersion=typeof pageVersion==='number'?pageVersion:null;
  const [s,up]=await Promise.all([j('/api/v1/stats'),
    j('/api/v1/update').catch(()=>null)]);
  if((typeof activePage==='string'&&activePage!=='stats')
      ||(viewVersion!==null&&pageVersion!==viewVersion))return;
  const hours=Math.floor((s.uptime_seconds||0)/3600);
  const bar=(entries)=>{
    const rows=Object.entries(entries||{});
    if(!rows.length) return '<div class="empty">Nothing yet.</div>';
    const max=Math.max(...rows.map(([,v])=>v));
    return rows.map(([k,v])=>`<div style="display:flex;align-items:center;gap:8px;margin:4px 0">
      <span style="width:180px;color:var(--dim);font-size:12.5px;text-align:right">${esc(k)}</span>
      <div style="flex:1;background:var(--line);border-radius:3px;height:14px">
        <div style="width:${Math.max(4,Math.round(v/max*100))}%;height:14px;
          background:var(--accent);border-radius:3px"></div></div>
      <b style="width:48px">${v}</b></div>`).join('');
  };
  $('#page').innerHTML=`
    ${statsUpdateMessage(s,up)}
    <div class="card"><h3>This install</h3><div class="st">
      <div><b>${esc(s.version||"unknown")}</b><span>Version</span></div>
      <div><b>${num(s.library_on_disk)}</b><span>On disk here</span></div>
      <div><b>${num(s.library_catalogued)}</b><span>Catalogued, streams</span></div>
      <div><b>${num(s.library_games)}</b><span>Total known</span></div>
      <div><b>${s.wanted}</b><span>Wanted</span></div>
      <div><b>${hours}h</b><span>Uptime</span></div>
      <div><b>${(s.events||{}).grabbed||0}</b><span>Grabbed, ever</span></div>
      <div><b>${(s.events||{}).imported||0}</b><span>Imported, ever</span></div>
      <div><b>${(s.events||{}).failed||0}</b><span>Failures</span></div>
      <div><b>${s.average_rating??'—'}</b><span>Avg rating (${s.rated||0} rated)</span></div>
    </div>
    ${buildIdentityLine(up&&up.running_version===s.version?up.build:null,s.version)}
    <p class="help" style="margin:10px 0 0">“Total known” is the other two
      added together — every row your library server holds. Only the first
      number is bytes you have; the second is a catalogue of things that
      would have to stream or be fetched first.</p></div>
    ${Object.keys(s.library_sources||{}).length>1?`<div class="card">
      <h3>Where the library comes from</h3>
      ${bar(Object.fromEntries(Object.entries(s.library_sources)
        .sort((a,b)=>b[1]-a[1])
        .map(([k,v])=>[SOURCE_LABEL[k]||k,v])))}
      <p class="help">Counted from the rows ROMarr has read. Each catalogue is
        identified by the filename its indexer writes; anything that matches
        neither is left as “source unknown” rather than assigned to whichever
        catalogue is larger.</p></div>`:''}
    <div class="card"><h3>Imports by platform</h3>${bar(s.imported_by_platform)}</div>
    <div class="card"><h3>Grabs by indexer</h3>${bar(s.grabbed_by_indexer)}</div>
    <div class="card"><h3>Shelf</h3><div class="st">
      <div><b>${(s.statuses||{}).playing||0}</b><span>Playing</span></div>
      <div><b>${(s.statuses||{}).completed||0}</b><span>Completed</span></div>
      <div><b>${(s.statuses||{}).shelved||0}</b><span>Shelved</span></div>
    </div><p class="help">Set from any game tile in the Library.</p>
      <div class="row"><select id="rl-st"><option value="shelved">From Shelved</option>
        <option value="playing">From Playing</option>
        <option value="shelved,playing">From both</option></select>
        <button class="btn" id="rl-go">Pick my next game</button></div>
      <div id="rl-out" style="margin-top:8px"></div></div>
    <details class="adv"><summary>Advanced maintenance: Library audit &amp; Fix existing filenames</summary>
    <div class="card"><h3>Library audit</h3>
      <p class="help">Verify what is already on the shelf: every file hashed
        against your DATs — <b>bad dump</b> means the checksums conflict
        (bit rot or tampering) — and byte-identical duplicates found by
        hash. ZIP, ZIPX, 7z and RAR are read in place, including disc tracks
        and multi-file sets. 7z and RAR require libarchive bsdtar. One platform per run.</p>
      <div class="row">
        <select id="au-plat"><option value="" disabled selected hidden>Select a platform</option>${PLATFORMS.map(p=>
          `<option value="${esc(p.slug)}">${esc(p.name)}</option>`).join('')}</select>
        <button class="btn" id="au-go">Audit</button></div>
      <div id="au-out" style="margin-top:10px"></div>
      <div id="au-quarantine" style="margin-top:10px"></div></div>
    <div class="card"><h3>Fix existing filenames</h3>
      <p class="help">ROMarr suggests canonical names only for files it verifies
        against an exact, single-file DAT entry. ZIP, ZIPX and 7z archives keep their format.
        Review the old and new path,
        select what you want, then confirm. Disc sets and ambiguous matches stay put.
        In flat layouts, files in a subfolder move to the platform folder; empty folders are left alone. Nested layouts are left untouched with an explanation.</p>
      <div class="row"><select id="rn-plat"><option value="" disabled selected hidden>Select a platform</option>${PLATFORMS.map(p=>
        '<option value="'+esc(p.slug)+'">'+esc(p.name)+'</option>').join('')}</select>
        <input id="rn-scope" placeholder="Optional subfolder (leave blank for all)" aria-label="Optional folder inside the platform">
        <button class="btn" id="rn-preview">Preview safe renames</button></div>
      <div id="rn-out" style="margin-top:10px"></div>
      <div id="rn-journals" style="margin-top:10px"></div></div></details>`;
  enhancePlatformSelect($('#au-plat'), 'Select a platform');
  enhancePlatformSelect($('#rn-plat'), 'Select a platform');
  const rl=document.getElementById('rl-go');
  if(rl)rl.onclick=async()=>{
    const out=document.getElementById('rl-out');
    const st=document.getElementById('rl-st').value;
    const r=await fetch('/api/v1/game/roulette?status='+encodeURIComponent(st),
      {headers:typeof authHeaders==='function'?authHeaders():{}});
    const b=await r.json().catch(()=>({}));
    if(out)out.innerHTML=r.ok
      ?`<b>${esc(b.game)}</b> <span class="help">(${esc(b.platform)})</span>`
      :`<span class="help">${esc(b.error||'Nothing to pick from yet.')}</span>`;};

  const refreshQuarantine=async()=>{
    const node=$('#au-quarantine'); if(!node) return;
    const q=await j('/api/v1/audit/quarantine').catch(()=>({manifests:[]}));
    const pending=(q.manifests||[]).flatMap(m=>
      (m.entries||[]).filter(e=>e.status!=='restored').map(e=>({manifest:m,entry:e})));
    node.innerHTML=pending.length?'<h4>Quarantined files</h4>'+pending.map(x=>
      '<div class="row" style="justify-content:space-between"><span class="help">'
      +esc(x.entry.original)+' · '+esc(x.entry.sha1||'')+'</span><button class="btn ghost au-restore" '
      +'data-manifest="'+esc(x.manifest.manifest_id)+'" data-entry="'+esc(x.entry.id)+'">Restore</button></div>'
    ).join(''):'';
    node.querySelectorAll('.au-restore').forEach(btn=>btn.onclick=async()=>{
      btn.disabled=true;
      const result=await j('/api/v1/audit/restore',{method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({manifest_id:btn.dataset.manifest,entry_id:btn.dataset.entry})});
      if(result.error){toast(result.error);btn.disabled=false;return;}
      toast('Restored '+result.file); refreshQuarantine();
    });
  };
  let auditDuplicateOffset=0;
  const selectedDuplicateFiles=new Set();
  const paintAudit=a=>{
    const out=$('#au-out'); if(!out) return;
    if(!a||!a.status||a.status==='never run'){out.innerHTML='';refreshQuarantine();return;}
    const allDupes=a.duplicates||[];
    const pageSize=200;
    if(auditDuplicateOffset>=allDupes.length)auditDuplicateOffset=Math.max(0,allDupes.length-pageSize);
    const dupes=allDupes.slice(auditDuplicateOffset,auditDuplicateOffset+pageSize);
    out.innerHTML=`<p class="help">
      <b>${esc(a.platform||'')}</b> — ${esc(a.status)} ·
      ${a.scanned||0} scanned · ${a.verified||0} verified ·
      <b style="color:${a.bad?'var(--bad)':'inherit'}">${a.bad||0} bad</b> ·
      ${a.unknown||0} unknown · ${allDupes.length} duplicate(s)</p>
      ${a.archive_skipped?'<p class="help">'+esc(a.archive_skipped)+' archive(s) could not be verified. Check for missing tracks, split volumes, unreadable files, or an unavailable decoder.</p>':''}
      ${(a.bad_files||[]).length?`<details><summary class="help"
        style="cursor:pointer;margin:0">Bad dumps</summary>
        <div style="color:var(--dim);font-size:12px">${a.bad_files.map(f=>
          esc(f.file)+' — '+esc(f.detail)).join('<br>')}</div></details>`:''}
      ${dupes.length?`<details open><summary class="help"
        style="cursor:pointer;margin:0">Exact duplicate preview — ${fmtBytes(allDupes.reduce((n,d)=>n+(d.size||0),0))} recoverable · showing ${auditDuplicateOffset+1}–${Math.min(auditDuplicateOffset+dupes.length,allDupes.length)} of ${allDupes.length}</summary>
        <div style="color:var(--dim);font-size:12px">${dupes.map(d=>
          '<label style="display:block"><input type="checkbox" class="au-dup" data-file="'+esc(d.file)+'" '
          +(selectedDuplicateFiles.has(d.file)?'checked':'')+'> '
          +esc(d.file)+' = '+esc(d.same_as)+' · '+fmtBytes(d.size||0)+'</label>').join('')}</div>
        <div class="row"><button class="btn ghost" id="au-prev" ${auditDuplicateOffset===0?'disabled':''}>Previous</button>
        <button class="btn ghost" id="au-next" ${auditDuplicateOffset+pageSize>=allDupes.length?'disabled':''}>Next</button>
        <button class="btn ghost" id="au-quarantine-go" disabled>Select duplicates below to quarantine</button></div></details>`:''}`;
    if(dupes.length){
      const checks=[...out.querySelectorAll('.au-dup')], go=$('#au-quarantine-go');
      const update=()=>{const selected=selectedDuplicateFiles.size;
        if(go){go.disabled=a.status!=='done'||!selected;
          go.textContent=selected?'Quarantine '+selected+' selected':'Select duplicates below to quarantine';}};
      checks.forEach(c=>c.onchange=()=>{if(c.checked)selectedDuplicateFiles.add(c.dataset.file);
        else selectedDuplicateFiles.delete(c.dataset.file);update();});
      update();
      const prev=$('#au-prev'), next=$('#au-next');
      if(prev)prev.onclick=()=>{auditDuplicateOffset=Math.max(0,auditDuplicateOffset-pageSize);paintAudit(a);};
      if(next)next.onclick=()=>{auditDuplicateOffset=Math.min(allDupes.length-1,auditDuplicateOffset+pageSize);paintAudit(a);};
      if(go)go.onclick=async()=>{
        const chosen=[...selectedDuplicateFiles].map(file=>({file}));
        if(!confirm('Move '+chosen.length+' exact duplicate file(s) into quarantine? They can be restored later.'))return;
        go.disabled=true;
        const result=await j('/api/v1/audit/quarantine/move',{method:'POST',
          headers:{'Content-Type':'application/json'},
          body:JSON.stringify({platform:a.platform,files:chosen})});
        if(result.error){toast(result.error);update();return;}
        toast('Quarantined '+result.entries.length+' duplicate file(s)');
        selectedDuplicateFiles.clear();
        await refreshQuarantine();
        out.innerHTML='<p class="help">Quarantine complete. Run Audit again to refresh the duplicate preview.</p>';
      };
    }
    refreshQuarantine();
  };
  j('/api/v1/audit').then(paintAudit).catch(()=>{});
  let auditTimer=null;
  $('#au-go').onclick=async()=>{
    const platform=$('#au-plat').value;
    if(!platform){toast('Select a platform');return;}
    selectedDuplicateFiles.clear(); auditDuplicateOffset=0;
    const a=await j('/api/v1/audit',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({platform})});
    if(a.error){toast(a.error);return;}
    paintAudit(a);
    clearInterval(auditTimer);
    auditTimer=setInterval(async()=>{
      if(!$('#au-out')){clearInterval(auditTimer);return;}
      const s=await j('/api/v1/audit').catch(()=>null);
      if(s) paintAudit(s);
      if(s&&s.status!=='running') clearInterval(auditTimer);
    },2000);
  };

  const rnOut=$('#rn-out'), rnJournals=$('#rn-journals');
  let rnTimer=null;
  // Checkbox lists: Select all / Select none, and shift-click to tick a range (#314).
  function wireCheckList(box, selector, onChange){
    const boxes=()=>[...box.querySelectorAll(selector)];
    let last=null;
    box.addEventListener('click',e=>{
      const t=e.target;
      if(!t||!t.matches||!t.matches(selector))return;
      const all=boxes(), i=all.indexOf(t);
      if(e.shiftKey&&last!==null&&last!==i&&all[last]){
        const lo=Math.min(last,i), hi=Math.max(last,i);
        for(let k=lo;k<=hi;k++)all[k].checked=t.checked;
      }
      last=i;
      if(onChange)onChange();
    });
    return {
      set(value){boxes().forEach(x=>{x.checked=value;});last=null;if(onChange)onChange();},
      count(){return boxes().filter(x=>x.checked).length;},
    };
  }
  // end wireCheckList
  const paintRenameState=data=>{
    if(!rnOut||!rnJournals)return;
    const a=data.preview||{status:'never run'};
    if(a.status==='running'){
      rnOut.innerHTML='<p class="help">Checking files against the loaded DATs. This can take a while on a large platform.</p>';
    }else if(a.status==='failed'||a.error){
      rnOut.innerHTML='<p class="help">'+esc(a.error||'Preview failed')+'</p>';
    }else if(a.status==='applied'){
      rnOut.innerHTML='<p class="help">Selected names updated. Check the rename history below to restore the originals if needed. Run another preview to continue.</p>';
    }else if(a.status==='rolled_back'){
      rnOut.innerHTML='<p class="help">Original names restored. Run a new preview to check the library again.</p>';
    }else if(a.status==='done'){
      const rows=a.entries||[], eligible=rows.filter(x=>x.eligible);
      const blocked=rows.filter(x=>!x.eligible);
      rnOut.innerHTML='<p class="help">'+(a.candidate_count||a.scanned||0)+' candidate file(s) in this scope; '+
        'showing '+(a.scanned?(a.offset+1):0)+'-'+(a.offset+a.scanned)+'; '+
        (a.eligible||0)+' safe suggestion(s), '+(a.blocked||0)+' left untouched.</p>'+
        (a.offset>0||a.has_more?'<div class="row">'+
          '<button class="btn ghost" id="rn-prev-page" '+(a.offset===0?'disabled':'')+'>Previous batch</button>'+
          '<button class="btn ghost" id="rn-next-page" '+(!a.has_more||(a.truncated&&a.next_offset>=a.candidate_count)?'disabled':'')+'>Next batch</button></div>':'')+
        (a.message?'<p class="help">'+esc(a.message)+'</p>':'')+
        (eligible.length?'<h4>Suggested changes</h4><div class="row" style="align-items:center">'+
          '<button class="btn ghost" id="rn-all">Select all</button>'+
          '<button class="btn ghost" id="rn-none">Select none</button>'+
          '<span class="help" id="rn-count">0 selected. Shift-click to select a range.</span></div>'+
          '<div id="rn-list" style="max-height:320px;overflow:auto">'+eligible.map(x=>
          '<label style="display:block;user-select:none"><input type="checkbox" class="rn-file" value="'+esc(x.file)+'"> <code>'+
          esc(x.file)+'</code> &rarr; <code>'+esc(x.target)+'</code></label>').join('')+'</div>':'')+
        (blocked.length?'<details><summary class="help" style="cursor:pointer">Why '+blocked.length+
          ' file(s) were skipped</summary><div style="max-height:260px;overflow:auto;font-size:12px;color:var(--dim)">'+
          blocked.slice(0,300).map(x=>'<div><code>'+esc(x.file)+'</code> - '+esc(x.reason||'Not safe to rename')+'</div>').join('')+
          '</div></details>':'')+
        (eligible.length?'<p><button class="btn" id="rn-apply">Rename selected files</button></p>':'');
      const prevPage=$('#rn-prev-page'), nextPage=$('#rn-next-page');
      if(prevPage)prevPage.onclick=()=>startRenamePreview(Math.max(0,a.offset-500),a.platform,a.scope);
      if(nextPage)nextPage.onclick=()=>startRenamePreview(a.next_offset||0,a.platform,a.scope);
      const applyButton=$('#rn-apply'), rnList=$('#rn-list');
      if(rnList){
        const picker=wireCheckList(rnList,'.rn-file',()=>{
          const n=picker.count();
          $('#rn-count').textContent=n+' of '+eligible.length+' selected. Shift-click to select a range.';
          applyButton.textContent=n?'Rename '+n+' selected file'+(n===1?'':'s'):'Rename selected files';
        });
        $('#rn-all').onclick=()=>picker.set(true);
        $('#rn-none').onclick=()=>picker.set(false);
      }
      if(applyButton)applyButton.onclick=async()=>{
        const files=[...rnOut.querySelectorAll('.rn-file:checked')].map(x=>x.value);
        if(!files.length){toast('Select at least one file to rename.');return;}
        if(!confirm('Rename '+files.length+' verified file(s) to the paths shown? ROMarr will keep a journal so you can roll this back.'))return;
        applyButton.disabled=true;
        const result=await j('/api/v1/audit/renames/apply',{method:'POST',
          headers:{'Content-Type':'application/json'},
          body:JSON.stringify({platform:a.platform,files})});
        if(result.error){toast(result.error);applyButton.disabled=false;return;}
        toast('Renamed '+result.entries.length+' file(s).');
        paintRenameState(await j('/api/v1/audit/renames').catch(()=>data));
      };
    }else{
      rnOut.innerHTML='<p class="help">No preview yet. Choose a platform with DATs loaded under Settings, then preview.</p>';
    }
    const journals=(data.manifests||[]).filter(m=>m.status!=='rolled_back').slice(0,10);
    rnJournals.innerHTML=journals.length?'<h4>Rename history</h4>'+journals.map(m=>
      '<div class="row" style="justify-content:space-between"><span class="help">'+
      esc(m.status)+' - '+(m.entries||[]).length+' file(s) - <code>'+esc(m.manifest_id||'')+
      '</code></span><button class="btn ghost rn-rollback" data-id="'+esc(m.manifest_id||'')+'">Restore original names</button></div>'
    ).join(''):'';
    rnJournals.querySelectorAll('.rn-rollback').forEach(button=>button.onclick=async()=>{
      if(!confirm('Restore the original names? ROMarr will refuse to overwrite a file that appeared in the meantime.'))return;
      button.disabled=true;
      const result=await j('/api/v1/audit/renames/rollback',{method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({manifest_id:button.dataset.id})});
      if(result.error){toast(result.error);button.disabled=false;return;}
      toast('Original names restored.');
      paintRenameState(await j('/api/v1/audit/renames').catch(()=>data));
    });
  };
  j('/api/v1/audit/renames').then(paintRenameState).catch(()=>{});
  const startRenamePreview=async(offset=0,platform=$('#rn-plat').value,scope=$('#rn-scope').value)=>{
    if(!platform){ toast('Select a platform'); return; }
    clearInterval(rnTimer);
    const started=await j('/api/v1/audit/renames/preview',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({platform,scope,offset})});
    if(started.error){toast(started.error);return;}
    paintRenameState({preview:started,manifests:[]});
    rnTimer=setInterval(async()=>{
      if(!$('#rn-out')){clearInterval(rnTimer);return;}
      const current=await j('/api/v1/audit/renames').catch(()=>null);
      if(current)paintRenameState(current);
      if(current&&current.preview&&current.preview.status!=='running')clearInterval(rnTimer);
    },2000);
  };
  $('#rn-preview').onclick=()=>startRenamePreview(0);
};

// ---- Soundtracks: the card on a game page, and the Duplicates page ----------------
const SND_SOURCE={zophar:"Zophar's Domain",archive:'Internet Archive'};
const SND_FORMAT={mp3:['Download MP3','MP3 files (plays everywhere)'],
  original:['Download original rips','Native rips such as SPC or VGM. RomM only plays SPC, VGM, VGZ and GYM; other formats are skipped.'],
  files:['Download audio files','The audio files from this item'],flac:['Download FLAC','Lossless files']};
const sndBytes=n=>n>=1073741824?(n/1073741824).toFixed(1)+' GB':n>=1048576?(n/1048576).toFixed(1)+' MB':Math.max(1,Math.round((n||0)/1024))+' KB';
const sndPost=(u,b)=>{
  const scope=($('#snd-library')||{}).value||'';
  b=Object.assign({library:scope},b||{});
  if(u.includes('/dups/')){
    if(b.keep&&!String(b.keep).includes(':')) b.keep=scope+':'+b.keep;
    if(b.id&&!String(b.id).includes(':')) b.id=scope+':'+b.id;
    if(b.drop) b.drop=b.drop.map(x=>String(x).includes(':')?x:scope+':'+x);
  }
  return j(u,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(b||{})});};
const sndHref=value=>{try{const url=new URL(String(value));return ['https:','http:'].includes(url.protocol)&&!url.username&&!url.password?esc(url.href):'#';}catch{return '#';}};
const SND_DOWN={error:'Could not reach ROMarr'};
function soundtrackCard(d,epoch){
  const box=$('#g-snd'); if(!box) return;
  const id=encodeURIComponent(d.rom_id);
  box.innerHTML=`<div class="card"><h3>Soundtrack</h3>
    <div id="snd-status" role="status" aria-live="polite" class="help">Asking RomM what it has…</div>
    <div id="snd-prog"></div>
    <div class="gh-act" id="snd-act" style="margin-top:10px"></div>
    <div class="field" style="margin-top:10px"><label for="snd-q">Search terms</label>
      <input type="search" id="snd-q" value="${esc(d.title)}" autocomplete="off"></div>
    <div id="snd-res" style="margin-top:12px"></div>
    <div id="snd-tor" style="margin-top:12px"></div></div>`;
  const stat=$('#snd-status'), prog=$('#snd-prog'), act=$('#snd-act'), res=$('#snd-res');
  let timer=null;
  const gone=()=>epoch!==pageVersion||!stat.isConnected;
  const bar=job=>`<label class="help" for="snd-bar">${esc(job.step||'Working…')}${job.made?` (${fmt(job.made)} added)`:''}</label>
    <progress id="snd-bar" style="width:100%" max="100" ${job.pct==null?'':`value="${Math.round(job.pct*100)}"`}></progress>`;
  // A job is over once its state has left "running" AND `finished` is stamped:
  // the stamp comes after the undo journal is written, so reading status earlier
  // would show a stale "undoable" count.
  const watch=jobId=>{
    timer=setTimeout(async()=>{
      const r=await j('/api/v1/soundtracks/jobs').catch(()=>({items:[]}));
      if(gone()) return;
      const job=(r.items||r.jobs||[]).find(x=>x.id===jobId);
      if(!job||(job.state!=='running'&&job.finished)){ load(); return; }
      prog.innerHTML=bar(job); watch(jobId);
    },1500);
  };
  const load=async()=>{
    if(timer){clearTimeout(timer);timer=null;}
    const s=await j('/api/v1/soundtracks/game?id='+id).catch(()=>SND_DOWN);
    if(gone()) return;
    if(!s.id){ stat.textContent=s.error||'Soundtracks are not available for this game.'; act.innerHTML=''; return; }
    const job=s.job, running=!!job&&(job.state==='running'||!job.finished);
    stat.textContent=(s.track_count==null?(s.error||'RomM did not answer.'):
      (s.track_count?`RomM has ${fmt(s.track_count)} soundtrack file${s.track_count===1?'':'s'} for this game.`:'No soundtrack stored for this game yet.'))
      +(s.undoable?` ROMarr added ${fmt(s.undoable)} of them.`:'')
      +((job&&job.state==='error')?` Last attempt failed: ${job.message}`:'')
      +((job&&job.state==='done'&&job.message)?` ${job.message}.`:'');
    prog.innerHTML=running?bar(job):'';
    const wt=s.watch;
    if(wt&&!['added','cancelled'].includes(wt.state)){
      const active=['downloading','importing'].includes(wt.state);
      stat.textContent+=` Torrent “${wt.release}”: ${wt.message}.`+(active?' It will be added to RomM automatically when it finishes.':'');
      if(active&&!running){ timer=setTimeout(load,10000); }
    } else if(wt&&wt.state==='added'&&!s.undoable&&!running){ stat.textContent+=` ${wt.message}.`; }
    act.innerHTML=`<button class="btn" id="snd-find" ${running?'disabled':''}>Search for a soundtrack</button>
      <button class="btn ghost" id="snd-tor-go" ${running?'disabled':''}>Search torrents</button>
      <button class="btn ghost" id="snd-lib" ${running?'disabled':''}>Use an album from your music library</button>
      ${(wt&&['downloading','importing'].includes(wt.state))?`<button class="btn ghost" id="snd-wcancel">Stop watching torrent</button>`:''}
      ${s.undoable?`<button class="btn danger" id="snd-undo" ${running?'disabled':''}>Undo (remove ${fmt(s.undoable)} added)</button>`:''}`;
    $('#snd-find').onclick=find;
    $('#snd-tor-go').onclick=torrents;
    $('#snd-lib').onclick=pickAlbum;
    const u=$('#snd-undo'); if(u) u.onclick=undo;
    const wc=$('#snd-wcancel'); if(wc) wc.onclick=async()=>{ await sndPost('/api/v1/soundtracks/torrents/cancel',{id:d.rom_id}).catch(()=>SND_DOWN); load(); };
    if(running&&job.id) watch(job.id);
  };
  const undo=async()=>{
    if(!confirm('Remove the soundtrack files ROMarr added to this game from RomM? Files you added yourself are not touched.')) return;
    $('#snd-undo').disabled=true;
    const r=await sndPost('/api/v1/soundtracks/undo',{id:d.rom_id}).catch(()=>SND_DOWN);
    toast(r.error||`Removed ${fmt(r.removed)} file${r.removed===1?'':'s'}`);
    load();
  };
  // Albums come from a music folder on the server; picking one uploads its audio through RomM.
  const pickAlbum=()=>{
    const m=document.createElement('div'); m.className='modal'; m.dataset.soundtrack='true';
    m.innerHTML=`<div class="box" role="dialog" aria-modal="true" aria-label="Use an album from your music library">
      <h3>Use an album from your music library</h3>
      <div class="sub">Search your music folder. The audio RomM can play is added to ${esc(d.title)}; the folder itself is never changed.</div>
      <div class="row" role="tablist" aria-label="How to pick" style="gap:6px;margin-bottom:8px">
        <button class="btn" role="tab" id="alb-t-s" aria-selected="true">Search</button>
        <button class="btn ghost" role="tab" id="alb-t-b" aria-selected="false">Browse folders</button></div>
      <div id="alb-search"><div class="field"><label for="alb-q">Album or artist</label><input type="search" id="alb-q" autocomplete="off" placeholder="Artist or album name, e.g. Arctic Monkeys"></div>
      <div id="alb-res" role="status" aria-live="polite" class="help"></div></div>
      <div id="alb-browse" hidden></div>
      <div class="foot"><button class="btn ghost sp" data-close>Close</button></div></div>`;
    document.body.append(m);
    window.addEventListener('hashchange',()=>m.remove(),{once:true});
    m.addEventListener('keydown',event=>{if(event.key==='Escape'){m.remove();event.preventDefault();}});
    m.onclick=e=>{ if(e.target===m||e.target.dataset.close!==undefined) m.remove(); };
    const q=m.querySelector('#alb-q'), out=m.querySelector('#alb-res'); q.focus();
    let seq=0, wait=null;
    const run=async()=>{
      const mine=++seq, term=q.value.trim();
      const r=await j('/api/v1/soundtracks/library/search?q='+encodeURIComponent(term)).catch(()=>SND_DOWN);
      if(mine!==seq||!out.isConnected) return;
      if(r.error){ out.textContent=r.error; return; }
      const a=r.albums||[];
      // Suggestions: clicking one puts the name in the box, so it is clear what kind of text belongs there.
      const sugg=term?[...new Set(a.map(x=>x.id.split('/')[0]).filter(n=>n&&n!==term))].slice(0,6):(r.samples||[]);
      const chips=sugg.length?`<div class="row" style="gap:6px;flex-wrap:wrap;margin:6px 0">${term?'<span class="help">Artists:</span>':'<span class="help">Try:</span>'}
        ${sugg.map(n=>`<button type="button" class="btn ghost alb-sg" style="padding:2px 10px;font-size:12px">${esc(n)}</button>`).join('')}</div>`:'';
      const hit=()=>out.querySelectorAll('.alb-sg').forEach(b=>b.onclick=()=>{ q.value=b.textContent; q.focus(); run(); });
      if(!term){
        out.innerHTML=`<p class="help">Type part of an artist or album name. ${fmt(r.total||0)} albums by ${fmt(r.artists||0)} artists in the library.</p>${chips}`;
        hit(); return;
      }
      out.innerHTML=chips+(a.length?`<div class="tablewrap"><table><caption class="sr-only">Albums in the music library</caption>
        <thead><tr><th scope="col">Album</th><th scope="col">Tracks</th><th scope="col">Size</th><th scope="col"><span class="sr-only">Add</span></th></tr></thead><tbody>
        ${a.map((x,i)=>`<tr><td>${esc(x.id)}</td><td>${fmt(x.tracks)}</td><td>${esc(sndBytes(x.bytes))}</td>
          <td><button class="btn alb-use" data-i="${i}">Use this album</button></td></tr>`).join('')}</tbody></table></div>`:'<p class="help">No album matches.</p>');
      hit();
      out.querySelectorAll('.alb-use').forEach(btn=>btn.onclick=async()=>{
        out.querySelectorAll('.alb-use').forEach(o=>o.disabled=true);
        const g=await sndPost('/api/v1/soundtracks/library/add',{id:d.rom_id,album:a[+btn.dataset.i].id}).catch(()=>SND_DOWN);
        if(g.error){ toast(g.error); out.querySelectorAll('.alb-use').forEach(o=>o.disabled=false); return; }
        m.remove(); toast('Adding the album'); load();
      });
    };
    q.oninput=()=>{ clearTimeout(wait); wait=setTimeout(run,150); };
    q.onkeydown=e=>{ if(e.key==='Enter'){ e.preventDefault(); const f=out.querySelector('.alb-use'); if(f) f.click(); } };
    run();
    // Folder browser: walk the library one level at a time; any folder with audio beneath it can be used.
    const bro=m.querySelector('#alb-browse'), tS=m.querySelector('#alb-t-s'), tB=m.querySelector('#alb-t-b');
    const show=b=>{ m.querySelector('#alb-search').hidden=b; bro.hidden=!b;
      tS.className=b?'btn ghost':'btn'; tB.className=b?'btn':'btn ghost'; tS.setAttribute('aria-selected',!b); tB.setAttribute('aria-selected',b);
      if(b&&!bro.dataset.loaded){ bro.dataset.loaded=1; walk(''); } };
    tS.onclick=()=>{ show(false); q.focus(); }; tB.onclick=()=>show(true);
    const walk=async rel=>{
      bro.innerHTML='<p class="help">Loading…</p>';
      const r=await j('/api/v1/soundtracks/library/browse?path='+encodeURIComponent(rel)).catch(()=>SND_DOWN);
      if(!bro.isConnected) return;
      if(r.error){ bro.innerHTML=`<p class="help" role="alert">${esc(r.error)}</p>`; return; }
      const parts=r.path?r.path.split('/'):[];
      const crumbs=['<button type="button" class="btn ghost alb-go" data-p="" style="padding:2px 8px">Library</button>']
        .concat(parts.map((n,i)=>`<button type="button" class="btn ghost alb-go" data-p="${esc(parts.slice(0,i+1).join('/'))}" style="padding:2px 8px">${esc(n)}</button>`)).join(' / ');
      bro.innerHTML=`<div class="row" style="gap:4px;flex-wrap:wrap;margin-bottom:8px">${crumbs}</div>
        ${r.path?`<div class="row" style="margin-bottom:8px"><span class="help sp">${r.tracks?fmt(r.tracks)+' audio files here':'Subfolders are included'}</span>
          <button class="btn alb-here">Use this folder</button></div>`:''}
        <div class="tablewrap" style="max-height:320px;overflow:auto"><table><caption class="sr-only">Folders</caption><tbody>
        ${r.dirs.length?r.dirs.map(x=>`<tr><td><button type="button" class="btn ghost alb-go" data-p="${esc((r.path?r.path+'/':'')+x.name)}" style="border:0;padding:2px 6px">📁 ${esc(x.name)}</button></td>
          <td class="help">${x.tracks?fmt(x.tracks)+' tracks':''}</td>
          <td><button type="button" class="btn alb-use2" data-p="${esc((r.path?r.path+'/':'')+x.name)}">Use</button></td></tr>`).join(''):'<tr><td class="help">No subfolders.</td></tr>'}
        </tbody></table></div>`;
      bro.querySelectorAll('.alb-go').forEach(b=>b.onclick=()=>walk(b.dataset.p));
      const use=async p=>{
        bro.querySelectorAll('button').forEach(o=>o.disabled=true);
        const g=await sndPost('/api/v1/soundtracks/library/add',{id:d.rom_id,album:p}).catch(()=>SND_DOWN);
        if(g.error){ toast(g.error); bro.querySelectorAll('button').forEach(o=>o.disabled=false); return; }
        m.remove(); toast('Adding the album'); load();
      };
      bro.querySelectorAll('.alb-use2').forEach(b=>b.onclick=()=>use(b.dataset.p));
      const h=bro.querySelector('.alb-here'); if(h) h.onclick=()=>use(r.path);
    };
  };
  // Manual indexer search with the typed terms. Grab hands the torrent to qBittorrent; the server then
  // watches it and uploads the audio to RomM on completion. It is never imported as a ROM.
  const torrents=async()=>{
    const b=$('#snd-tor-go'), out=$('#snd-tor'); b.disabled=true; b.textContent='Searching…';
    out.innerHTML='';
    let q=$('#snd-q').value.trim(); if(q===d.title) q+=' soundtrack';
    const r=await j('/api/v1/soundtracks/torrents?id='+id+'&q='+encodeURIComponent(q)).catch(()=>SND_DOWN);
    if(gone()||!out.isConnected) return;
    b.disabled=false; b.textContent='Search torrents';
    if(r.error){ out.innerHTML=`<p class="help" role="alert">${esc(r.error)}</p>`; return; }
    const it=r.items||[];
    out.innerHTML=it.length?`<p class="help">Torrents for “${esc(r.term)}”. Grab sends the torrent to qBittorrent; when it finishes ROMarr adds its audio to this game in RomM (you can undo it).</p>
      <div class="tablewrap"><table><caption class="sr-only">Torrent results</caption>
      <thead><tr><th scope="col">Release</th><th scope="col">Size</th><th scope="col">Seeders</th><th scope="col">Indexer</th><th scope="col"><span class="sr-only">Grab</span></th></tr></thead><tbody>
      ${it.map((x,i)=>`<tr><td>${esc(x.title)}${x.info_url?` <a href="${sndHref(x.info_url)}" target="_blank" rel="noopener noreferrer">Open ↗</a>`:''}</td>
        <td style="white-space:nowrap">${esc(sndBytes(x.size))}</td><td>${fmt(x.seeders)}</td><td>${esc(x.indexer||'—')}</td>
        <td>${x.grabbable?`<button class="btn ghost tor-grab" data-i="${i}">Grab</button>`:'<span class="help">no link</span>'}</td></tr>`).join('')}
      </tbody></table></div>`:'<p class="help">No torrents found. Try different terms.</p>';
    out.querySelectorAll('.tor-grab').forEach(btn=>btn.onclick=async()=>{
      btn.disabled=true; btn.textContent='Grabbing…';
      const g=await sndPost('/api/v1/soundtracks/torrents/grab',{id:d.rom_id,release:it[+btn.dataset.i].id}).catch(()=>SND_DOWN);
      btn.textContent=g.ok?'Sent':'Grab'; if(!g.ok) btn.disabled=false; else load();
      toast(g.ok?`Sent to ${g.client}; ROMarr will add it when it finishes`:(g.error||'Could not grab that release'));
    });
  };
  $('#snd-q').onkeydown=e=>{ if(e.key==='Enter'){ e.preventDefault(); $('#snd-find')&&$('#snd-find').click(); } };
  const find=async()=>{
    const b=$('#snd-find'); b.disabled=true; b.textContent='Searching…';
    res.innerHTML='';
    const r=await j('/api/v1/soundtracks/search?id='+id+'&q='+encodeURIComponent($('#snd-q').value)).catch(()=>SND_DOWN);
    if(gone()||!res.isConnected) return;
    b.disabled=false; b.textContent='Search again';
    if(r.error){ res.innerHTML=`<p class="help" role="alert">${esc(r.error)}</p>`; return; }
    const c=r.candidates||[];
    res.innerHTML=(c.length?`<div class="tablewrap"><table><caption class="sr-only">Soundtrack candidates for ${esc(d.title)}</caption>
      <thead><tr><th scope="col">Title</th><th scope="col">Source</th><th scope="col">Platform</th><th scope="col">Match</th><th scope="col">Download</th></tr></thead><tbody>
      ${c.map((x,i)=>`<tr><td>${esc(x.title)} ${x.year?`<span class="rc-y">${esc(x.year)}</span>`:''}
          <a href="${sndHref(x.url)}" target="_blank" rel="noopener noreferrer">Open ↗</a></td>
        <td>${esc(SND_SOURCE[x.provider]||x.provider)}</td>
        <td>${x.platform_match?'<span class="pill">Same platform</span>':esc(x.console||'—')}</td>
        <td>${Math.round((x.score||0)*100)}%</td>
        <td>${(x.formats||[]).map(f=>`<button class="btn ghost snd-dl" data-i="${i}" data-f="${esc(f)}" title="${esc((SND_FORMAT[f]||[f,''])[1])}" style="padding:3px 10px;font-size:12px">${esc((SND_FORMAT[f]||[f])[0])}</button>`).join(' ')}</td></tr>`).join('')}
      </tbody></table></div>`:`<p class="help">Nothing found on the enabled sources.${(r.errors||[]).length?' Some sources did not answer.':''} Try the sites below.</p>`)
      +`<p class="help" style="margin-top:10px">Search by hand:
        ${(r.links||[]).map(l=>`<a href="${sndHref(l.url)}" target="_blank" rel="noopener noreferrer">${esc(l.name)}</a>`).join(' · ')}</p>`;
    res.querySelectorAll('.snd-dl').forEach(btn=>btn.onclick=async()=>{
      const x=c[+btn.dataset.i];
      res.querySelectorAll('.snd-dl').forEach(o=>o.disabled=true);
      const ask=force=>sndPost('/api/v1/soundtracks/download',{id:d.rom_id,candidate:{provider:x.provider,id:x.id},format:btn.dataset.f,force})
        .catch(()=>SND_DOWN);
      let g=await ask(false);
      // Another game already holds this soundtrack: a second copy is what the Duplicates page exists to clean up.
      if(g.held_by&&confirm(String(g.error||'').replace(/; not downloaded again.*$/,'')+'.\n\nDownload it for this game as well?')) g=await ask(true);
      if(g.error){ toast(g.error); res.querySelectorAll('.snd-dl').forEach(o=>o.disabled=false); return; }
      toast('Download started');
      load();
    });
  };
  load();
}
// Duplicates: games whose stored soundtracks are byte-for-byte identical. The scan
// and the merge both run on the server; this lists, asks, and shows progress.
async function soundtrackDuplicates(renderEpoch,scope){
  const page=$('#snd-duplicates');
  page.innerHTML=`<div class="card"><div role="tablist" aria-label="Soundtracks" class="row" style="gap:6px;margin-bottom:12px">
      <button class="btn" role="tab" id="snd-tab-dups" aria-selected="true" aria-controls="snd-panel">Duplicates</button></div>
    <div id="snd-panel" role="tabpanel" aria-labelledby="snd-tab-dups"></div></div>`;
  const panel=$('#snd-panel');
  let timer=null;
  const load=async()=>{
    if(timer){clearTimeout(timer);timer=null;}
    const r=await j('/api/v1/soundtracks/dups?library='+encodeURIComponent(scope)).catch(()=>SND_DOWN);
    if(renderEpoch!==pageVersion||!panel.isConnected) return;
    if(r.error){ panel.innerHTML=`<p class="help" role="alert">${esc(r.error)}</p>`; return; }
    const scan=r.scan, running=scan&&scan.state==='running';
    const groups=r.groups||[], merged=r.merged||[];
    panel.innerHTML=`<p class="help">Games whose stored soundtracks are identical. Scanning compares the real file bytes (SHA-256) read from RomM.
        Pick the game to keep: the others lose their copy (removed through RomM) and the merge can be undone.</p>
      <div class="row" style="gap:10px;align-items:center;margin:10px 0"><button class="btn" id="dp-scan" ${running?'disabled':''}>Scan for duplicates</button>
        <span class="help" role="status" aria-live="polite">${running?esc(scan.step):(scan&&scan.state==='error'?'Scan failed: '+esc(scan.message):
          (r.scanned?'Last scan '+esc(fmtDate(new Date(r.scanned*1000).toISOString()))+': '+fmt(groups.length)+' set'+(groups.length===1?'':'s')+' of duplicates.':'Not scanned yet.'))}</span></div>
      ${running?`<progress style="width:100%" max="100" aria-label="Scan progress" ${scan.pct==null?'':`value="${Math.round(scan.pct*100)}"`}></progress>`:''}
      <div id="dp-job"></div>
      ${groups.map((g,gi)=>`<fieldset class="card" style="margin:12px 0"><legend>${fmt(g.tracks)} track${g.tracks===1?'':'s'}, ${esc(sndBytes(g.bytes))} each</legend>
        <div class="tablewrap"><table><caption class="sr-only">Games sharing one soundtrack</caption>
        <thead><tr><th scope="col">Keep</th><th scope="col">Game</th><th scope="col">Platform</th></tr></thead><tbody>
        ${g.games.map((x,i)=>`<tr><td><input type="radio" name="keep-${gi}" value="${esc(x.id)}" aria-label="Keep the soundtrack on ${esc(x.name)}" ${i===0?'checked':''}></td>
          <td>${esc(x.name)}</td><td>${esc(x.platform)}</td></tr>`).join('')}</tbody></table></div>
        <button class="btn dp-merge" data-g="${gi}">Merge into the kept game</button></fieldset>`).join('')}
      ${(!groups.length&&r.scanned&&!running)?'<p class="help">No identical soundtracks found.</p>':''}
      ${merged.length?`<h3 style="margin-top:18px">Merged</h3><div class="tablewrap"><table><caption class="sr-only">Merged soundtracks that can be restored</caption>
        <thead><tr><th scope="col">Game</th><th scope="col">Soundtrack kept on</th><th scope="col"><span class="sr-only">Undo</span></th></tr></thead><tbody>
        ${merged.map(x=>`<tr><td>${esc(x.drop_title||x.drop_id)}${x.state==='partial'?' <span class="pill">incomplete</span>':''}</td>
          <td>${esc(x.keep_title||x.keep_id)}</td>
          <td><button class="btn ghost dp-undo" data-id="${esc(x.drop_id)}">Undo (restore its copy)</button></td></tr>`).join('')}</tbody></table></div>`:''}`;
    $('#dp-scan').onclick=async()=>{
      const a=await sndPost('/api/v1/soundtracks/dups/scan').catch(()=>SND_DOWN);
      if(a.error) toast(a.error);
      load();
    };
    panel.querySelectorAll('.dp-merge').forEach(btn=>btn.onclick=async()=>{
      const g=groups[+btn.dataset.g], keep=panel.querySelector(`input[name="keep-${btn.dataset.g}"]:checked`).value;
      const others=g.games.filter(x=>x.id!==keep);
      if(!confirm(`Keep the soundtrack on ${g.games.find(x=>x.id===keep).name} and remove the identical copy from ${others.map(x=>x.name).join(', ')}? This can be undone.`)) return;
      panel.querySelectorAll('button').forEach(o=>o.disabled=true);
      const a=await sndPost('/api/v1/soundtracks/dups/merge',{keep,drop:others.map(x=>x.id)}).catch(()=>SND_DOWN);
      toast(a.error||'Merging…');
      follow(a.error?null:a.id);
    });
    panel.querySelectorAll('.dp-undo').forEach(btn=>btn.onclick=async()=>{
      btn.disabled=true;
      const a=await sndPost('/api/v1/soundtracks/dups/unmerge',{id:btn.dataset.id}).catch(()=>SND_DOWN);
      toast(a.error||'Restoring…');
      follow(a.error?null:a.id);
    });
    if(running) timer=setTimeout(load,1500);
  };
  // Merge and restore are jobs too: follow the one we started until it ends, then show the result.
  const follow=async id=>{
    if(!id){ load(); return; }
    const jobs=await j('/api/v1/soundtracks/jobs').catch(()=>({items:[]}));
    if(renderEpoch!==pageVersion||!panel.isConnected) return;
    const job=(jobs.items||jobs.jobs||[]).find(x=>x.id===id);
    if(job&&(job.state==='running'||!job.finished)){ const box=$('#dp-job'); if(box) box.textContent=job.step||'Working…'; timer=setTimeout(()=>follow(id),1500); return; }
    if(job) toast(job.message||job.state);
    load();
  };
  load();
};


RENDER.soundtracks=async()=>{
  const epoch=pageVersion, page=$('#page');
  page.innerHTML='<div class="card"><h2>Soundtracks</h2><p class="help">Find audio for a game in your RomM library, use an album you own, or review identical soundtracks. Nothing is downloaded until you choose it.</p><div class="field"><label for="snd-library">Library</label><select id="snd-library"></select></div><div class="field"><label for="snd-game-filter">Find a game</label><input id="snd-game-filter" type="search" placeholder="Filter game titles" autocomplete="off"></div><div class="field"><label for="snd-game">Game</label><select id="snd-game"></select></div><p class="help" id="snd-notice" role="status"></p><details><summary>Soundtrack settings</summary><div class="field"><label for="snd-music-root">Music library folder on this ROMarr host</label><input id="snd-music-root" placeholder="/music-library"><p class="help">Optional. Mount this folder read-only. ROMarr uploads only audio you select.</p></div><label><input type="checkbox" id="snd-source-zophar"> Search Zophar</label> <label><input type="checkbox" id="snd-source-archive"> Search Internet Archive</label><p><button type="button" class="btn" id="snd-save-settings">Save settings</button></p></details></div><div id="g-snd"></div><div id="snd-duplicates"></div>';
  const [targets,config]=await Promise.all([j('/api/v1/soundtracks/targets').catch(()=>SND_DOWN),j('/api/v1/config').catch(()=>({}))]);
  if(epoch!==pageVersion||activePage!=='soundtracks')return;
  const settings=config.settings||config;
  $('#snd-music-root').value=settings.music_library_root||'';
  for(const source of ['zophar','archive'])$('#snd-source-'+source).checked=String(settings.soundtrack_sources??'zophar,archive').split(',').includes(source);
  $('#snd-save-settings').onclick=async()=>{
    const values={music_library_root:$('#snd-music-root').value.trim(),soundtrack_sources:['zophar','archive'].filter(x=>$('#snd-source-'+x).checked).join(',')};
    const result=await j('/api/v1/config',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(values)}).catch(()=>SND_DOWN);
    if(epoch!==pageVersion||activePage!=='soundtracks')return;
    toast(result.error||'Soundtrack settings saved');
  };
  const libraries=targets.libraries||[];
  let games=targets.games||[],matched=targets.total||games.length,requestSeq=0,filterTimer=null;
  const lib=$('#snd-library'), picker=$('#snd-game'),filter=$('#snd-game-filter');
  lib.innerHTML=libraries.map(x=>`<option value="${esc(x.id)}">${esc(x.name)}</option>`).join('');
  if(!libraries.length){$('#snd-notice').textContent=targets.error||'Add a RomM library under Settings → Libraries to use soundtracks.';picker.disabled=true;return;}
  const fill=()=>{
    const previous=picker.value,term=filter.value.toLocaleLowerCase();
    const rows=games.filter(x=>x.library===lib.value);
    picker.innerHTML='<option value="">Choose a game…</option>'+rows.map(x=>`<option value="${esc(x.id)}">${esc(x.name)} (${esc(x.platform)})</option>`).join('');
    if(rows.some(x=>x.id===previous))picker.value=previous;
    $('#snd-notice').textContent=rows.length+' games shown'+(matched>rows.length?' of '+matched+'. Type a title to narrow the list.':'');
  };
  picker.onchange=()=>{
    document.querySelectorAll('.modal[data-soundtrack]').forEach(modal=>modal.remove());
    $('#g-snd').innerHTML='';
    const game=games.find(x=>x.id===picker.value&&x.library===lib.value);
    if(game)soundtrackCard({rom_id:game.id,title:game.name},epoch);
  };
  const refreshGames=async()=>{
    const sequence=++requestSeq,scope=lib.value,term=filter.value;
    const result=await j('/api/v1/soundtracks/targets?library='+encodeURIComponent(scope)+'&q='+encodeURIComponent(term)).catch(()=>SND_DOWN);
    if(epoch!==pageVersion||activePage!=='soundtracks'||sequence!==requestSeq||lib.value!==scope)return;
    if(result.error){$('#snd-notice').textContent=result.error;return;}
    games=result.games||[];matched=result.total||games.length;fill();picker.onchange();
  };
  lib.onchange=()=>{picker.value='';picker.onchange();refreshGames();soundtrackDuplicates(epoch,lib.value);};
  filter.oninput=()=>{clearTimeout(filterTimer);filterTimer=setTimeout(refreshGames,150);};
  fill();if(filter.value.trim())refreshGames();soundtrackDuplicates(epoch,lib.value);
};

RENDER.queue=async()=>{
  clearInterval(RENDER._queueTimer); RENDER._queueTimer=null;
  const ver=typeof pageVersion==='number'?pageVersion:0;
  const qv=(RENDER._qVer=(RENDER._qVer||0));
  const d=await j('/api/v1/queue');
  if((typeof activePage!=='undefined'&&activePage!=='queue')||(typeof pageVersion==='number'&&pageVersion!==ver)||(RENDER._qVer||0)!==qv) return;
  const failed=(d.items||[]).filter(i=>i.state==='failed').length;
  const done=(d.items||[]).filter(i=>i.state==='imported').length;
  $('#page').innerHTML=`<div class="row" style="margin-bottom:12px">
      <button class="btn ghost" id="q-import">Import completed now</button>
      <button class="btn ghost" id="q-refresh">Refresh</button>
      ${failed?`<button class="btn ghost" id="q-clearfail">Clear ${failed} failed</button>`:''}
      ${done?`<button class="btn ghost" id="q-cleardone">Clear ${done} imported</button>`:''}
      <span class="help" style="margin:0">${(d.items||[]).length}${d.max_queue?' / '+d.max_queue:(typeof SETTINGS!=='undefined'&&SETTINGS&&SETTINGS.max_queue?' / '+SETTINGS.max_queue:'')} in flight</span>
    </div>`+(d.items.length?`<table><thead><tr><th>Game</th>
    <th>Platform</th><th>Release</th><th>Seeders</th><th>State</th><th></th></tr></thead><tbody>
    ${d.items.map((i,n)=>`<tr><td>${esc(i.game)}</td><td>${esc(i.platform)}</td>
      <td>${esc(i.release||'—')}</td><td>${i.seeders||'—'}</td>
      <td><span class="pill ${esc(i.state)}">${esc(i.state)}</span>
      ${Number.isFinite(i.progress)?`<div class="help">${i.progress.toFixed(1)}% · ${i.eta===null?'ETA unknown':Math.ceil(i.eta/60)+' min left'} · ${(i.speed/1048576).toFixed(1)} MB/s</div>`:''}
      ${i.detail?`<div style="color:var(--dim);font-size:11.5px">${esc(i.detail)}</div>`:''}
      </td><td style="text-align:right"><div class="rowact">
        ${['failed','import-failed'].includes(i.state)?`<button data-qretry="${n}">Retry</button>`:''}
        ${i.can_preview_import?`<button data-qplan="${n}">Preview import</button>`:''}
        ${i.selected_file?.hash||i.retained_torrent_hash?`<button data-qresume="${n}">Resume retained torrent</button>`:''}
        <button data-qremove="${n}">Remove</button></div></td></tr>`).join('')}
      </tbody></table>`
    :'<div class="empty">Queue is empty. Requests in flight show up here.</div>');

  $('#q-import').onclick=async e=>{
    clearInterval(RENDER._queueTimer); RENDER._queueTimer=null;
    RENDER._qVer=(RENDER._qVer||0)+1;
    e.target.disabled=true; e.target.textContent='Importing…';
    const r=await j('/api/v1/command',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({name:'ImportCompleted'})});
    toast(r.message||'Done'); go('queue'); refreshCounts();
  };
  const qr=$('#q-refresh');
  if(qr) qr.onclick=()=>{qr.disabled=true; go('queue');};
  const cf=$('#q-clearfail');
  if(cf) cf.onclick=async()=>{
    clearInterval(RENDER._queueTimer); RENDER._queueTimer=null;
    RENDER._qVer=(RENDER._qVer||0)+1;
    await j('/api/v1/queue/clear',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({state:'failed'})});
    go('queue'); refreshCounts();
  };
  const cd=$('#q-cleardone');
  if(cd) cd.onclick=async()=>{
    clearInterval(RENDER._queueTimer); RENDER._queueTimer=null;
    RENDER._qVer=(RENDER._qVer||0)+1;
    await j('/api/v1/queue/clear',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({state:'imported'})});
    go('queue'); refreshCounts();
  };
  const act=async(index,action)=>{
    clearInterval(RENDER._queueTimer); RENDER._queueTimer=null;
    RENDER._qVer=(RENDER._qVer||0)+1;
    const r=await j('/api/v1/queue/action',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({index:Number(index),action})});
    toast(r.error||r.message||(action==='retry'?(r.ok?'Grabbed':'Still no luck'):'Removed'));
    go('queue'); refreshCounts();
  };
  document.querySelectorAll('[data-qplan]').forEach(b=>b.onclick=async()=>{
    clearInterval(RENDER._queueTimer); RENDER._queueTimer=null;
    RENDER._qVer=(RENDER._qVer||0)+1;
    if(typeof pageVersion==='number') ++pageVersion;
    const previewVer=typeof pageVersion==='number'?pageVersion:0;
    const previewQVer=RENDER._qVer;
    const index=Number(b.dataset.qplan);
    const post=body=>j('/api/v1/queue/import-plan',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({index,...body})});
    const data=await j('/api/v1/queue/import-plan?index='+index);
    if((typeof activePage!=='undefined'&&activePage!=='queue')||(typeof pageVersion==='number'&&pageVersion!==previewVer)||(RENDER._qVer||0)!==previewQVer) return;
    if(data.error){toast(data.error);return;}
    const plan=data.preview;
    const saved=d.items[index].import_intent||{};
    const selected=new Map((saved.choices||[]).map(c=>[c.primary,c.role]));
    $('#page').innerHTML=`<h2>Choose what enters the library</h2><p>${esc(plan.note)}</p>
      <p class="help">Package identity is unverified. Confirm the base game and associate updates or DLC yourself. Companions are selected together. Sizes below describe these members, not the whole collection.</p>
      ${plan.romm_routing?`<label>Attach to existing game <select id="q-plan-existing"><option value="">New base game from this download</option>${plan.existing_games.map(g=>`<option value="${esc(g.name)}">${esc(g.name)} (${g.bases.map(esc).join(", ")})</option>`).join("")}</select></label><p class="help">Existing-game attachments import updates/DLC only and never fulfil a missing base-game request. Loose base files require an explicit move into a game folder before attachment.</p>`:""}
      <label>Import mode <select id="q-plan-mode"><option value="single">One base game and optional packages</option><option value="collection">Collection / multiple games</option></select></label>
      <table><thead><tr><th>Import</th><th>Payload and companions</th><th>Role</th><th>Proposed destination</th></tr></thead><tbody>${plan.items.map((i,n)=>`<tr>
        <td><input type="checkbox" data-plan-check="${n}" ${(selected.has(i.primary)||(!saved.token&&i.selected))?'checked':''}></td>
        <td>${esc(i.primary)}<div class="help">${esc(i.evidence)} (${esc(i.confidence)})<br>${i.bytes==null?'Expanded size unknown':esc(String(i.bytes))+' bytes'}<br>${i.members.map(esc).join('<br>')}</div></td>
        <td><select data-plan-role="${n}"><option value="unknown">Needs review</option><option value="base">Base game</option><option value="update">Update for this base</option><option value="dlc">DLC for this base</option><option value="additional-game">Additional game</option></select></td><td>${esc(i.destination)}</td></tr>`).join('')}</tbody></table>
      <details><summary>${plan.extras.length} excluded files</summary>${plan.extras.map(esc).join('<br>')||'None'}</details>
      <p><button class="btn" id="q-plan-save">${plan.romm_routing||plan.package_routing?"Review destinations":"Save selection"}</button> <button class="btn ghost" id="q-plan-back">Back</button></p><div id="q-plan-review"></div>`;
    $('#q-plan-mode').value=saved.mode||'single';
    if(plan.romm_routing) $('#q-plan-existing').value=saved.existing_game||'';
    plan.items.forEach((i,n)=>document.querySelector(`[data-plan-role="${n}"]`).value=selected.get(i.primary)||i.role);
    $('#q-plan-back').onclick=()=>go('queue');
    // Bumped whenever the selection changes, so a review answer that arrives
    // after a change is dropped instead of binding confirmation to old roles.
    let reviewGen=0;
    const pageAt=typeof pageVersion==='number'?pageVersion:0;
    $('#q-plan-save').onclick=async()=>{
      const gen=++reviewGen;
      const choices=plan.items.flatMap((i,n)=>document.querySelector(`[data-plan-check="${n}"]`).checked?[{primary:i.primary,role:document.querySelector(`[data-plan-role="${n}"]`).value}]:[]);
      const selection={token:plan.token,choices,mode:$('#q-plan-mode').value,existing_game:plan.romm_routing?$('#q-plan-existing').value:''};
      const save=async extra=>{
        const result=await post({confirm:true,...selection,...extra});
        if(result.error){toast(result.error);return;}
        toast('Selection saved. The next import sweep will use it and retain the source.');go('queue');
      };
      if(!plan.romm_routing&&!plan.package_routing){await save({});return;}
      const reviewed=await post({review:true,...selection});
      if(gen!==reviewGen||(typeof activePage!=='undefined'&&activePage!=='queue')
         ||(typeof pageVersion==='number'&&pageVersion!==pageAt))return;
      if(reviewed.error){toast(reviewed.error);return;}
      const destinations=reviewed.preview.planned_destinations||{};
      $('#q-plan-review').innerHTML=`<h3>Confirm destination tree</h3><p class="help">Files are organized for RomM scanning; updates/DLC are not installed or applied to an emulator. Sources stay intact.</p><ul>${Object.entries(destinations).map(([primary,destination])=>`<li>${esc(primary)} → <code>${esc(destination)}</code></li>`).join('')}</ul><button class="btn" id="q-plan-confirm">Confirm these destinations</button>`;
      $('#q-plan-confirm').onclick=()=>save({reviewed_destinations:destinations});
    };
    document.querySelectorAll('[data-plan-check],[data-plan-role],#q-plan-mode,#q-plan-existing').forEach(c=>c.onchange=()=>{reviewGen++;$('#q-plan-review').innerHTML='';});
  });
  document.querySelectorAll('[data-qresume]').forEach(b=>b.onclick=()=>act(b.dataset.qresume,'resume-retained'));
  document.querySelectorAll('[data-qretry]').forEach(b=>b.onclick=()=>act(b.dataset.qretry,'retry'));
  document.querySelectorAll('[data-qremove]').forEach(b=>b.onclick=()=>act(b.dataset.qremove,'remove'));
  const snap=JSON.stringify(d.items||[]);
  if(typeof window!=='undefined'&&typeof activePage!=='undefined'&&(d.items||[]).some(i=>!['imported','failed'].includes(i.state))){
    let polling=false;
    RENDER._queueTimer=setInterval(async()=>{
      if(activePage!=='queue'||(typeof pageVersion==='number'&&pageVersion!==ver)||(RENDER._qVer||0)!==qv||!$('#q-import')){
        clearInterval(RENDER._queueTimer); RENDER._queueTimer=null; return;
      }
      if(polling||document.hidden) return;
      polling=true;
      try{
        const next=await j('/api/v1/queue').catch(()=>null);
        if(!next||!Array.isArray(next.items)) return;
        if(activePage!=='queue'||(typeof pageVersion==='number'&&pageVersion!==ver)||(RENDER._qVer||0)!==qv||!$('#q-import')) return;
        if(JSON.stringify(next.items)!==snap){
          clearInterval(RENDER._queueTimer); RENDER._queueTimer=null;
          if(typeof refreshCounts==='function') refreshCounts();
          RENDER.queue();
        }
      }finally{polling=false;}
    },5000);
  }
};

RENDER.history=async()=>{
  const d=await j('/api/v1/history?limit=100');
  $('#page').innerHTML=d.items.length?`<table><thead><tr><th>When</th><th>Event</th>
    <th>Game</th><th>Platform</th><th>Release</th><th>Indexer</th></tr></thead><tbody>
    ${d.items.map(e=>`<tr><td style="color:var(--dim)" title="${esc(e.at)}">${esc(fmtDateTime(e.at))}</td>
      <td><span class="pill ${esc(e.kind)}">${esc(e.kind)}</span></td>
      <td>${esc(e.game)}</td><td>${esc(e.platform)}</td>
      <td style="color:var(--dim)">${esc(e.release||'—')}
        ${e.kind==='compress'&&e.detail?`<div class="help">${esc(e.detail)}</div>`:''}</td>
      <td style="color:var(--dim)">${esc(e.indexer||'—')}</td></tr>`).join('')}</tbody></table>`
    :'<div class="empty">No history yet.</div>';
};


/* ---------------- schema-driven editor ---------------- */
/* The form is built from the server's field list, so a new client or indexer
   type needs no change here -- the same thing the *arrs do with their schema
   endpoints. */
let SCHEMA = { downloadclient: {}, indexer: {}, library: {},
               metadataprovider: {}, connection: {} };

async function loadSchema(kind){
  if(Object.keys(SCHEMA[kind]).length) return SCHEMA[kind];
  const d = await j(`/api/v1/${kind}/schema`);
  SCHEMA[kind] = d.types || {};
  return SCHEMA[kind];
}

function fieldHtml(f, value){
  const v = value === undefined || value === null ? f.default : value;
  const help = f.help ? `<div style="color:var(--dim);font-size:11.5px;margin-top:4px">${esc(f.help)}</div>` : '';
  if(f.type === 'bool')
    return `<label class="check"><input type="checkbox" data-f="${f.name}"
      ${v ? 'checked' : ''}><span>${esc(f.label)}</span></label>${help}`;
  // A list is edited as comma-separated text, which is what the settings file
  // holds anyway, and readForm splits it back apart.
  if(f.type === 'list')
    return `<div class="field"><label>${esc(f.label)}</label>
      <input type="text" data-f="${f.name}" data-list="1"
        value="${esc(Array.isArray(v) ? v.join(', ') : (v ?? ''))}">${help}</div>`;
  if(f.type === 'select')
    return `<div class="field"><label>${esc(f.label)}</label>
      <select data-f="${f.name}">${(f.options||[]).map(o=>{
        const [ov,ot]=Array.isArray(o)?o:[o,o];
        return `<option value="${esc(ov)}"${String(v ?? '')===String(ov)?' selected':''}>${esc(ot)}</option>`;
      }).join('')}</select>${help}</div>`;
  const t = f.type === 'int' ? 'number' : (f.type === 'secret' ? 'password' : 'text');
  return `<div class="field"><label>${esc(f.label)}</label>
    <input type="${t}" data-f="${f.name}" value="${esc(v ?? '')}"
      ${f.type === 'secret' ? 'autocomplete="new-password"' : ''}>${help}</div>`;
}

function readForm(){
  const out = {};
  document.querySelectorAll('[data-f]').forEach(el => {
    out[el.dataset.f] = el.type === 'checkbox' ? el.checked
      : el.type === 'number' ? (el.value === '' ? null : Number(el.value))
      : el.dataset.list ? el.value.split(',').map(x => x.trim()).filter(Boolean)
      : el.value;
  });
  return out;
}

function closeModal(){ document.querySelector('.modal')?.remove(); }

/* What each editable kind is called, and which page lists it. Stated once so a
   fourth kind does not mean hunting for three ternaries. */
const KINDS = {
  downloadclient: { label: 'Download Client', page: 'clients' },
  indexer:        { label: 'Indexer',         page: 'indexers' },
  library:        { label: 'Library',         page: 'libraries' },
  metadataprovider: { label: 'Metadata Provider', page: 'metadata' },
  connection: { label: 'Connection', page: 'connections' },
};

/** Choose a type, then edit it. */
async function addItem(kind, afterSave){
  const types = await loadSchema(kind);
  const m = document.createElement('div');
  m.className = 'modal';
  m.innerHTML = `<div class="box"><h3>Add ${esc((KINDS[kind]||{}).label || kind)}</h3>
    <div class="sub">Pick a type.</div>
    <div class="pick">${Object.entries(types).map(([k, t]) =>
      `<button data-t="${k}">${esc(t.label)}<small>${esc(t.protocol || k)}</small></button>`).join('')}</div>
    <div class="foot"><button class="btn ghost sp" data-close>Cancel</button></div></div>`;
  document.body.append(m);
  m.onclick = e => { if(e.target === m || e.target.dataset.close !== undefined) closeModal(); };
  m.querySelectorAll('[data-t]').forEach(b => b.onclick = () => {
    closeModal();
    editItem(kind, { type: b.dataset.t }, afterSave);
  });
}

async function editItem(kind, item, afterSave){
  const openedOn=pageVersion;
  if(kind==='downloadclient'&&item.type==='hub'&&!item.id){
    const config=await j('/api/v1/config').catch(()=>null);
    if(!config||config.error){toast('Could not load ROM Hub settings');return;}
    const clients=(config.download_clients||[]).filter(client=>String(client.type).toLowerCase()==='hub');
    const saved=clients.find(client=>client.enable!==false&&client.save_path)
      ||clients.find(client=>client.enable!==false)||clients[0];
    if(saved)item={...saved,type:'hub'};
  }
  const types = await loadSchema(kind);
  // Several setup clicks can finish loading together. The first editor owns the form.
  if(pageVersion!==openedOn||document.querySelector('.modal'))return;
  const spec = types[item.type];
  if(!spec){ toast('Unknown type: ' + item.type); return; }
  const isNew = !item.id;
  // A new entry gets the type's sensible defaults rather than an empty form.
  if(isNew){
    if(spec.default_port && item.port === undefined) item.port = spec.default_port;
    if(item.name === undefined) item.name = spec.label;
  }

  const m = document.createElement('div');
  m.className = 'modal';
  m.innerHTML = `<div class="box">
    <h3>${isNew ? 'Add' : 'Edit'} ${esc(spec.label)}</h3>
    <div class="sub">${esc(spec.protocol || (KINDS[kind]||{}).label || '')}${spec.managed ? ' · manages its own indexers' : ''}</div>
    <div id="fields">${spec.fields.filter(f => !f.advanced).map(f => fieldHtml(f, item[f.name])).join('')}
      ${spec.fields.some(f => f.advanced) ? `<details class="adv"><summary>Advanced</summary>
        ${spec.fields.filter(f => f.advanced).map(f => fieldHtml(f, item[f.name])).join('')}</details>` : ''}</div>
    <div id="testline"></div>
    <div class="foot">
      <button class="btn ghost" id="m-test">Test</button>
      ${isNew ? '' : '<button class="btn danger" id="m-del">Delete</button>'}
      <button class="btn ghost sp" data-close>Cancel</button>
      <button class="btn" id="m-save">Save</button>
    </div></div>`;
  document.body.append(m);
  m.onclick = e => { if(e.target === m || e.target.dataset.close !== undefined) closeModal(); };

  const payload = () => ({ ...readForm(), type: item.type, id: item.id });
  const line = (ok, msg) => {
    m.querySelector('#testline').className = 'testline ' + (ok ? 'ok' : 'bad');
    m.querySelector('#testline').textContent = msg;
  };

  m.querySelector('#m-test').onclick = async (e) => {
    e.target.disabled = true; line(true, 'Testing…');
    const r = await j(`/api/v1/${kind}/test`, {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify(payload()) });
    line(r.ok, r.message || (r.ok ? 'Connected' : 'Failed'));
    // A source that reads but has a kind of link with nowhere to go.
    if(r.ok && r.warn) m.querySelector('#testline').className = 'testline warn';
    e.target.disabled = false;
  };

  m.querySelector('#m-save').onclick = async (e) => {
    e.target.disabled = true;
    const saved=await j(`/api/v1/${kind}`, {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify(payload()) });
    if(saved.error){line(false,saved.error);e.target.disabled=false;return;}
    if(kind==='metadataprovider') metadataInvalidate();
    closeModal(); toast('Saved');
    if(afterSave)await afterSave();
    else go((KINDS[kind] || {}).page || 'clients');
  };

  const del = m.querySelector('#m-del');
  if(del) del.onclick = async () => {
    if(!confirm(`Remove ${item.name || spec.label}?`)) return;
    let removed;
    try{ removed=await fetch(`/api/v1/${kind}/${item.id}`, { method: 'DELETE' }); }
    catch(e){ toast('Remove failed'); return; }
    if(!removed||(!removed.ok && removed.status!==404)){ toast('Remove failed'); return; }
    if(kind==='metadataprovider') metadataInvalidate();
    closeModal(); toast('Removed'); go((KINDS[kind] || {}).page || 'clients');
  };
}

/* ---------------- settings ---------------- */
function settingsPage(title, help, body, after){
  $('#page').innerHTML=`<div class="card"><h3>${title}</h3>
    <p class="help">${help}</p>${body}
    <button class="btn" id="s-save">${esc(t('Save'))}</button></div>`;
  if(after) after();
  $('#s-save').onclick=async()=>{
    const patch={};
    try{
      document.querySelectorAll('[data-k]').forEach(el=>{
      patch[el.dataset.k]= el.type==='checkbox' ? el.checked
        : el.type==='number' ? Number(el.value)
        : el.dataset.mappings ? el.value.split('\n').map(line=>{
            const [remote,local]=line.split('=').map(x=>(x||'').trim());
            return remote&&local?{remote,local}:null;
          }).filter(Boolean)
        : el.dataset.datcatalogmap ? readDatCatalogLines(el.value)
        : el.dataset.foldermap ? Object.fromEntries(el.value.split('\n').map(line=>{
            const [plat,folder]=line.split('=').map(x=>(x||'').trim());
            return plat&&folder?[plat,folder]:null;
          }).filter(Boolean))
        : el.dataset.list ? el.value.split(',').map(s=>s.trim()).filter(Boolean)
        : el.value;
      });
    }catch(err){toast(err.message||'Invalid DAT mapping');return;}
    const saved=await j('/api/v1/config',{method:'PUT',
      headers:{'content-type':'application/json'},body:JSON.stringify(patch)});
    if(saved.error){toast(saved.error);return;}
    const relang=(SETTINGS.ui_language||'')!==(saved.ui_language||'');
    SETTINGS=saved;
    if(relang) await loadI18n();
    toast(t('Saved'));
  };
}
const fld=(k,label,val,type='text',extra='')=>`<div class="field"><label>${label}</label>
  <input type="${type}" data-k="${k}" ${extra} value="${esc(val)}"></div>`;
const chk=(k,label,val)=>`<label class="check"><input type="checkbox" data-k="${k}"
  ${val?'checked':''}><span>${label}</span></label>`;

const sel=(k,label,options,val,help='')=>`<div class="field"><label>${label}</label>
  <select data-k="${k}">${options.map(([v,t])=>
    `<option value="${v}"${String(val)===v?' selected':''}>${t}</option>`).join('')}</select>
  ${help?`<div style="color:var(--dim);font-size:11.5px;margin-top:4px">${help}</div>`:''}</div>`;

const mapLines=m=>(m||[]).map(x=>(x.remote||'')+' = '+(x.local||'')).join('\n');
const folderLines=m=>Array.isArray(m)
  ?m.map(x=>(x.platform||x.slug||'')+' = '+(x.folder||x.name||'')).join('\n')
  :Object.entries(m||{}).map(([k,v])=>k+' = '+v).join('\n');
const datCatalogLines=m=>(m&&typeof m==='object'&&!Array.isArray(m)
  ?Object.entries(m):[]).map(([catalog,slug])=>catalog+' = '+slug).join('\n');
function readDatCatalogLines(value){
  const out=Object.create(null), seen=new Set();
  for(const raw of value.split(/\r?\n/)){
    if(!raw.trim())continue;
    const split=raw.lastIndexOf('=');
    if(split<1)throw Error('DAT mapping: use exact catalog name = platform slug');
    const catalog=raw.slice(0,split).trim(),slug=raw.slice(split+1).trim();
    if(!catalog||!/^[a-z0-9][a-z0-9_-]*$/.test(slug))
      throw Error('DAT mapping: use exact catalog name = canonical platform slug');
    if(seen.has(catalog.toLocaleLowerCase()))
      throw Error('DAT mapping: duplicate catalog name');
    seen.add(catalog.toLocaleLowerCase());
    out[catalog]=slug;
  }
  return out;
}
const XCI_WARNING='Compressatorium rarely rebuilds an XCI byte for byte, so most XCI jobs '
  +'fail their round-trip check and keep the original. Each failure is recorded in History.';
RENDER.media=()=>settingsPage('Media Management',
  'Where imported ROMs are filed. This must be the same path your library server scans.',
  fld('library_path','ROM library root',SETTINGS.library_path)
  +fld('dat_path','DAT directory',SETTINGS.dat_path||'')
  +fld('decompress_path','Decompression folder',SETTINGS.decompress_path||'')
  +'<p class="dim">Folder scanned by the Decompress task. Use a path ROMarr can access.</p>'
  +sel('library_layout','Folder structure',
     [['flat','Structure A — platform/rom'],['nested','Structure B — platform/roms/rom']],
     SETTINGS.library_layout||'flat',
     'Match your library server. RomM Structure A files as '
     +'&lt;root&gt;/&lt;platform&gt;/&lt;rom&gt;; Structure B adds a roms/ level. '
     +'Per-library overrides live on the Libraries page.')
  +chk('import_require_verified','Refuse cartridge downloads that do not verify against a loaded DAT for their platform',SETTINGS.import_require_verified)
  +chk('rename_on_import','Use DAT names for verified single-file imports (disc-set filenames stay intact)',SETTINGS.rename_on_import)
  +chk('prefer_hardlinks','Prefer hardlinks; copy when unavailable (unchanged files only)',SETTINGS.prefer_hardlinks)
  +`<p class="dim">Hardlinks share file contents with the download. Editing either file changes both. Archive members are extracted normally. Shared library read permissions are required; ROMarr never changes source permissions.</p>`
  +chk('retain_downloads_after_import','Keep completed downloads for seeding after import',SETTINGS.retain_downloads_after_import)
  +chk('rescan_after_import','Tell your library server to rescan after an import',SETTINGS.rescan_after_import)
  +`<details class="adv"><summary>Advanced: Path mappings, per-platform folder overrides &amp; import rules</summary>`
  +`<div class="field"><label>Trusted DAT catalog → platform mapping (optional)</label>
     <textarea data-k="dat_catalog_platforms" data-datcatalogmap="1" rows="4"
       style="width:100%;resize:vertical;font:12px/1.5 ui-monospace,Menlo,monospace"
       placeholder="Nintendo - SNES = snes">${esc(datCatalogLines(SETTINGS.dat_catalog_platforms))}</textarea>
     <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
       One per line: exact DAT header catalog name = canonical ROMarr platform slug.
       These entries are stored for future request-aware integration; they do not
       enable automatic queue matching. Clear them before changing the DAT directory.</div></div>`
  +`<div class="field"><label>Remote path mappings</label>
     <textarea data-k="remote_path_mappings" data-mappings="1" rows="3"
       style="width:100%;resize:vertical;font:12px/1.5 ui-monospace,Menlo,monospace"
       placeholder="/data/torrents = /downloads/torrents&#10;/data/usenet = /downloads/usenet">${esc(mapLines(SETTINGS.remote_path_mappings))}</textarea>
     <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
       One per line: what the download client says = what ROMarr sees.
       Longest matching prefix wins. Using multiple clients that report the same
       container path (e.g. both qBittorrent and SABnzbd reporting <code>/downloads</code>)?
       Mount each into ROMarr (e.g. <code>/downloads/qbt</code> and <code>/downloads/sab</code>)
       and set <b>Remote Path</b> &amp; <b>Local Path</b> on each client in
       <a href="#clients">Download Clients</a>.</div></div>`
  +`<div class="field"><label>Platform folder overrides</label>
     <textarea data-k="platform_folders" data-foldermap="1" rows="3"
       style="width:100%;resize:vertical;font:12px/1.5 ui-monospace,Menlo,monospace"
       placeholder="win = Windows\nps2 = PlayStation 2">${esc(folderLines(SETTINGS.platform_folders))}</textarea>
     <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
       Optional per-platform directory names under your library root (e.g. <code>win = Windows</code>).
       Defaults to RomM's canonical filesystem slugs when blank.</div></div>`
  +chk('overwrite_existing','Overwrite an existing file',SETTINGS.overwrite_existing)
  +chk('reconcile_after_import','Reconcile Wanted aliases against verified library files after an import',SETTINGS.reconcile_after_import!==false)
  +`</details>`
  +`<details class="adv"><summary>Advanced: Switch NSZ/XCI compression &amp; multi-part package folders</summary>`
  +chk('switch_attach_extras','File Switch updates and DLC inside their game\'s folder (update/, dlc/) when the game already has one',SETTINGS.switch_attach_extras!==false)
  +chk('compress_switch_imports','Compress Switch imports (NSP to NSZ) through Compressatorium; the original is removed only after the compressed file verifies',SETTINGS.compress_switch_imports)
  +chk('compress_switch_xci','Also compress XCI imports to XCZ',SETTINGS.compress_switch_xci)
  +`<div id="s-xci-warn" class="help" style="color:var(--warn);${SETTINGS.compress_switch_xci?'':'display:none'}">
     ${esc(XCI_WARNING)}</div>`
  +fld('nsz_compression','NSZ compression (solid or block, level 1-22; XCZ always uses block)',SETTINGS.nsz_compression||'block:18','text','placeholder="block:18" pattern="(solid|block):([1-9]|1[0-9]|2[0-2])"')
  +chk('decompress_switch_imports','Decompress Switch imports (NSZ to NSP, XCZ to XCI) with ROMarr\'s built-in converter, for players and installers that cannot read NSZ. The compressed file is kept. Cannot be on together with compressing imports.',SETTINGS.decompress_switch_imports)
  +fld('switch_keys_path','Switch keys file: the path on this server to your own prod.keys (or its folder). Only the nsz tool reads it, to compress NSP/XCI and to decompress XCZ. NSZ to NSP needs no keys. ROMarr never ships, downloads or copies keys.',SETTINGS.switch_keys_path||'','text','placeholder="/config/prod.keys" autocomplete="off"')
  +chk('game_package_folders','In RomM libraries, file games with updates and DLC (PlayStation, 3DS, Wii U, Switch) as one game folder: base game in &lt;Title&gt;/, update in update/, DLC in dlc/',SETTINGS.game_package_folders!==false)
  +fld('keep_update_versions','Keep only the newest N updates of each game (0 keeps them all). Older updates in the game\'s folder are deleted when a newer one is imported; a file whose version cannot be read is never deleted.',SETTINGS.keep_update_versions||0,'number','min="0" max="99" step="1"')
  +`</details>`
  +`<details class="adv"><summary>Advanced: Antivirus &amp; hash reputation scanners (Defender, MWM, VirusTotal, ClamAV)</summary>`
  +chk('scanner_defender_enabled','Scan imports with Microsoft Defender on this Windows host',SETTINGS.scanner_defender_enabled)
  +chk('scanner_mwm_enabled','Require an antivirus result from MoveWeight Manager',SETTINGS.scanner_mwm_enabled)
  +fld('scanner_mwm_url','MoveWeight Manager URL',SETTINGS.scanner_mwm_url||'','text',
       'placeholder="https://mwm.example.com"')
  +chk('scanner_vt_enabled','Require a known VirusTotal hash report before importing',SETTINGS.scanner_vt_enabled)
  +`<p class="help">MWM needs ROMARR_MWM_TOKEN on this host and access to the same file paths.
      VirusTotal needs ROMARR_VIRUSTOTAL_API_KEY. It receives file hashes only.
      Enabled scanners must finish before a manual or completed download import can proceed.</p>`
  +chk('scan_extracted_files','Also scan the files an archive unpacks to, before they reach the library',SETTINGS.scan_extracted_files!==false)
  +chk('clamav_enabled','Scan downloads with ClamAV before importing them',SETTINGS.clamav_enabled)
  +fld('clamav_address','ClamAV address',SETTINGS.clamav_address||'','text',
     'placeholder="tcp://clamav:3310 or /run/clamav/clamd.sock"')
  +`<div style="color:var(--dim);font-size:11.5px;margin:-6px 0 12px">
     An infected download is refused and blocklisted; while ClamAV cannot be
     reached, finished downloads wait instead of going in unscanned. System &rarr;
     Status shows whether it answers.</div>`
  +`</details>`
  +`<details class="adv"><summary>Advanced: 1G1R fan-translation &amp; language rules</summary>`
  +sel('translation_policy','Fan translations in 1G1R sets',
     [['exclude','Exclude — published dumps only'],
      ['fill','Fill gaps — use a translation only when no preferred-region dump exists'],
      ['prefer','Prefer — take a translation over the region winner when one exists'],
      ['keep_both','Keep both — original plus the translation in a Translations subfolder']],
     SETTINGS.translation_policy||'exclude',
     'What Collections does with a fan translation in a language you selected '
     +'below. The Digimon-only-in-Japan case: "Fill" downloads the translation '
     +'instead of leaving the game Japanese-only; "Keep both" files it under '
     +'Translations/ so your library shows it as a variant.')
  +`<div class="field"><label>Fan-translation languages</label>
     <input type="text" data-k="translation_langs" data-list="1"
       value="${esc((SETTINGS.translation_langs||['en']).join(', '))}">
     <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
       Comma-separated codes, e.g. <code>de, en</code>. Matches scene markers
       like <code>[T-De]</code> / <code>[T+Eng]</code>; an unmarked
       <code>(Translation)</code> counts as English.</div></div>`
  +`<div class="field"><label>Preferred languages (1G1R filter)</label>
     <input type="text" data-k="preferred_languages" data-list="1"
       placeholder="Optional, e.g. French, English"
       value="${esc((SETTINGS.preferred_languages||[]).join(', '))}">
     <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
       Optional ordered languages (e.g. <code>French, English</code> or <code>fr, en</code>).
       When set, Collections picks by language priority first then region, omits games
       with no eligible language/translation, and lists unknown-language titles separately.</div></div>`
  +sel('region_mode','Region list in 1G1R sets',
     [['prefer','Prefer selected regions — keep a title even when no dump matches'],
      ['strict','Only selected regions — omit a title when no dump matches']],
     SETTINGS.region_mode||'prefer',
     '"Prefer" is the historical fallback: a game with only Japan dumps stays '
     +'in the set rather than being lost. "Strict" treats the region list as '
     +'an allowlist — the plan counts every title omitted for having no dump '
     +'in your regions.')
  +`</details>`,
  ()=>{
    // XCI compression usually fails its round-trip; say so when it is ticked.
    const box=document.querySelector('[data-k="compress_switch_xci"]');
    if(!box) return;
    box.onchange=()=>{
      $('#s-xci-warn').style.display=box.checked?'':'none';
      if(box.checked) toast(XCI_WARNING);
    };
  });

// Switch package tools on the Switch page: per-file actions and the job list
// (switch_nsz for NSZ and the nsz tool, switch_pack for XCI/XCZ/NSP/NSZ work).
const nszButtons=(platform,file)=>{
  const ext=(String(file).match(/\.[^.\/]+$/)||[''])[0].toLowerCase();
  const b=(endpoint,action,label,to='')=>` <button class="btn small nsz-run" data-endpoint="${endpoint}" data-platform="${esc(platform)}" data-file="${esc(file)}" data-action="${action}" data-to="${to}">${label}</button>`;
  const out=[];
  if(ext==='.nsz')out.push(b('package','convert','Convert to NSP','nsp'));
  if(ext==='.nsp'||ext==='.nsz')out.push(b('package','convert','Make XCI (your keys)','xci'));
  if(ext==='.xci')out.push(b('package','convert','Convert to NSP','nsp'));
  if(ext==='.xcz')out.push(b('package','convert','Convert to XCI','xci'),b('package','convert','Convert to NSP','nsp'),b('package','convert','Convert to NSZ','nsz'));
  if(ext==='.xci'||ext==='.xcz')out.push(b('package','firmware','Extract firmware'));
  if(ext==='.nsp'||ext==='.xci')out.push(b('nsz','compress','Compress (nsz tool)'));
  if(['.nsp','.nsz','.xci','.xcz'].includes(ext))out.push(b('package','verify','Verify'),b('package','split','Split for FAT32'));
  return out.join('');
};
const mergeButton=row=>{
  const files=(row.files||[]).filter(f=>/\.(nsp|nsz|xci|xcz)$/i.test(f));
  if(files.length<2)return '';
  const name=String(row.name||row.game||'Merged').replace(/[\\/:*?"<>|\u0000-\u001f]/g,'').replace(/^\.+/,'').trim()+' (merged)';
  return `<p><button class="btn small pkg-merge" data-platform="${esc(row.platform)}" data-files="${esc(JSON.stringify(files))}" data-name="${esc(name)}" data-to="nsp">Merge base, updates and DLC into one NSP</button> <button class="btn small pkg-merge" data-platform="${esc(row.platform)}" data-files="${esc(JSON.stringify(files))}" data-name="${esc(name)}" data-to="xci">Merge into one XCI (your keys)</button></p>`;
};
const nszTools=async(current)=>{
  let data;
  try{data=await j('/api/v1/switch/nsz');}catch(error){if(current()&&$('#nsz-tools'))$('#nsz-tools').innerHTML=`<h2>Switch package tools</h2><p role="alert">${esc(error.message||'Switch package tools unavailable')}</p>`;return;}
  const box=$('#nsz-tools');
  if(!current()||!box)return;
  const eng=data.engine||{},keys=data.keys||{};
  const jobs=(data.jobs||[]).map(job=>{const r=job.result||{};
    const pct=job.total?Math.floor(100*job.done/job.total)+'%':'';
    const state=job.state==='finished'?esc(r.status||'')+(r.error?': '+esc(r.error):'')+(r.note?' · '+esc(r.note):''):esc(job.state)+' '+pct;
    return `<li><strong>${esc(job.action)}</strong> ${esc(String(job.source).split(/[\\/]/).pop())} · ${state}</li>`;}).join('');
  box.innerHTML=`<h2>Switch package tools</h2>
    <p>Convert XCI to NSP, XCZ to XCI, NSP or NSZ, merge a game with its updates and DLC, split for FAT32 and extract a card's firmware without keys. Making an XCI from an NSP or NSZ, and marking XCI content as downloaded for installers, uses the keys file set under Settings. New files go beside the source, which is never changed or removed.</p>
    <p>Built-in NSZ/XCZ decompressor: <strong>${eng.available?'ready':'unavailable'}</strong>${eng.available?` (zstd: ${esc(eng.zstd)}, AES: ${esc(eng.aes)})`:' · missing '+esc((eng.missing||[]).join('; '))}. It needs no keys and checks every rebuilt NCA against its ID before keeping the NSP. The NSZ is never changed or removed.</p>
    <p>nsz tool (compress, XCZ): <strong>${data.nsz_tool?'installed':'not installed'}</strong> · keys file: <strong>${keys.configured?(keys.readable&&keys.has_header_key?'ready':esc(keys.error||'not usable')):'not set'}</strong></p>
    ${jobs?`<ul>${jobs}</ul>`:'<p class="muted">No jobs yet. Use the buttons beside each inventory file.</p>'}`;
  if((data.jobs||[]).some(job=>job.state!=='finished'))setTimeout(()=>{if(current())nszTools(current);},3000);
};

RENDER.switch=async()=>{
  const version=pageVersion;
  const alive=()=>activePage==='switch'&&pageVersion===version;
  let generation=0;
  const load=async(refresh=false)=>{
    const request=++generation;
    const current=()=>alive()&&request===generation;
    $('#page').innerHTML='<p class="muted">Reading Switch inventory…</p>';
    try{
      const data=await j('/api/v1/switch/updates'+(refresh?'?refresh=1':''));
      if(!current())return;
      const summary=data.summary||{};
      $('#page').innerHTML=`<div class="card"><h2>Switch Updates &amp; DLC <span class="badge">${Number(summary.games_with_gaps)||0} games with gaps</span></h2>
        <p>Read-only filename inventory. No downloads, imports or file changes. Version tags can be absent or inaccurate. TitleDB regional DLC metadata is incomplete; no missing entry means no known gap, never a complete collection.</p>
        <button class="btn" id="switch-refresh">Refresh inventory</button>
        <p>${Number(summary.games)||0} applications · ${Number(summary.update_gaps)||0} update gaps · ${Number(summary.dlc_gaps)||0} known DLC gaps · ${Number(summary.unknown_to_titledb)||0} unknown versions</p>
        ${summary.scan_complete?'':'<p role="status">Scan incomplete: results may omit files.</p>'}
        ${Object.entries(data.scans||{}).map(([slug,v])=>(v.warnings||[]).map(w=>`<p role="status">${esc(slug)}: ${esc(w)}</p>`).join('')).join('')}
        ${(data.items||[]).length?'':'<p>No tagged Switch dumps found. Supported files: NSP, NSZ, XCI, XCZ, NUP. A single [16-digit title ID] identifies each file; [v65536] supplies a version. Metadata downloads start only after a tagged file is found.</p>'}
        <div id="switch-rows">${(data.items||[]).map(row=>`<article class="card"><h3>${esc(row.name||row.game)} <small>${esc(row.platform)}</small></h3>
          <code>${esc(row.base_tid)}</code><p>Update: <strong>${esc(row.update)}</strong> · installed ${esc(row.installed_version??'unknown')} / latest ${esc(row.latest_version??'unknown')}${row.base_present?'':' · base file missing'}</p>
          <p>${Number(row.dlc_installed)||0} installed DLC IDs · ${row.dlc_total===null?'catalogue coverage unknown':esc(row.dlc_total)+' known regional IDs'}${row.catalog_region?' ('+esc(row.catalog_region)+')':''}</p>
          ${[...(row.dlc_missing||[]).map(d=>({...d,ignored:false})),...(row.dlc_ignored||[]).map(d=>({...d,ignored:true}))].map(d=>`<p>${esc(d.name||d.tid)} <code>${esc(d.tid)}</code> <button class="btn small switch-ignore" data-tid="${esc(d.tid)}" data-ignore="${d.ignored?'false':'true'}">${d.ignored?'Resume tracking':'Ignore this DLC'}</button></p>`).join('')}
          <details><summary>Inventory files</summary><ul>${row.files.map(f=>`<li>${esc(f)}${nszButtons(row.platform,f)}</li>`).join('')}</ul>${mergeButton(row)}</details></article>`).join('')}</div></div>
        <div class="card" id="nsz-tools"><h2>Switch package tools</h2><p class="muted">Loading…</p></div>`;
      $('#switch-refresh').onclick=()=>load(true);
      document.querySelectorAll('.nsz-run').forEach(button=>button.onclick=async()=>{
        button.disabled=true;
        try{
          const d=button.dataset,payload={platform:d.platform,file:d.file,action:d.action};
          if(d.to)payload.to=d.to;
          await j(d.endpoint==='package'?'/api/v1/switch/package/run':'/api/v1/switch/nsz/convert',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(payload)});
          toast('Queued: '+d.file);
          if(current())nszTools(current);
        }catch(error){if(current()){button.disabled=false;toast(error.message||'Could not queue that file');}}
      });
      document.querySelectorAll('.pkg-merge').forEach(button=>button.onclick=async()=>{
        button.disabled=true;
        try{
          const d=button.dataset;
          await j('/api/v1/switch/package/run',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({action:'merge',platform:d.platform,files:JSON.parse(d.files),name:d.name,to:d.to})});
          toast('Queued: '+d.name);
          if(current())nszTools(current);
        }catch(error){if(current()){button.disabled=false;toast(error.message||'Could not queue the merge');}}
      });
      nszTools(current);
      document.querySelectorAll('.switch-ignore').forEach(button=>button.onclick=async()=>{
        button.disabled=true;
        try{
          await j('/api/v1/switch/ignore',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({tid:button.dataset.tid,ignored:button.dataset.ignore==='true'})});
          if(current())load();
        }catch(error){if(current()){button.disabled=false;toast(error.message||'Could not save preference');}}
      });
    }catch(error){if(current())$('#page').innerHTML=`<p role="alert">${esc(error.message||'Switch report unavailable')}</p>`;}
  };
  await load();
};

RENDER.profiles=async()=>{
  const version=pageVersion;
  const alive=()=>activePage==='profiles'&&pageVersion===version;
  const plats=await j('/api/platforms').catch(()=>[]);
  if(!alive())return;
  plats.sort((a,b)=>a.name.localeCompare(b.name));

  SETTINGS.platform_profiles=SETTINGS.platform_profiles||{};
  let currentPlat=RENDER._current_profile_platform||'';

  const renderProfileForm=()=>{
    if(!alive())return;
    const isGlobal=!currentPlat;
    const platInfo=isGlobal?null:(plats.find(p=>p.slug===currentPlat)||{name:currentPlat,slug:currentPlat});
    const overrides=isGlobal?null:(SETTINGS.platform_profiles[currentPlat]||null);
    const hasOverride=!isGlobal&&overrides!==null;

    const getVal=(k,defVal)=>{
      if(!isGlobal&&overrides&&overrides[k]!==undefined&&overrides[k]!==null&&overrides[k]!==''){
        return overrides[k];
      }
      if(SETTINGS[k]!==undefined&&SETTINGS[k]!==null){
        return SETTINGS[k];
      }
      return defVal;
    };

    const minSize=getVal('min_size_mb',0);
    const rawGlobalMax=(SETTINGS.max_size_mb&&Number(SETTINGS.max_size_mb)!==8192)?Number(SETTINGS.max_size_mb):0;
    const rawPlatMax=(!isGlobal&&overrides&&overrides.max_size_mb&&Number(overrides.max_size_mb)!==8192)?Number(overrides.max_size_mb):0;
    const maxSize=isGlobal
      ?rawGlobalMax
      :(rawPlatMax||(platInfo?(rawGlobalMax>0?Math.min(platInfo.max_size_mb,rawGlobalMax):platInfo.max_size_mb):rawGlobalMax));
    const minSeeders=getVal('min_seeders',1);
    const protocol=(!isGlobal&&!(overrides||{}).preferred_protocol)?'':getVal('preferred_protocol','auto');
    const usenetMinAge=getVal('usenet_minimum_age_minutes',0);
    const usenetRetention=getVal('usenet_retention_days',0);
    const sizePref=getVal('size_preference','auto');
    const sizeWeight=getVal('size_weight',0);
    const regions=getVal('preferred_regions',['USA','World','Europe','Japan']);
    const regionScores=getVal('region_scores',{});
    const regionScoreLines=Object.entries(regionScores||{})
      .map(([reg,sc])=>`${reg} = ${sc}`).join('\n');

    const video=getVal('video_standard','none')||'none';
    const strict=getVal('video_standard_strict',false);
    const formatValue=isGlobal?Object.entries(SETTINGS.preferred_formats||{}).map(([k,v])=>k+' = '+v.join(', ')).join('\n'):((overrides&&overrides.preferred_formats)||(SETTINGS.preferred_formats||{})[currentPlat]||[]).join(', ');
    const preferredTerms=getVal('preferred_terms',[]);
    const preferredTermLines=(preferredTerms||[]).map(t=>{
      if(Array.isArray(t)&&t.length===2)return `${t[0]} = ${t[1]}`;
      if(t&&typeof t==='object')return `${t.term||''} = ${t.score||0}`;
      return `${t} = 25`;
    }).join('\n');

    const excludedTerms=(getVal('excluded_terms',[])||[]).join(', ');
    const requiredTerms=(getVal('required_terms',[])||[]).join(', ');
    const allowBeta=getVal('allow_beta',false);
    const allowHacks=getVal('allow_rom_hacks',false);

    const platOptions=[
      `<option value=""${isGlobal?' selected':''}>Global (Default for all systems)</option>`,
      ...plats.map(p=>{
        const marked=(SETTINGS.platform_profiles&&SETTINGS.platform_profiles[p.slug])?' ★':'';
        return `<option value="${esc(p.slug)}"${p.slug===currentPlat?' selected':''}>${esc(p.name)} (${esc(p.slug)})${marked}</option>`;
      })
    ].join('');

    $('#page').innerHTML=`<div class="card">
      <div class="row" style="margin-bottom:12px;display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px">
        <div>
          <h3 style="margin:0">Release Profiles</h3>
          <p class="help" style="margin:4px 0 0">
            Fine-grained release selection policy, sizing thresholds, and scoring rules.
            Configure global defaults or customize rules per gaming system.
          </p>
        </div>
      </div>

      <div class="field" style="margin-bottom:16px;background:var(--subtle,rgba(255,255,255,0.03));padding:12px;border-radius:6px;border:1px solid var(--border,#333)">
        <label style="font-weight:600;margin-bottom:6px">Target System</label>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
          <select id="prof-sys-sel" style="max-width:320px;padding:6px 10px;border-radius:4px;background:var(--bg);color:var(--fg);border:1px solid var(--border,#555)">
            ${platOptions}
          </select>
          ${!isGlobal?(hasOverride
            ?`<span class="pill" style="background:var(--accent,#3a6);color:#fff">Custom Override</span>
               <button class="btn secondary" id="prof-revert-btn" style="margin-left:auto">Revert to Global</button>`
            :`<span class="pill" style="color:var(--dim)">Inheriting from Global</span>`)
            :`<span class="pill" style="color:var(--dim)">Base Policy</span>`}
        </div>
      </div>

      <div class="row" style="display:flex;gap:16px;flex-wrap:wrap">
        <div style="flex:2;min-width:260px">
          <div class="field">
            <label>Preferred Regions</label>
            <input type="text" id="prof-regions" value="${esc(regions.join(', '))}" placeholder="USA, World, Europe, Japan">
            <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
              Comma-separated list of regions in preferred order.
            </div>
          </div>
        </div>
        <div style="flex:1;min-width:200px">
          <div class="field">
            <label>Minimum Seeders</label>
            <input type="number" id="prof-min-seeders" value="${esc(minSeeders)}" placeholder="1">
            <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
              Required seeders on public torrent trackers.
            </div>
          </div>
        </div>
      </div>

      <details class="adv"><summary>Advanced: Size limits, Usenet retention, video standard &amp; custom scoring rules</summary>
      <div class="row" style="display:flex;gap:16px;flex-wrap:wrap;margin-top:8px">
        <div style="flex:1;min-width:260px">
          <div class="field">
            <label>Minimum Size (MB)</label>
            <input type="number" step="any" id="prof-min-size" value="${esc(minSize)}" placeholder="0 (disabled)">
            <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
              Refuses releases smaller than this (avoids bad dumps, miscategorized files, or tiny updates).
            </div>
          </div>
        </div>
        <div style="flex:1;min-width:260px">
          <div class="field">
            <label>Maximum Size (MB)</label>
            <input type="number" step="any" id="prof-max-size" value="${esc(maxSize)}" placeholder="Platform default">
            <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
              Ceiling for releases of this system. Files larger than this are refused.
            </div>
          </div>
        </div>
        <div style="flex:1;min-width:260px">
          <div class="field">
            <label for="prof-protocol">Download protocol preference</label>
            <select id="prof-protocol">
              ${isGlobal?'':'<option value=""'+(protocol===''?' selected':'')+'>Use global setting</option>'}
              <option value="auto"${protocol==='auto'?' selected':''}>Rank by score</option>
              <option value="usenet"${protocol==='usenet'?' selected':''}>Prefer Usenet</option>
              <option value="torrent"${protocol==='torrent'?' selected':''}>Prefer torrents</option>
            </select>
            <small>Use the other protocol when no preferred release qualifies.</small>
          </div>
          <div class="field">
            <label>Usenet Minimum Age (minutes)</label>
            <input type="number" min="0" id="prof-usenet-min-age" value="${esc(usenetMinAge)}" placeholder="0">
            <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
              Skip posts younger than this, so they can reach your news server first. 0 is off.
            </div>
          </div>
          <div class="field">
            <label>Usenet Retention (days)</label>
            <input type="number" min="0" id="prof-usenet-retention" value="${esc(usenetRetention)}" placeholder="0">
            <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
              Skip posts older than your news server keeps. 0 is off.
            </div>
          </div>
        </div>
      </div>

      <div class="row" style="display:flex;gap:16px;flex-wrap:wrap;margin-top:8px">
        <div style="flex:1;min-width:260px">
          <div class="field">
            <label>Size Preference (Tie-Breaker)</label>
            <select id="prof-size-pref" style="width:100%;padding:6px 10px;border-radius:4px;background:var(--bg);color:var(--fg);border:1px solid var(--border,#555)">
              <option value="auto"${sizePref==='auto'?' selected':''}>Auto (Cartridge = smaller, Disc = larger)</option>
              <option value="smaller"${sizePref==='smaller'?' selected':''}>Prefer Smaller Dumps</option>
              <option value="larger"${sizePref==='larger'?' selected':''}>Prefer Larger Dumps</option>
              <option value="none"${sizePref==='none'?' selected':''}>None (Neutral, no size tie-breaker)</option>
            </select>
          </div>
        </div>
        <div style="flex:1;min-width:260px">
          <div class="field">
            <label>Size Scoring Bonus (Points)</label>
            <input type="number" id="prof-size-weight" value="${esc(sizeWeight)}" placeholder="0 (tie-break only)">
            <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
              Points awarded in release scoring based on size preference (0 for tie-break only).
            </div>
          </div>
        </div>
      </div>

      <div class="field"><label for="prof-video">Video standard</label>
        <select id="prof-video">${[['none','No preference'],['ntsc','NTSC'],['pal','PAL']].map(([v,n])=>`<option value="${v}"${video===v?' selected':''}>${n}</option>`).join('')}</select>
        <label class="check"><input type="checkbox" id="prof-video-strict"${strict?' checked':''}>Refuse a known opposing video standard</label>
        <small>Explicit video tags or bracketed region tags only; unknown and mixed-region releases stay eligible.</small>
      </div>
      <div class="field"><label for="prof-formats">Preferred formats (best first)</label>
        <textarea id="prof-formats" rows="3" placeholder="${isGlobal?'psx = chd, cue, bin':'chd, cue, bin'}">${esc(formatValue)}</textarea>
        <small>${isGlobal?'One platform slug = comma-separated extensions per line.':'Comma-separated extensions. Empty disables format preference for this platform.'} Only the final filename extension or selected torrent member counts.</small>
      </div>

      <div class="field" style="margin-top:12px">
        <label>Custom Region Scores</label>
        <textarea id="prof-region-scores" rows="3" style="width:100%;resize:vertical;font:12px/1.5 ui-monospace,Menlo,monospace" placeholder="japan = 100&#10;usa = 40&#10;europe = 20">${esc(regionScoreLines)}</textarea>
        <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
          Customize scoring for regions (one per line: <code>region = score</code>) instead of just default "best first" order. Negative values penalize.
        </div>
      </div>

      <div class="field" style="margin-top:12px">
        <label>Preferred Terms</label>
        <textarea id="prof-preferred-terms" rows="3" style="width:100%;resize:vertical;font:12px/1.5 ui-monospace,Menlo,monospace" placeholder="[!] = 50&#10;/(Rev \\d)/ = 25">${esc(preferredTermLines)}</textarea>
        <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
          Keywords or regex patterns that add points (one per line: <code>term = score</code>).
        </div>
      </div>

      <div class="field" style="margin-top:12px">
        <label>Excluded Terms</label>
        <input type="text" id="prof-excluded-terms" value="${esc(excludedTerms)}" placeholder="proto, beta, demo">
        <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
          Comma-separated terms that disqualify a release immediately.
        </div>
      </div>

      <div class="field" style="margin-top:12px">
        <label>Required Terms</label>
        <input type="text" id="prof-required-terms" value="${esc(requiredTerms)}" placeholder="verified">
        <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
          Comma-separated terms that must be present in the title.
        </div>
      </div>

      <div style="margin:16px 0">
        <label class="check"><input type="checkbox" id="prof-allow-beta"${allowBeta?' checked':''}><span>Accept betas and prototypes</span></label>
        <label class="check" style="margin-left:16px"><input type="checkbox" id="prof-allow-hacks"${allowHacks?' checked':''}><span>Accept ROM hacks</span></label>
      </div>
      </details>

      <div style="margin-top:16px">
        <button class="btn" id="prof-save-btn">Save Profile</button>
      </div>
    </div>`;

    $('#prof-sys-sel').onchange=(e)=>{
      RENDER._current_profile_platform=e.target.value;
      currentPlat=e.target.value;
      renderProfileForm();
    };

    if($('#prof-revert-btn')){
      $('#prof-revert-btn').onclick=async()=>{
        if(!confirm(`Revert ${platInfo.name} to global release profile defaults?`))return;
        delete SETTINGS.platform_profiles[currentPlat];
        const patch={platform_profiles:SETTINGS.platform_profiles};
        SETTINGS=await j('/api/v1/config',{
          method:'PUT',
          headers:{'content-type':'application/json'},
          body:JSON.stringify(patch)
        });
        if(!alive())return;
        toast(`Reverted ${platInfo.name} to global defaults`);
        renderProfileForm();
      };
    }

    let maxSizeDirty=false;
    const maxSizeEl=$('#prof-max-size');
    if(maxSizeEl){
      maxSizeEl.oninput=()=>{maxSizeDirty=true;};
    }

    $('#prof-save-btn').onclick=async()=>{
      const minSz=Number($('#prof-min-size').value)||0;
      const inputMaxSz=Number($('#prof-max-size').value)||0;
      const maxSz=(!isGlobal&&!maxSizeDirty&&!rawPlatMax)?0:inputMaxSz;
      const seeders=Number($('#prof-min-seeders').value)||1;
      const usenetAge=Math.max(0,Math.floor(Number($('#prof-usenet-min-age').value)||0));
      const usenetKeep=Math.max(0,Math.floor(Number($('#prof-usenet-retention').value)||0));
      const sPref=$('#prof-size-pref').value;
      const sWeight=Number($('#prof-size-weight').value)||0;
      const regList=$('#prof-regions').value.split(',').map(s=>s.trim()).filter(Boolean);

      const regScores={};
      ($('#prof-region-scores').value||'').split('\n').forEach(line=>{
        const [r,sc]=line.split('=').map(s=>(s||'').trim());
        if(r&&sc&&!isNaN(Number(sc))){
          regScores[r.toLowerCase()]=Number(sc);
        }
      });

      const prefTerms=[];
      ($('#prof-preferred-terms').value||'').split('\n').forEach(line=>{
        const [t,sc]=line.split('=').map(s=>(s||'').trim());
        if(t){
          prefTerms.push({term:t,score:!isNaN(Number(sc))?Number(sc):25});
        }
      });

      const exclTerms=$('#prof-excluded-terms').value.split(',').map(s=>s.trim()).filter(Boolean);
      const reqTerms=$('#prof-required-terms').value.split(',').map(s=>s.trim()).filter(Boolean);
      const beta=$('#prof-allow-beta').checked;
      const hacks=$('#prof-allow-hacks').checked;

      const videoStandard=$('#prof-video').value;
      const videoStrict=$('#prof-video-strict').checked;
      const parseFormats=value=>[...new Set(value.split(',').map(x=>x.trim().toLowerCase().replace(/^\./,'')).filter(x=>/^[a-z0-9]{1,8}$/.test(x)))].slice(0,32);
      const formats=isGlobal?{}:parseFormats($('#prof-formats').value);
      if(isGlobal)$('#prof-formats').value.split('\n').forEach(line=>{const [slug,value]=line.split('=');if(slug&&/^[a-z0-9][a-z0-9-]{0,63}$/.test(slug.trim()))formats[slug.trim()]=parseFormats(value||'');});
      const patch={};
      if(isGlobal){
        patch.video_standard=videoStandard;
        patch.video_standard_strict=videoStrict;
        patch.preferred_formats=formats;
        patch.min_size_mb=minSz;
        patch.max_size_mb=maxSz;
        patch.min_seeders=seeders;
        patch.preferred_protocol=$('#prof-protocol').value;
        patch.usenet_minimum_age_minutes=usenetAge;
        patch.usenet_retention_days=usenetKeep;
        patch.size_preference=sPref;
        patch.size_weight=sWeight;
        patch.preferred_regions=regList;
        patch.region_scores=regScores;
        patch.preferred_terms=prefTerms;
        patch.excluded_terms=exclTerms;
        patch.required_terms=reqTerms;
        patch.allow_beta=beta;
        patch.allow_rom_hacks=hacks;
      } else {
        SETTINGS.platform_profiles=SETTINGS.platform_profiles||{};
        SETTINGS.platform_profiles[currentPlat]={
          video_standard:videoStandard,
          video_standard_strict:videoStrict,
          preferred_formats:formats,
          min_size_mb:minSz,
          max_size_mb:maxSz,
          min_seeders:seeders,
          preferred_protocol:$('#prof-protocol').value,
          usenet_minimum_age_minutes:usenetAge,
          usenet_retention_days:usenetKeep,
          size_preference:sPref,
          size_weight:sWeight,
          preferred_regions:regList,
          region_scores:regScores,
          preferred_terms:prefTerms,
          excluded_terms:exclTerms,
          required_terms:reqTerms,
          allow_beta:beta,
          allow_rom_hacks:hacks,
        };
        patch.platform_profiles=SETTINGS.platform_profiles;
      }

      SETTINGS=await j('/api/v1/config',{
        method:'PUT',
        headers:{'content-type':'application/json'},
        body:JSON.stringify(patch)
      });
      if(!alive())return;
      toast(`Saved ${isGlobal?'global':platInfo.name} release profile`);
      renderProfileForm();
    };
  };

  renderProfileForm();
};

RENDER.clients=async()=>{
  const opVer=pageVersion;
  const isCurrentClients=()=>activePage==='clients'&&pageVersion===opVer;
  const [d,br,mdm]=await Promise.all([
    j('/api/v1/downloadclient'),
    j('/api/v1/downloadclient/browser').catch(()=>null),
    j('/api/v1/downloadclient/mdm').catch(()=>null),
  ]);
  if(!isCurrentClients()) return;
  const state=c=>!c.configured?'<span class="dot"></span>not configured'
    :c.ok?'<span class="dot up"></span>connected'
    :'<span class="dot down"></span>unreachable';
  const gaps=['torrent','usenet'].filter(p=>
    !d.items.some(c=>c.protocol===p&&c.configured));
  const mdmNote=mdm?`<div class="panel-note" style="margin:8px 0 12px">
    <b>Standalone engines (no external *arr client needed):</b>
    <b>Standalone Usenet (NNTP)</b> runs built-in over TLS/NNTP.
    <b>Standalone BitTorrent &amp; Multi-Connection HTTP</b> integrate with
    <a href="https://github.com/anefzaoui/misterdownloadmanager" target="_blank" rel="noopener">Mister Download Manager</a>
    (<code>anefzaoui/misterdownloadmanager</code>):
    ${mdm.available
      ?`<span style="color:var(--ok)">ready (${esc(mdm.version||mdm.cli_path||'installed')}).</span>`
      :mdm.installable
        ?`<span style="color:var(--warn)">${esc(mdm.reason)}</span>
           <div style="margin-top:6px"><button class="btn ghost" id="mdm-install">Install MDM (${esc(mdm.release_tag||'v0.5.2')})</button>
           <span class="help" id="mdm-install-msg" style="margin-left:8px"></span></div>`
        :`<span style="color:var(--warn)">${esc(mdm.reason)}</span>`}
    ${mdm.plugin&&mdm.plugin.configured
      ?`<div style="margin-top:6px">Both MDM clients take their settings from the
         <a href="#hub">${esc(mdm.plugin.label)}</a> plugin (${esc(mdm.plugin.mode)} mode${
         mdm.plugin.remote_url?', '+esc(mdm.plugin.remote_url):''}). Saving an MDM client
         here updates the plugin too.</div>`
      :mdm.plugin&&mdm.plugin.plugin_enabled
        ?`<div style="margin-top:6px">Set a mode on the
           <a href="#hub">${esc(mdm.plugin.label)}</a> plugin to manage both MDM
           clients in one place.</div>`
        :''}
  </div>`:'';
  $('#page').innerHTML=`<div class="card">
    <div class="row" style="margin-bottom:12px">
      <h3 style="margin:0">Download Clients</h3>
      <button class="btn ghost" id="c-quick-builtin" style="margin-left:auto">1-Click Enable Direct HTTP &amp; ROM Hub</button>
      <button class="btn sp" id="c-add">Add</button>
    </div>
    <p class="help">Connect a download client or enable the built-in Direct HTTP &amp; ROM Hub engines in one click.</p>
    ${gaps.length?`<p class="help" style="color:var(--warn)">
      No client configured for: <b>${gaps.join(', ')}</b>.
      Those results will be found and then refused.</p>`:''}
    ${d.items.length?`<table><thead><tr><th>Client</th><th>Protocol</th><th>Address / Save Path</th>
      <th>Category</th><th>Status</th><th></th></tr></thead><tbody>
      ${d.items.map((c,i)=>`<tr><td>${esc(c.name)}
        ${c.detail?`<div class="help" style="margin:2px 0 0">${esc(c.detail)}</div>`:''}</td>
        <td><span class="pill">${esc(c.protocol)}</span></td>
        <td style="color:var(--dim)">${esc(c.url||c.save_path||'—')}</td>
        <td>${esc(c.category||'—')}</td>
        <td>${state(c)}</td>
        <td><div class="rowact"><button data-edit="${i}">Edit</button></div></td>
        </tr>`).join('')}</tbody></table>`
    :'<div class="empty">No download clients yet. Use 1-Click Enable above or Add one to start grabbing.</div>'}
    <p class="help" style="margin-top:10px">Prefer to keep things lightweight? If a full ROMarr server feels like a bit much, you’re always welcome to use our <a href="https://github.com/BlizzHacker/romarr-qbittorrent-plugin" target="_blank" rel="noopener noreferrer">standalone qBittorrent plugin ↗</a> directly inside qBittorrent — no ROMarr server required.</p>
    <details class="adv"><summary>Advanced: Standalone engines (MDM / Usenet) &amp; Headless Browser details</summary>
    ${mdmNote}
    ${br?`<p class="help">ROM sites are fetched over plain HTTP by the
      <b>Direct HTTP</b> client. A handful put the file behind a form the
      site's own page submits &mdash; those need the <b>Headless Browser</b>
      client, which loads the real page and clicks the real control.
      ${br.available
        ?`<span style="color:var(--ok)">Browser mode is available (${esc(br.reason)}, ${esc(br.where)}).</span>`
        :`<span style="color:var(--warn)">Browser mode is not configured:
           ${esc(br.reason)}.</span> Direct downloads are unaffected.`}
      A site that can only be downloaded from by answering a CAPTCHA or a
      bot-detection challenge is reported as unavailable rather than worked
      around.</p>`:''}
    </details>
  </div>`;
  $('#c-add').onclick=()=>addItem('downloadclient');
  const quickBtn=$('#c-quick-builtin');
  if(quickBtn) quickBtn.onclick=async()=>{
    quickBtn.disabled=true; quickBtn.textContent='Enabling…';
    const base=(SETTINGS&&SETTINGS.library_path)||'/downloads';
    const cfgAll=await j('/api/v1/config').catch(()=>({}));
    const existingList=Array.isArray(cfgAll.download_clients)?cfgAll.download_clients:[];
    const ensureOne=async(type,name)=>{
      const found=existingList.find(x=>x&&String(x.type||'').toLowerCase()===type);
      if(found){
        if(found.enable!==false) return {already:true};
        return j('/api/v1/downloadclient',{method:'POST',headers:{'content-type':'application/json'},
          body:JSON.stringify({...found,enable:true})}).catch(e=>({error:e.message||'Request failed'}));
      }
      return j('/api/v1/downloadclient',{method:'POST',headers:{'content-type':'application/json'},
        body:JSON.stringify({type,name,enable:true,save_path:base})}).catch(e=>({error:e.message||'Request failed'}));
    };
    const r1=await ensureOne('direct','Direct HTTP');
    const r2=await ensureOne('hub','ROM Hub');
    const isDup=r=>r&&(r.already||(r.error&&/already set up/i.test(String(r.error))));
    const okNames=[!r1.error&&!isDup(r1)?'Direct HTTP':null,!r2.error&&!isDup(r2)?'ROM Hub':null].filter(Boolean);
    const already=[isDup(r1)?'Direct HTTP':null,isDup(r2)?'ROM Hub':null].filter(Boolean);
    const errs=[r1.error&&!isDup(r1)?('Direct HTTP: '+r1.error):null,r2.error&&!isDup(r2)?('ROM Hub: '+r2.error):null].filter(Boolean);
    if(okNames.length&&!errs.length) toast('Enabled '+okNames.join(' & ')+(already.length?' ('+already.join(' & ')+' already enabled)':''));
    else if(already.length&&!errs.length) toast(already.join(' & ')+' already enabled');
    else if(okNames.length) toast('Enabled '+okNames.join(', ')+'; failed: '+errs.join('; '));
    else toast('Could not enable built-in clients: '+errs.join('; '));
    if(isCurrentClients()) RENDER.clients();
  };
  const installBtn=$('#mdm-install');
  if(installBtn){
    let mdmBusy=false;
    installBtn.onclick=async()=>{
      if(mdmBusy) return;
      mdmBusy=true;
      installBtn.disabled=true;
      const msg=$('#mdm-install-msg');
      if(msg) msg.textContent='Downloading and verifying SHA-256…';
      try{
        const res=await j('/api/v1/downloadclient/mdm/install',{
          method:'POST',headers:{'content-type':'application/json'},body:'{}'});
        if(!isCurrentClients()) return;
        if(res.ok){
          toast('Installed '+ (res.version||'MDM'));
          RENDER.clients();
          return;
        }
        if(msg) msg.textContent=res.error||'Install failed';
      }catch(e){
        if(isCurrentClients()&&msg) msg.textContent=e.message||'Install failed';
      }
      mdmBusy=false;
      if(isCurrentClients()) installBtn.disabled=false;
    };
  }
  document.querySelectorAll('[data-edit]').forEach(b=>b.onclick=async()=>{
    const row=d.items[Number(b.dataset.edit)];
    // The table is a status view; the editor needs the stored configuration.
    const all=await j('/api/v1/config');
    const cfg=(all.download_clients||[]).find(x=>x.id===row.id);
    if(cfg) editItem('downloadclient', cfg);
    else toast('That client has no stored configuration to edit');
  });
};

/* Box art and metadata for a folder library (#542). The preview reads the
   disk only, so opening it costs no provider quota; Apply starts the run. */
async function scrapePost(body){
  const r=await fetch('/api/v1/library/scrape',{method:'POST',
    headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const d=await r.json().catch(()=>({}));
  if(!r.ok) throw new Error(d.error||('HTTP '+r.status));
  return d;
}
async function scrapePreview(id){
  const box=$('#l-scrape'); if(!box) return;
  box.innerHTML='<div class="card"><p class="help">Checking which games have no media&hellip;</p></div>';
  let d;
  try{ d=await scrapePost({library:id}); }
  catch(e){ box.innerHTML=`<div class="card"><p class="panel-note panel-warn">${esc(e.message)}</p></div>`; return; }
  const rows=(d.items||[]).slice(0,50).map(x=>`<tr><td>${esc(x.title)}</td>
    <td style="color:var(--dim)">${esc(x.system)}</td><td>${(x.missing||[]).map(k=>`<span class="pill">${esc(k)}</span>`).join(' ')}</td></tr>`).join('');
  box.innerHTML=`<div class="card"><h3>Scrape media: ${esc(d.library)}</h3>
    <p class="help">${esc(d.style_label)}${d.media_root?` &mdash; ${esc(d.media_root)}`:''}.
      ${d.missing} of ${d.games} games have no ${esc((d.kinds||[]).join(', '))}.
      Existing media and gamelist fields are never replaced.</p>
    ${d.can_identify?'':`<p class="panel-note panel-warn">No metadata provider can name games yet. Add one under Settings, Metadata.</p>`}
    ${rows?`<table><thead><tr><th>Game</th><th>System</th><th>Missing</th></tr></thead><tbody>${rows}</tbody></table>`:''}
    ${d.missing>50?`<p class="help">and ${d.missing-50} more.</p>`:''}
    ${d.missing&&d.can_identify?`<div class="row"><button class="btn sp" id="l-scrape-go">Scrape ${Math.min(d.missing,d.limit)} games</button>
      <span class="help" style="margin:0">One game at a time. A run stops when ScreenScraper says the daily quota is spent.</span></div>`:''}
    <div id="l-scrape-state"></div></div>`;
  const go=$('#l-scrape-go');
  if(go) go.onclick=async()=>{
    go.disabled=true;
    try{ await scrapePost({library:id,apply:true}); scrapeWatch(); }
    catch(e){ go.disabled=false; toast(e.message); }
  };
}
async function scrapeWatch(){
  const el=$('#l-scrape-state'); if(!el) return;
  const s=await j('/api/v1/library/scrape/status').catch(()=>({state:'idle'}));
  el.innerHTML=`<p class="help">${esc(s.state)}: ${s.done||0} of ${s.total||0} games asked,
    ${s.found||0} found, ${s.saved||0} images saved, ${s.gamelist_fields||0} gamelist fields filled.
    ${s.detail?esc(s.detail):''}</p>`;
  if(s.state==='running') setTimeout(scrapeWatch,2000);
}

RENDER.libraries=async()=>{
  const version=pageVersion;
  const d=await j('/api/v1/library');
  // A late answer must not paint Libraries over the page the user moved to.
  if(activePage!=='libraries'||pageVersion!==version) return;
  // Answering is not the same as usable. A RomM whose credentials had
  // expired answered its heartbeat and rejected every read, so this said
  // "connected" while nothing could be read out of it.
  const state=l=>!l.ok?'<span class="dot down"></span>unreachable'
    :l.readable===false?'<span class="dot down"></span>cannot read'
    :!l.path_exists?'<span class="dot warn"></span>path missing'
    :'<span class="dot up"></span>connected';
  // catches_rest is the server's answer (route_library): the default, or the
  // first library when none is marked. Reading is_default alone called that
  // first library unused while every import went to it.
  const catchAll=l=>l.catches_rest!==undefined?l.catches_rest:l.is_default;
  const rules=l=>(l.platforms&&l.platforms.length)
    ? l.platforms.map(p=>`<span class="pill">${esc(p)}</span>`).join(' ')
      +(catchAll(l)?' <span style="color:var(--dim)">+ unmatched platforms</span>':'')
    : (catchAll(l)?'<span style="color:var(--dim)">unmatched platforms</span>'
                   :'<span style="color:var(--warn)" title="Platforms without a rule go to the fallback library: the one marked Default, or the first listed when none is marked">nothing routes here &mdash; add platforms or tick Default</span>');
  const noDefault=d.items.length>1&&!d.items.some(l=>l.is_default);
  const unmounted=d.items.filter(l=>l.ok&&!l.path_exists);
  $('#page').innerHTML=`<div class="card">
    <div class="row" style="margin-bottom:12px">
      <h3 style="margin:0">Libraries</h3>
      <button class="btn sp" id="l-add" style="margin-left:auto">Add</button>
    </div>
    <p class="help">Where finished ROMs are filed. Add more than one to send
      some platforms elsewhere &mdash; a platform rule wins over the default,
      so &ldquo;N64 goes to Retrom&rdquo; is one row here rather than a second
      ROMarr. Each server needs its own path, as <b>ROMarr</b> sees it.</p>
    <p class="help">After an import, <b>ROMarr</b> asks the library it filed into
      to rescan: RomM rescans that platform, Retrom updates its whole library,
      and Jellyfin refreshes its configured library, or everything when none is
      set. Folder libraries are read straight from disk. Turn it off under Media Management &rarr;
      &ldquo;Tell your library server to rescan after an import&rdquo;.</p>
    ${noDefault?`<p class="help" style="color:var(--warn)">
      No library is marked default, so anything without a matching platform rule
      goes to the first one listed. Mark one to make that a decision.</p>`:''}
    ${unmounted.map(l=>`<p class="help" style="color:var(--warn)">
      <b>${esc(l.name)}</b> answers, but nothing can be imported into it yet.
      ${esc(l.path_hint||'')}</p>
      ${l.readable===false?`<p class="panel-note panel-warn">${esc(l.detail||'')}</p>`:''}`).join('')}
    ${d.items.length?`<table><thead><tr><th>Library</th><th>Type</th>
      <th>Address</th><th>Path</th><th>Platforms</th><th>Status</th><th></th></tr>
      </thead><tbody>
      ${d.items.map((l,i)=>`<tr><td>${esc(l.name)}
        ${l.is_default?'<span class="pill">default</span>':''}</td>
        <td><span class="pill">${esc(l.type)}</span></td>
        <td style="color:var(--dim)">${esc(l.url||'—')}</td>
        <td style="color:var(--dim)">${esc(l.path||'—')}</td>
        <td>${rules(l)}</td>
        <td>${state(l)}</td>
        <td><div class="rowact">${['folder','retrobat'].includes(String(l.type||'').toLowerCase())?`<button class="btn ghost" data-lscrape="${esc(l.id||'')}">Scrape media</button> `:''}<button class="btn ghost" data-lshell="${esc(l.url||'')}" data-lname="${esc(l.name||'')}">Open in Shell</button> <button data-ledit="${i}">Edit</button></div></td>
        </tr>`).join('')}</tbody></table>`
    :'<div class="empty">No library yet. Add one, or nothing can be imported.</div>'}
  </div><div id="l-scrape"></div>`;
  $('#l-add').onclick=()=>addItem('library');
  document.querySelectorAll('[data-lscrape]').forEach(b=>b.onclick=()=>scrapePreview(b.dataset.lscrape));
  document.querySelectorAll('[data-lshell]').forEach(b=>b.onclick=()=>{
    window._portalTargetUrl=b.dataset.lshell||'';
    window._portalTargetName=b.dataset.lname||'';
    go('portal');
  });
  document.querySelectorAll('[data-ledit]').forEach(b=>b.onclick=async()=>{
    const row=d.items[Number(b.dataset.ledit)];
    // The table is a status view; the editor needs the stored configuration.
    const all=await j('/api/v1/library/config');
    const cfg=(all.items||[]).find(x=>x.id===row.id);
    if(cfg) editItem('library', cfg);
    else toast('That library has no stored configuration to edit');
  });
};

RENDER.indexers=async()=>{
  const HYDRA_GUIDE='https://github.com/BlizzHacker/romarr/blob/main/docs/HYDRA.md';
  const version=typeof pageVersion==='number'?pageVersion:null;
  const d=await j('/api/v1/indexer');
  if(version!==null&&(version!==pageVersion||activePage!=='indexers'))return;
  $('#page').innerHTML=`<div class="card">
    <div class="row" style="margin-bottom:12px">
      <h3 style="margin:0">Indexers</h3>
      <button class="btn" id="i-add" style="margin-left:auto">Add</button>
    </div>
    <p class="help">Use <b>Newznab for Usenet</b> or <b>Torznab for torrents</b>, or connect
      Prowlarr to use the indexers configured there. Prowlarr manages your sources; it does not provide their content.</p>
    <details class="help"><summary>Usenet setup: provider, indexer and client</summary>
      <p>Your <b>Usenet provider</b> supplies an NNTP server and login. A <b>Newznab indexer</b>
      searches release listings and returns NZBs; its URL and API key belong here.
      A <a href="#clients">download client</a> uses the provider to fetch those NZBs.</p>
      <p>You can use Usenet without a torrent indexer. Game coverage varies between sources:
      test the indexer and try a title it actually lists. A successful Test checks connectivity, not game availability.
      For other supported search sources, browse <a href="#hub">ROM Hub plugins</a>.</p></details>
    ${d.items.length?`<table><thead><tr><th>Name</th><th>Type</th><th>URL</th>
      <th>Enabled</th><th></th></tr></thead><tbody>
      ${d.items.map((it,i)=>`<tr><td>${esc(it.name||'—')}</td>
        <td><span class="pill">${esc(it.type)}</span></td>
        <td style="color:var(--dim)">${esc(it.url||'—')}</td>
        <td><span class="dot ${it.enable?'up':'down'}"></span>${it.enable?'yes':'no'}</td>
        <td><div class="rowact"><button data-iedit="${i}">Edit</button></div></td>
        </tr>`).join('')}</tbody></table>`
    :'<div class="empty">No indexers configured.</div>'}
  </div>
  ${(d.proxied||[]).length?`<div class="card"><h3>Via Prowlarr</h3>
    <p class="help">Managed in Prowlarr, shown here read-only. Add or remove
      them there and they appear or disappear from this list.</p>
    <table><thead><tr><th>Indexer</th><th>Protocol</th><th>Categories</th>
      <th>Enabled</th></tr></thead><tbody>
      ${d.proxied.map(i=>`<tr><td>${esc(i.name)}</td><td>${esc(i.protocol)}</td>
        <td style="color:var(--dim)">${esc((i.categories||[]).join(', ')||'—')}</td>
        <td><span class="dot ${i.enable?'up':'down'}"></span>${i.enable?'yes':'no'}</td>
        </tr>`).join('')}</tbody></table></div>`
    :(d.error?`<div class="card"><h3>Via Prowlarr</h3>
        <p class="help" style="color:var(--warn)">${esc(d.error)}</p></div>`:'')}`;
  $('#page').innerHTML+=`<details class="adv"><summary>Advanced: Hydra Launcher community JSON sources (zero-key public game lists)</summary><div class="card" id="hydra-card"><h3>Hydra Launcher sources</h3>
    <p class="help">A Hydra source is a public list of games and their download links, made for Hydra Launcher.
      It needs no account or API key. ROMarr reads the list, searches it like an indexer, and sends each grab
      to the client that can fetch that kind of link. <a href="${HYDRA_GUIDE}" target="_blank" rel="noopener">Step-by-step guide</a></p>
    <ol class="hy-steps">
      <li><b>Choose a source:</b> browse <a href="https://library.hydra.wiki" target="_blank" rel="noopener">library.hydra.wiki</a> below, or paste a source's .json address.</li>
      <li><b>Check it:</b> ROMarr reads the list and shows what is in it and which client each kind of link will go to.</li>
      <li><b>Save it,</b> then search a game in <a href="#search">Interactive Search</a>. The source's releases appear with the others.</li>
    </ol>
    <div class="row"><input id="hy-url" type="url" placeholder="https://example.org/source.json" style="flex:1;max-width:460px" aria-label="Hydra source URL">
      <button class="btn" id="hy-check">Check source</button></div>
    <div id="hy-result"></div>
    <div class="row" style="margin-top:14px"><input id="hy-q" type="search" placeholder="Filter sources" style="max-width:260px" aria-label="Filter library sources">
      <button class="btn ghost" id="hy-load">Browse the library</button></div>
    <p class="help" style="margin-top:8px">Labels come from library.hydra.wiki. <b>Classics</b> lists hold console and retro games,
      which ROMarr can verify against No-Intro and Redump DATs, so they are listed first. <b>Trusted</b>, <b>Safe For Use</b> and
      <b>Use At Your Own Risk</b> are the library reviewers' ratings.</p>
    <div id="hy-list" style="margin-top:10px"></div></div></details>`;
  $('#i-add').onclick=()=>addItem('indexer');
  document.querySelectorAll('[data-iedit]').forEach(b=>b.onclick=()=>
    editItem('indexer', d.items[Number(b.dataset.iedit)]));

  const have=new Set(d.items.map(it=>it.url));
  let hySeq=0, hyCheckSeq=0;
  const hyStale=ver=>ver!==pageVersion||activePage!=='indexers';
  // Check a source through the same Test the edit form uses, then offer to save it.
  const hyCheck=async(url,name)=>{
    const box=$('#hy-result'), mine=++hyCheckSeq, ver=pageVersion;
    url=String(url||'').trim();
    $('#hy-url').value=url;
    box.innerHTML='<div class="hy-out"><div class="ln">Reading the source… a big list can take a minute.</div></div>';
    let r;
    try{r=await j('/api/v1/indexer/test',{method:'POST',headers:{'content-type':'application/json'},
      body:JSON.stringify({type:'hydra',url,name:name||'',timeout:60})});}
    catch(_){ if(mine===hyCheckSeq&&!hyStale(ver))box.innerHTML='<div class="hy-out"><div class="ln bad">ROMarr did not answer. Try again.</div></div>'; return; }
    if(mine!==hyCheckSeq||hyStale(ver))return;
    const lines=String(r.message||'').split('\n').filter(Boolean);
    const cls=l=>l.startsWith('✓')?(l.includes('Only ')?'warn':'ok'):l.startsWith('✗')||!r.summary?'bad':'';
    const title=name||(r.summary&&r.summary.name)||'Hydra source';
    const missing=(r.routes||[]).some(x=>!x.ready||x.partial);
    // Direct HTTP is built in and needs no account, so it can be added for the
    // operator: only file links (or file hosts with a public API) use it.
    const wantsDirect=(r.routes||[]).some(x=>!x.ready&&(x.kind==='direct'||x.kind==='hoster'));
    box.innerHTML=`<div class="hy-out">${lines.map(l=>`<div class="ln ${cls(l)}">${esc(l)}</div>`).join('')}
      ${r.summary&&r.summary.samples&&r.summary.samples.length?`<div class="ln" style="color:var(--dim)">For example: ${esc(r.summary.samples.join(' · '))}</div>`:''}
      <div class="row" style="margin-top:8px;gap:8px">
        ${r.summary?(have.has(url)?'<span class="pill">already added</span>'
          :`<button class="btn" id="hy-save">${r.ok?'Save source':'Save anyway'}</button>`):''}
        ${wantsDirect?'<button class="btn" id="hy-direct">Add Direct HTTP</button>':''}
        ${missing?'<button class="btn ghost" id="hy-clients">Open Download Clients</button>':''}
        ${r.summary?'':`<a class="btn ghost" href="${HYDRA_GUIDE}#troubleshooting" target="_blank" rel="noopener">What this means</a>`}
      </div></div>`;
    const clientsBtn=$('#hy-clients'); if(clientsBtn)clientsBtn.onclick=()=>go('clients');
    const directBtn=$('#hy-direct');
    if(directBtn)directBtn.onclick=async()=>{
      directBtn.disabled=true;
      let added;
      try{
        const spec=(await loadSchema('downloadclient')).direct;
        const item={type:'direct'};
        (spec&&spec.fields||[]).forEach(f=>{item[f.name]=f.default;});
        added=await j('/api/v1/downloadclient',{method:'POST',headers:{'content-type':'application/json'},
          body:JSON.stringify(item)});
      }catch(_){added={error:'Could not add Direct HTTP. Add it under Download Clients.'};}
      if(added.error){toast(added.error);directBtn.disabled=false;return;}
      toast('Added Direct HTTP');
      if(mine===hyCheckSeq&&!hyStale(ver))hyCheck(url,name);
    };
    const save=$('#hy-save');
    if(save)save.onclick=async()=>{
      save.disabled=true;
      let saved;
      try{saved=await j('/api/v1/indexer',{method:'POST',headers:{'content-type':'application/json'},
        body:JSON.stringify({type:'hydra',name:title,url,enable:true,priority:25,timeout:60})});}
      catch(_){saved={error:'Save failed. Try again.'};}
      if(saved.error){toast(saved.error);save.disabled=false;return;}
      toast(`Saved ${title}`);
      if(!hyStale(ver))go('indexers');
    };
  };
  $('#hy-check').onclick=()=>hyCheck($('#hy-url').value,'');
  $('#hy-url').onkeydown=e=>{if(e.key==='Enter')hyCheck($('#hy-url').value,'');};
  const hyRank=s=>{const st=(s.status||[]).map(x=>String(x).toLowerCase());
    return (st.includes('classics')?0:10)+(st.includes('trusted')?0:st.includes('safe for use')?1:2);};
  const hyLoad=async()=>{
    const box=$('#hy-list'); box.innerHTML='<div class="empty">Loading…</div>';
    const mine=++hySeq, ver=pageVersion;
    const stale=()=>mine!==hySeq||ver!==pageVersion||activePage!=='indexers';
    let r;
    try{r=await j('/api/v1/hydra/library?q='+encodeURIComponent($('#hy-q').value||''));}
    catch(_){ if(!stale())box.innerHTML='<p class="help" style="color:var(--warn)">The library did not answer. Try again.</p>'; return; }
    if(stale())return;
    if(r.error){box.innerHTML=`<p class="help" style="color:var(--warn)">${esc(r.error)}</p>`;return;}
    r.items=(r.items||[]).map((s,i)=>[s,i]).sort((a,b)=>hyRank(a[0])-hyRank(b[0])||a[1]-b[1]).map(p=>p[0]);
    box.innerHTML=(r.items||[]).length?`<table><thead><tr><th>Source</th><th>Status</th><th></th></tr></thead><tbody>
      ${r.items.map((s,i)=>`<tr><td>${esc(s.name)}<div style="color:var(--dim);font-size:11.5px">${esc(s.url)}</div></td>
        <td>${(s.status||[]).map(x=>`<span class="pill">${esc(x)}</span>`).join(' ')}</td>
        <td>${have.has(s.url)?'<span class="pill">added</span>':`<button class="mini" data-hy="${i}">Check</button>`}</td></tr>`).join('')}
      </tbody></table>`:'<div class="empty">No sources match.</div>';
    box.querySelectorAll('[data-hy]').forEach(b=>b.onclick=()=>{
      const s=r.items[Number(b.dataset.hy)];
      hyCheck(s.url,s.name);
      $('#hy-result').scrollIntoView({block:'nearest'});
    });
  };
  $('#hy-load').onclick=hyLoad;
  $('#hy-q').onkeydown=e=>{if(e.key==='Enter')hyLoad();};
};

// Settings > General > LanCache prefill (romarr/lancache.py). Save the path
// first; the button runs what is saved, never what is typed but unsaved.
function lancacheRunText(st){
  if(!st||!st.configured) return 'Set the path to a prefill program and save first.';
  if(st.running) return 'Prefilling…'+((st.queue||[]).length?' ('+st.queue.length+' more after this)':'');
  if(st.exit_code===0) return 'Last prefill finished.';
  if(st.exit_code!=null) return 'Last prefill stopped with exit code '+st.exit_code+'.';
  if((st.output||[]).length) return 'Last prefill could not finish.';
  return 'Not run yet.';
}
function wireLancachePrefill(){
  const btn=$('#g-prefill'); if(!btn) return;
  const ver=pageVersion;
  const show=st=>{
    if(activePage!=='general'||pageVersion!==ver) return false;
    const rec=st&&st.reconcile&&st.reconcile.total
      ?` (${st.reconcile.cached_count}/${st.reconcile.total} PC games cached)` : '';
    $('#g-prefillmsg').textContent=lancacheRunText(st)+rec;
    const out=$('#g-prefillout');
    out.style.display=(st.output||[]).length?'block':'none';
    out.textContent=(st.output||[]).join('\n');
    btn.disabled=!!st.running;
    return true;
  };
  const poll=async()=>{
    const st=await j('/api/v1/lancache/prefill').catch(()=>null);
    if(st&&show(st)&&st.running) setTimeout(poll,5000);
  };
  btn.onclick=async()=>{
    const prov=$('#g-prefill-provider')?$('#g-prefill-provider').value:'steam';
    const r=await j('/api/v1/lancache/prefill',{method:'POST',
      headers:{'content-type':'application/json'},body:JSON.stringify({provider:prov})}).catch(()=>({error:'Request failed'}));
    if(r.error){toast(r.error);return;}
    poll();
  };
  const check=$('#g-lccheck');
  if(check) check.onclick=async()=>{
    check.disabled=true;
    const r=await j('/api/v1/lancache/check').catch(()=>({ok:false,message:'Request failed'}));
    check.disabled=false;
    if(activePage!=='general'||pageVersion!==ver) return;
    const msg=$('#g-lccheckmsg');
    msg.textContent=(r.ok?'✓ ':'⚠ ')+(r.message||'');
    msg.style.color=r.ok?'':'var(--warn)';
  };
  poll();
}
RENDER.general=async()=>{
  const opVer=pageVersion;
  $('#page').innerHTML='<div class="empty">Loading settings…</div>';
  let fresh;
  try {
    const response=await fetch('/api/v1/config');
    if(!response.ok) throw new Error('Settings request failed');
    fresh=await response.json();
  } catch (_) {
    if(activePage==='general'&&pageVersion===opVer)
      $('#page').innerHTML='<div class="empty">Could not load settings. Reopen General to retry.</div>';
    return;
  }
  // A slow response must not overwrite a later page's content or form state.
  if(activePage!=='general'||pageVersion!==opVer) return;
  SETTINGS=fresh;
  settingsPage('General',
  'Connections to the rest of the stack. Edit download clients and indexers '
  +'on their dedicated Settings pages. The OIDC client secret below is '
  +'write-only — it is never read back.',
  `<div class="field"><label>Prowlarr</label>
     <input type="text" value="${esc(SETTINGS._prowlarr_url||'')}" disabled></div>
   <div class="field"><label>qBittorrent</label>
     ${Array.isArray(SETTINGS._qbit_urls)&&SETTINGS._qbit_urls.length
       ? SETTINGS._qbit_urls.map((url,i)=>
           `<input type="text" aria-label="qBittorrent address ${i+1}"
              value="${esc(url)}" disabled>`).join('')
       : '<input type="text" value="" placeholder="No enabled qBittorrent client" disabled>'}
     <div class="help">ROMarr searches all enabled <a href="#indexers">Indexers</a> together.
       Set up Torrent and Usenet in <a href="#clients">Download Clients</a> to use both at the same time.
       Each grab goes to a client that accepts its protocol.</div></div>
   <div class="field"><label>RomM</label>
     <input type="text" value="${esc(SETTINGS._romm_url||'')}" disabled></div>`
  +sel('ui_language',esc(t('Language')),
       [['',esc(t('Follow the browser'))],...Object.entries(I18N.languages||{en:'English'}).map(([c,n])=>[esc(c),esc(n)])],
       SETTINGS.ui_language||'',
       esc(t('The language of this web UI. Pages not translated yet stay in English.')))
  +chk('auto_import',esc(t('Import completed downloads automatically')),SETTINGS.auto_import)
  +chk('update_check',esc(t('Check github.com daily for a newer ROMarr')),
       SETTINGS.update_check)
  +chk('auto_update','Apply updates automatically (git installs only; waits until nothing is downloading, then restarts ROMarr)',
       SETTINGS.auto_update)
  +(SETTINGS.update_channel_managed
    ?'<div class="field"><label>'+esc(t('Update channel'))+'</label><p>'
      +esc(updateChannelName(SETTINGS.update_channel))+'</p><p class="help">Follows the installed build.</p></div>'
    :sel('update_channel',esc(t('Update channel')),
     [['stable','Stable — published releases'], ['rc','RC — release candidates'],
      ['beta','Beta — testing builds'], ['alpha','Alpha — early previews'],
      ['nightly','Nightly — latest commit on main']],
     SETTINGS.update_channel||'stable',
     'Stable follows published releases. RC, Beta and Alpha include more stable releases too and require manual application. Nightly follows main by exact revision. PR previews are separate, explicit choices under System → Updates.'))
  +chk('auto_update_plugins',esc(t('Update ROM Hub plugins daily from their sources')),
       SETTINGS.auto_update_plugins)
  +`<h3 style="margin-top:18px">${esc(t('Security'))}</h3>
    <div class="row" style="gap:8px;align-items:center;margin:8px 0">
      <button class="btn ghost" id="g-key" type="button">${esc(t('Reveal API key'))}</button>
      <code id="g-keyout" style="font-size:12px;color:var(--dim)"></code></div>`
  +`<details class="adv"><summary>Advanced: Scheduler intervals (The clock)</summary>
    <h3 style="margin-top:12px">${esc(t('The clock'))}</h3>
    <p class="help">How often the scheduled jobs run. Zero turns a job off;
      changes apply at the next tick, no restart.</p>`
  +fld('auto_import_interval_minutes',esc(t('Import check (minutes)')),
       SETTINGS.auto_import_interval_minutes,'number')
  +fld('search_missing_interval_hours',esc(t('Wanted search (hours)')),
       SETTINGS.search_missing_interval_hours,'number')
  +fld('rss_sync_interval_minutes',esc(t('RSS sync (minutes)')),
       SETTINGS.rss_sync_interval_minutes,'number')
  +fld('list_sync_interval_hours',esc(t('List sync (hours)')),
       SETTINGS.list_sync_interval_hours,'number')
  +fld('max_queue','Max queue size (in-flight limit, 50–50,000)',
       SETTINGS.max_queue??500,'number')
  +chk('auto_clear_failed_queue','Automatically remove retired failed downloads from Queue (logged to History & returned to Wanted)',
       SETTINGS.auto_clear_failed_queue!==false)
  +fld('auto_clear_imported_queue_hours','Clear imported downloads from Queue after (hours, 0 = never)',
       SETTINGS.auto_clear_imported_queue_hours??0,'number')
  +`</details>`
  +`<details class="adv"><summary>Advanced: Peering URL, FlareSolverr, custom plugin forges &amp; GitHub token</summary>
    <div class="field"><label>Your public URL (for Friends)</label>
     <input type="text" data-k="public_url"
       value="${esc(SETTINGS.public_url||'')}"
       placeholder="https://romarr.example.com">
     <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
       How a friend’s server reaches yours. An invitation carries this — without
       it, whoever redeems your invitation has nowhere to call back to. Peering
       is the only feature that needs ROMarr to know its own address.</div></div>`
  +`<div class="field"><label>FlareSolverr URL (optional, for ROM Hub Cloudflare sites)</label>
     <input type="text" data-k="flaresolverr_url"
       value="${esc(SETTINGS.flaresolverr_url||'')}"
       placeholder="http://localhost:8191">
     <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
       Used host-side by ROM Hub plugins (such as GameFAQs, ModDB, and CurseForge web)
       when an upstream site serves a Cloudflare challenge.</div></div>`
  +`<div class="field"><label>Extra plugin sources</label>
     <input type="text" data-k="plugin_hosts"
       value="${esc(SETTINGS.plugin_hosts||'')}"
       placeholder="git.example.com, forge.example.org">
     <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
       Plugins install from GitHub, GitLab, Codeberg, sourcehut, Bitbucket,
       git.moveweight.com, git.romarr.app, git.blizzhackers.net and git.blizzhackers.com. Add the host of your own git forge here, comma separated.
       Only https sources are accepted.</div></div>`
  +`<div class="field"><label>Nexus Mods API key (trending mods)</label>
     <input type="password" data-k="nexus_mods_api_key" autocomplete="new-password" maxlength="512"
       placeholder="${SETTINGS.nexus_mods_api_key_set?'Saved. Leave blank to keep it':'Not set'}">
     <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
       Shows the mods trending on Nexus Mods on each PC game's page. Copy your personal
       API key from nexusmods.com &rarr; Site preferences &rarr; API Keys. It is sent only
       to api.nexusmods.com, only when you open a game page, and never shown again.</div></div>`
  +`<div class="field"><label>GitHub token for ROM Hub plugins</label>
     <input type="password" data-k="_github_token" autocomplete="new-password" maxlength="255"
       placeholder="${SETTINGS.github_token_set?'Saved. Leave blank to keep it':'Not set'}">
     <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
       Plugins that read GitHub (libretro thumbnails, cores, cheats, overlays, controller
       profiles, Compressatorium, Mister Download Manager) share GitHub's limit of 60
       requests an hour without one. Create a fine-grained token at github.com &rarr;
       Settings &rarr; Developer settings with no repository access: public data needs
       no permissions. Sent only to api.github.com, and never shown again.</div></div>`
  +`</details>`
  +`<details class="adv"><summary>Advanced: Two-Factor Authentication (TOTP) &amp; Single Sign-On (OIDC)</summary>
    <div class="row" style="gap:8px;align-items:center;margin:8px 0">
      <button class="btn ghost" id="g-totp" type="button">Enable two-factor (TOTP)</button>
      <button class="btn ghost" id="g-totpoff" type="button">Disable</button>
      <span class="help" style="margin:0">Gates sign-in; the API key is
        already a high-entropy secret and is not gated.</span></div>
    <pre id="g-totpout" style="display:none;font:12px/1.6 ui-monospace,Menlo,monospace;color:var(--dim);white-space:pre-wrap;background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:10px"></pre>
    <h3 style="margin-top:18px">Sign in with an identity provider (OIDC)</h3>
    <p class="help">Let people sign in through Authentik, Keycloak, Zitadel,
      Google or any OpenID Connect provider. ROMarr acts as the relying party:
      a "Sign in" button on the login page runs the authorization-code + PKCE
      flow, verifies the returned id_token, and starts a ROMarr session. Leave
      the issuer blank to keep it off. Set your public URL above first — the
      callback is <code>&lt;public-url&gt;/oidc/callback</code>, which is the
      redirect URI to register with your provider.</p>`
  +chk('oidc_enabled','Enable OIDC sign-in',SETTINGS.oidc_enabled)
  +fld('oidc_display_name','Button label',SETTINGS.oidc_display_name||'SSO',
       'text','placeholder="Authentik"')
  +`<div class="field"><label>Issuer URL</label>
     <input type="text" data-k="oidc_issuer" value="${esc(SETTINGS.oidc_issuer||'')}"
       placeholder="https://authentik.example.com/application/o/romarr/">
     <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
       Authentik: the provider's "OpenID Configuration" issuer, shown on the
       provider page. ROMarr reads <code>/.well-known/openid-configuration</code>
       from it to find the endpoints.</div></div>`
  +fld('oidc_client_id','Client ID',SETTINGS.oidc_client_id)
  +`<div class="field"><label>Client secret (confidential clients only)</label>
     <input type="password" data-k="_oidc_client_secret" autocomplete="new-password"
       placeholder="${SETTINGS.oidc_client_id?'stored — leave blank to keep':''}">
     <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
       A public/PKCE client (Authentik's usual choice for this) needs no secret.
       Stored write-only; never shown again.</div></div>`
  +fld('oidc_scopes','Scopes',SETTINGS.oidc_scopes||'openid profile email',
       'text','placeholder="openid profile email"')
  +fld('oidc_required_group','Required group (optional)',
       SETTINGS.oidc_required_group||'',
       'text','placeholder="romarr-users"')
  +`<div class="field"><label>Allowed emails (optional)</label>
     <input type="text" data-k="oidc_allowed_emails" data-list="1"
       value="${esc((SETTINGS.oidc_allowed_emails||[]).join(', '))}"
       placeholder="alice@example.com, bob@example.com">
     <div style="color:var(--dim);font-size:11.5px;margin-top:4px">
       Blank = any user your provider authenticates (and in the required group,
       if set). The provider must send a <code>groups</code> claim for a group
       restriction to work — Authentik needs it in the scope mapping.</div></div></details>`
  +`<details class="card" style="margin-top:12px"><summary><b>LanCache prefill</b></summary>
    <p class="help">If you run <a href="https://lancache.net" target="_blank" rel="noopener noreferrer">LanCache</a>,
      ROMarr can run SteamPrefill, EpicPrefill and BattleNetPrefill to download your games
      through it ahead of time, so the next real download comes from your network. Install
      each tool and sign it in once yourself; ROMarr never sees those logins. A scheduled
      run goes through every tool with a path, one after another, and each only downloads
      what is new or not cached yet. Leave a path blank to keep that tool off.</p>`
  +fld('lancache_steam_prefill','Path to SteamPrefill',SETTINGS.lancache_steam_prefill||'',
       'text','placeholder="/opt/SteamPrefill/SteamPrefill"')
  +fld('lancache_epic_prefill','Path to EpicPrefill (optional)',SETTINGS.lancache_epic_prefill||'',
       'text','placeholder="/opt/EpicPrefill/EpicPrefill"')
  +fld('lancache_battlenet_prefill','Path to BattleNetPrefill (optional)',SETTINGS.lancache_battlenet_prefill||'',
       'text','placeholder="/opt/BattleNetPrefill/BattleNetPrefill"')
  +fld('lancache_prefill_interval_hours','Schedule interval (hours, 0 = manual)',
       SETTINGS.lancache_prefill_interval_hours??0,'number')
  +sel('lancache_prefill_mode','What to prefill',
       [['selected','Only the games picked with select-apps'],
        ['recent','Those, plus games played or bought in the last two weeks (Steam)'],
        ['all','Every owned game']],
       SETTINGS.lancache_prefill_mode||'selected')
  +fld('lancache_address','LanCache server address (for the check)',SETTINGS.lancache_address||'',
       'text','placeholder="192.168.1.20"')
  +sel('lancache_prefill_os','Download for (Steam)',
       [['windows','Windows'],['linux','Linux'],['macos','macOS']],
       SETTINGS.lancache_prefill_os||'windows')
  +`<div class="row" style="gap:8px;align-items:center;flex-wrap:wrap">
      <select id="g-prefill-provider" aria-label="LanCache provider" style="width:auto">
        <option value="all">Every configured tool</option><option value="steam">Steam</option><option value="epic">Epic</option><option value="battlenet">Battle.net</option>
      </select>
      <button class="btn ghost" type="button" id="g-prefill">Prefill now</button>
      <span id="g-prefillmsg" class="help" style="margin:0"></span></div>
    <div class="row" style="gap:8px;align-items:center;flex-wrap:wrap;margin-top:8px">
      <button class="btn ghost" type="button" id="g-lccheck">Check the cache is used</button>
      <span id="g-lccheckmsg" class="help" style="margin:0"></span></div>
    <pre id="g-prefillout" style="display:none;max-height:260px;overflow:auto"></pre></details>`,
  ()=>{
    wireLancachePrefill();
    $('#g-key').onclick=async()=>{
      const d=await j('/api/v1/system/apikey').catch(()=>({}));
      $('#g-keyout').textContent=d.api_key||'could not read it';
    };
    $('#g-totp').onclick=async()=>{
      if(!confirm('Enable two-factor sign-in? You will need a TOTP app '
        +'(Aegis, Google Authenticator…) from the next sign-in on.')) return;
      const d=await j('/api/v1/totp/enroll',{method:'POST',
        headers:{'content-type':'application/json'},body:'{}'}).catch(()=>({}));
      const out=$('#g-totpout'); out.style.display='block';
      out.textContent='Secret:  '+(d.secret||'?')
        +'\nURI:     '+(d.uri||'?')
        +'\n\nBackup codes (single use, save them now):\n  '
        +((d.backup_codes||[]).join('\n  '))
        +'\n\n'+(d.note||'');
    };
    $('#g-totpoff').onclick=async()=>{
      const d=await j('/api/v1/totp/disable',{method:'POST',
        headers:{'content-type':'application/json'},body:'{}'}).catch(()=>({}));
      toast(d.ok?'Two-factor disabled':'Failed');
      $('#g-totpout').style.display='none';
    };
  });
};

/* ---------------- system ---------------- */
RENDER.status=async()=>{
  if(typeof activePage==='string'&&activePage!=='status')return;
  const viewVersion=typeof pageVersion==='number'?pageVersion:null;
  const runId=RENDER._statusRunId=(RENDER._statusRunId||0)+1;
  const current=()=>runId===RENDER._statusRunId
    &&(typeof activePage!=='string'||activePage==='status')
    &&(viewVersion===null||pageVersion===viewVersion);
  const validStatus=data=>data&&typeof data.version==='string'&&!data.error;
  $('#page').innerHTML='<div class="empty" role="status">Reading system status…</div>';
  let h;
  try{h=await j('/api/v1/system/status',undefined,true);}catch(_){}
  if(!current())return;
  if(!validStatus(h)){
    $('#page').innerHTML='<section class="card update-heading-group"><h2 role="status">Couldn’t Load System Status</h2> <button class="btn ghost" id="status-retry">Try Again</button></section>';
    $('#status-retry').onclick=()=>{if(current())RENDER.status();};
    return;
  }
  if(h.dats_loading){
    // Update only the DAT tiles: re-rendering the page would reset its forms.
    const poll=async()=>{
      if(!current()||!$('#status-dats'))return;
      const s=await j('/api/v1/system/status',undefined,true).catch(()=>null);
      if(!current()||!$('#status-dats'))return;
      if(!validStatus(s)||s.dats_loading){setTimeout(poll,3000);return;}
      $('#status-dats').innerHTML='<b>'+(s.dats||0)+'</b><span>DATs loaded</span>';
      $('#status-dat-games').innerHTML='<b>'+(s.dat_games||0)+'</b><span>Games in DATs</span>';
    };
    setTimeout(poll,3000);
  }
  if(!current())return;
  const row=(label,ok,target='',state=ok?'OK':'Not available',badges='')=>`<tr role="row"><td role="cell">${esc(label)}${badges}</td>
    <td role="cell"><span class="dot${state==='OK'?' up':state==='Not available'?' down':''}"></span>${esc(state)}</td>
    <td role="cell" style="color:var(--dim)">${esc(target)}</td></tr>`;
  const hostTarget=service=>{
    const host=service.host||'';
    if(!host||!service.port)return host;
    return (host.includes(':')&&!host.startsWith('[')?'['+host+']':host)+':'+service.port;
  };
  const g=h.ggrequestz||{}, clamav=h.clamav||{}, retro=h.retroarch_nci||{}, moonlight=h.moonlight||{};
  const retroActivity=retro.ok
    ?retro.state==='playing'||retro.state==='paused'
      ?(retro.state==='paused'?'Paused: ':'Playing: ')+(retro.game||'content')+(retro.system_id?' ('+retro.system_id+')':'')
      :'Nothing loaded'
    :retro.problem;
  const retroDetails=[hostTarget(retro),retroActivity].filter(Boolean).join(' — ');
  const connectionRows=[
    row('Prowlarr',false,h.prowlarr_url,h.prowlarr?'Configured':'Not configured'),
    ...(h.clients||[]).map(c=>row(c.name,c.ok,c.url||c.save_path,
      c.configured===false?'Not configured':undefined,
      c.protocol?' <span class="pill">'+esc(c.protocol)+'</span>':'')),
    ...((h.libraries||[]).length
      ? h.libraries.map(l=>row(l.name,l.ok&&l.path_exists&&l.readable!==false,l.path||l.url,undefined,
        (l.type?' <span class="pill">'+esc(l.type)+'</span>':'')+(l.is_default?' <span class="pill">default</span>':'')))
      : [row('RomM',h.romm,h.romm_url,h.romm_url?undefined:'Not configured'),
         row('ROM library',h.library,h.library_path)]),
    row('GG Requestz page',g.ok,g.url,g.configured?undefined:'Not configured'),
    row('Stream server',false,h.stream_url,h.stream_url?'Configured':'Not configured'),
    row('ClamAV',clamav.ok,clamav.configured?clamav.address:'Enable in Media Management',
      clamav.configured?undefined:'Not configured'),
    row('RetroArch (network commands)',retro.ok,retro.configured?retroDetails:'Set RETROARCH_NCI_HOST',
      retro.configured?undefined:'Not configured'),
    row(moonlight.kind_label||'Moonlight host',moonlight.ok,hostTarget(moonlight),
      moonlight.configured?undefined:'Not configured'),
  ];
  $('#page').innerHTML=`<div class="card status-connections"><div class="status-connections-head"><h2>Connections</h2>
    ${advancedToggleMarkup('status')}</div><p class="help">See the <a href="#health" data-go="health">Health page</a> for troubleshooting.</p><table role="table" aria-label="Connections"><tbody role="rowgroup">
    ${connectionRows.join('')}
    </tbody></table></div>
    <div class="card status-overview"><h3>About</h3><div class="status-metrics">
      <div><b>${esc(statusVersionLabel(h.build,h.version,h.installed_channel,h))}</b><span>Version</span></div>
      <div><b>${h.platforms}</b><span>Platforms</span></div>
      <div id="status-dats"><b>${h.dats_loading?"…":(h.dats||0)}</b><span>${h.dats_loading?"Loading DATs…":"DATs loaded"}</span></div>
      <div id="status-dat-games"><b>${h.dat_games||0}</b><span>Games in DATs</span></div>
      <div><b>${h.events}</b><span>History events</span></div>
      <div><b>${esc(h.uptime)}</b><span>Uptime</span></div>
    </div><p class="help"><a href="https://romarr.app/privacy" target="_blank" rel="noopener noreferrer">Privacy policy</a> · <a href="mailto:me@romarr.app">Contact support</a> · <a href="https://discord.gg/ywNFceuAd" target="_blank" rel="noopener noreferrer">Discord</a> · <a href="https://opencollective.com/romarr" target="_blank" rel="noopener noreferrer">Open Collective</a> · <a href="https://github.com/BlizzHacker/romarr" target="_blank" rel="noopener noreferrer">GitHub</a></p></div>
    <section class="card status-advanced" id="status-advanced-card" aria-labelledby="status-advanced-heading" hidden><h3 id="status-advanced-heading">Advanced Options</h3>
    <div class="card status-section"><h3>Backup and Export</h3>
    <div class="status-action-group"><div><p class="help">Download a backup or restore settings from a file. The standard backup excludes credentials.</p></div>
    <div class="row" style="flex-wrap:wrap;gap:8px">
      <button class="btn ghost accent-label" id="bk-dl">Download Settings Backup</button>
      <button class="btn ghost" id="bk-dls">Download Backup with Credentials</button>
      <button class="btn ghost" id="bk-rs">Restore Settings…</button>
      <input type="file" id="bk-file" accept="application/json" style="display:none">
    </div>
    <div id="bk-msg" class="testline" role="status"></div></div>
    <div class="status-action-group"><div><h4>Export Lists</h4><p class="help">Choose a list and download it as JSON or CSV.</p></div>
    <div class="row" style="flex-wrap:wrap;gap:8px">
      <select class="btn ghost status-export-select" id="ex-what" aria-label="List to export">
        <option value="library">Library</option>
        <option value="wanted">Wanted list</option>
        <option value="blocklist">Blocklist</option>
      </select>
      <select class="btn ghost status-export-select" id="ex-fmt" aria-label="Export format"><option value="json">JSON</option>
        <option value="csv">CSV</option></select>
      <button class="btn ghost" id="ex-go">Download Export</button>
    </div>
    </div><div class="status-action-group"><div><h4>Or Export for a Frontend</h4></div>
    <div class="row" style="flex-wrap:wrap;gap:8px" id="fe-row"></div>
    </div>
    </div>
    ${ggrequestzCard(g)}
    ${playCard(h.play_routes||{})}
    ${moonlightCard(h.moonlight||{})}
    </section>`;

  bindAdvancedToggle('status',current);
  wireGGRequestz();
  wireMoonlight(current);

  const msg=(ok,text)=>{const m=$('#bk-msg');
    m.className='testline '+(ok?'ok':'bad'); m.textContent=text;};
  const save=(url,name)=>{const a=document.createElement('a');
    a.href=url; a.download=name; document.body.append(a); a.click(); a.remove();};

  $('#bk-dl').onclick=()=>save('/api/v1/backup','romarr-backup.json');
  $('#bk-dls').onclick=()=>{
    if(confirm('This file contains sensitive credentials, including your ROMarr API key.\n\nDownload it?'))
      save('/api/v1/backup?secrets=1','romarr-backup-with-credentials.json');
  };
  $('#bk-rs').onclick=()=>$('#bk-file').click();
  $('#bk-file').onchange=async e=>{
    const file=e.target.files[0]; if(!file) return;
    if(!confirm('Restore settings from “'+file.name+'”?\n\nSettings in this file will replace their current values.')) { e.target.value=''; return; }
    msg(true,'Restoring settings…');
    try{
      const r=await j('/api/v1/restore',{method:'POST',
        headers:{'Content-Type':'application/json'}, body:await file.text()});
      if(current())msg(!r.error, r.error||'Settings restored. Reloading…');
      if(!r.error) setTimeout(()=>location.reload(),1200);
    }catch(_){
      if(current())msg(false,'Couldn’t restore settings. Check the backup file and try again.');
    }
    e.target.value='';
  };
  for(const select of [$('#ex-what'),$('#ex-fmt')]){
    const reset=()=>delete select.dataset.selectionComplete;
    select.onpointerenter=reset;
    select.onpointerdown=reset;
    select.onkeydown=event=>{
      if(['Enter',' ','ArrowUp','ArrowDown','Home','End'].includes(event.key))reset();
    };
    select.onblur=()=>{if(!select.matches(':hover'))reset();};
    select.onchange=()=>{select.dataset.selectionComplete='';};
  }
  $('#ex-go').onclick=()=>save('/api/v1/export?what='+$('#ex-what').value
    +'&format='+$('#ex-fmt').value,
    'romarr-'+$('#ex-what').value+'.'+$('#ex-fmt').value);

  const fe=await j('/api/v1/frontend/formats').catch(()=>({formats:[]}));
  if(!current())return;
  const feRow=$('#fe-row'); if(!feRow) return;   // navigated away mid-fetch
  feRow.innerHTML=(fe.formats||[]).map(f=>
    '<button class="btn ghost fe-btn" data-f="'+esc(f.name||f)+'">'
    +esc(f.label||f.name||f)+'</button>').join('')
    ||'<span class="help" style="margin:0">No frontend formats available.</span>';
  feRow.querySelectorAll('.fe-btn').forEach(b=>b.onclick=()=>
    save('/api/v1/frontend/export?format='+b.dataset.f,
         'romarr-'+b.dataset.f+'.export'));
};

// GG Requestz pushes to ROMarr; the reachability probe above is deliberately
// labelled as the opposite direction. The API key is revealed only after a
// deliberate click, just like Settings -> General, because the finished URL
// is itself a credential and should not sit in the page by default.
const ggrequestzCard=g=>`<div class="card status-section"><h3>GG Requestz Webhook</h3>
  <p class="help">Send approved GG Requestz requests to ROMarr.</p>
  <div class="status-webhook-form"><div><label for="ggr-base">ROMarr URL that GG Requestz can reach</label>
  <input id="ggr-base" placeholder="http://romarr:6868"></div>
  <div class="row" style="flex-wrap:wrap;gap:8px;align-items:center">
    <button class="btn ghost accent-label" id="ggr-build" type="button">Show Webhook URL</button>
    <button class="btn ghost" id="ggr-copy" type="button" disabled>Copy Setup Value</button>
  </div>
  </div>
  <p class="help">On the same Docker network, use <code>http://romarr:6868</code>. Otherwise, enter ROMarr’s LAN address or HTTPS&nbsp;URL.</p>
  <pre id="ggr-value" style="display:none;font:12px/1.6 ui-monospace,Menlo,monospace;
    color:var(--dim);white-space:pre-wrap;overflow-wrap:anywhere;background:var(--bg);
    border:1px solid var(--line);border-radius:6px;padding:10px"></pre>
  <p class="help">Add the copied <code>REQUEST_WEBHOOK_URL</code> setting to GG Requestz and restart it. In version 1.5 or later, approve requests manually or enable <code>request.auto_approve</code>.</p>
  <p class="help">The URL contains your ROMarr API key. Keep it private and use HTTPS or a trusted Docker network.</p></div>`;

const wireGGRequestz=()=>{
  const base=$('#ggr-base'), build=$('#ggr-build'), copy=$('#ggr-copy');
  const value=$('#ggr-value'); if(!base||!build||!copy||!value) return;
  // Do not assume the browser-facing origin works from another container.
  // `localhost` here would mean the GG Requestz container itself there.
  base.value='';
  base.oninput=()=>{
    value.textContent=''; value.style.display='none'; copy.disabled=true;
  };
  build.onclick=async()=>{
    build.disabled=true;
    try{
      if(!base.value.trim()) throw new Error(
        'Enter the ROMarr URL reachable from inside GG Requestz');
      const d=await j('/api/v1/system/apikey');
      if(!d.api_key) throw new Error('ROMarr did not return an API key');
      const target=new URL('/api/v1/webhook/ggrequestz',base.value.trim());
      target.searchParams.set('apikey',d.api_key);
      value.textContent='REQUEST_WEBHOOK_URL='+target.href;
      value.style.display='block'; copy.disabled=false;
    }catch(e){
      value.textContent='Could not build the URL: '+(e.message||e);
      value.style.display='block'; copy.disabled=true;
    }finally{build.disabled=false;}
  };
  copy.onclick=async()=>{
    try{await navigator.clipboard.writeText(value.textContent); toast('Copied');}
    catch(_){toast('Copy failed — select the value manually');}
  };
};

// The Moonlight host: what it is, what it proves, and the one step that is
// still a human's.
//
// The card is written to be readable when the answer is "nothing", because
// that is the common case and the interesting one. A host that answers
// /serverinfo but whose app list ROMarr cannot read is working perfectly and
// grants no platform anything -- if this card rendered a green dot and
// stopped, an operator would reasonably conclude their PS2 games were now
// playable, and they would not be.
//
// The pairing section never says "Pair" on its own. Moonlight's PIN is
// generated by the client on the user's device; ROMarr can only be the box it
// is typed into, and the copy says so before the input rather than after a
// failure.
const moonlightCard=m=>{
  if(!m.configured) return `<div class="card status-section"><h3>Streaming Host</h3>
    <p class="help">${esc(m.hint||'')}</p>
    <p class="help">${esc(m.manual||'')}</p></div>`;

  if(!m.ok) return `<div class="card status-section"><h3>${esc(m.kind_label||'Moonlight')}</h3>
    <p class="testline bad">No answer from ${esc(m.host||'')}:${esc(String(m.port||''))}
    &mdash; ${esc(m.problem||'unreachable')}</p>
    <p class="help">Check that the host is running and that ROMarr can reach its Moonlight port.</p></div>`;

  const platforms=Object.entries(m.platforms||{}).map(([slug,emulator])=>{
    const name=slug==='ngc'?'GameCube':PLATFORMS.find(platform=>platform.slug===slug)?.name||slug;
    return {name,emulator};
  }).sort((a,b)=>a.name.localeCompare(b.name));
  const emulators=new Set(platforms.map(({emulator})=>emulator));
  const otherApps=m.apps_read?(m.apps||[]).filter(app=>!emulators.has(app)):[];
  const pend=(m.pairing||{}).pending||[];
  const canList=(m.pairing||{}).can_list_pending;

  return `<div class="card status-section" id="status-moonlight"><h3>${esc(m.kind_label||'Moonlight')}</h3>
    <div class="status-playback-metrics">
      <div><b>${esc(m.hostname||m.host||'?')}</b><span>Host</span></div>
      <div><b>${esc(m.appversion||'?')}</b><span>Version</span></div>
      <div><b>${m.busy?'In a game':'Idle'}</b><span>State</span></div>
      <div><b>${(m.paired||[]).length}</b><span>Paired clients</span></div>
    </div>

    <h4>Supported Platforms</h4>
    ${!m.apps_read
      ? `<p class="help">Couldn’t read the host’s app list. ${esc(m.apps_problem||'')}</p>`
      : platforms.length
        ? `<ul class="status-platform-list" role="list" aria-label="Supported platforms">${platforms.map(({name,emulator})=>
          `<li>${esc(name)} <span>· ${esc(emulator)}</span></li>`).join('')}</ul>`
        : '<p class="help">No recognized emulator apps found.</p>'}
    ${otherApps.length?`<p class="help">Apps: ${
      otherApps.map(app=>'<span class="pill">'+esc(app)+'</span>').join(' ')}</p>`:''}

    <h4 class="status-pairing-heading">Pairing</h4>
    <p class="help">${esc((m.pairing||{}).manual||'')}</p>
    ${canList
      ? (pend.length
          ? `<p class="help">${pend.length} client${pend.length===1?'':'s'}
             waiting:</p>`
          : `<p class="help">Add <code>${esc(m.host||'')}</code> in Moonlight. When Moonlight shows a PIN, check for pending clients.</p>`)
      : `<p class="help">${esc((m.pairing||{}).detail||'')}</p>`}
    <div class="row" style="flex-wrap:wrap;gap:8px;align-items:center">
      ${canList&&pend.length
        ? `<select id="ml-secret" aria-label="Moonlight client">${pend.map(p=>
            `<option value="${esc(p.pair_secret)}">${esc(p.client_ip||p.pair_secret)}</option>`
          ).join('')}</select>`
        : ''}
      <input id="ml-pin" aria-label="PIN from Moonlight" placeholder="PIN from your Moonlight client"
             maxlength="8" style="max-width:230px" ${canList&&!pend.length?'disabled':''}>
      <button class="btn ghost accent-label" id="ml-send" ${canList&&!pend.length?'disabled':''}>Send PIN to Host</button>
      ${canList&&!pend.length?'<button class="btn ghost" id="ml-refresh" type="button">Check for Pending Clients</button>':''}
    </div>
    <div id="ml-msg" class="testline" role="status"></div>

    <h4>Connect with Moonlight</h4>
    <p class="help">Add <code>${esc(m.host||'')}</code> in the Moonlight app,
    or run <code>${esc(m.connect_hint||'')}</code> on a desktop.</p>
    ${m.desktop_url?`<p class="help">This host also serves a browser desktop:
      <a href="${esc(m.desktop_url)}" target="_blank" rel="noreferrer noopener"
      >${esc(m.desktop_url)}</a></p>`:''}
    </div>`;
};

// Bind the pairing controls on Status and after a pairing card refresh.
const wireMoonlight=isCurrent=>{
  const send=$('#ml-send'); if(!send) return;
  const refresh=$('#ml-refresh');
  if(refresh)refresh.onclick=async()=>{
    if(!isCurrent()||refresh.getAttribute('aria-disabled')==='true')return;
    const out=$('#ml-msg');
    refresh.setAttribute('aria-disabled','true');
    out.className='testline'; out.textContent='Checking for pending clients…';
    const host=await j('/api/v1/moonlight',undefined,true).catch(()=>null);
    if(!isCurrent())return;
    refresh.removeAttribute('aria-disabled');
    if(!host?.ok||!host.pairing?.can_list_pending){
      out.className='testline bad'; out.textContent='Couldn’t check for pending clients.';
      return;
    }
    if(!host.pairing.pending?.length){
      out.textContent='No clients are waiting to pair.';
      return;
    }
    const moveFocus=document.activeElement===refresh;
    $('#status-moonlight').outerHTML=moonlightCard(host);
    wireMoonlight(isCurrent);
    if(moveFocus)$('#ml-pin').focus();
  };
  send.onclick=async()=>{
    const out=$('#ml-msg');
    const pin=($('#ml-pin')||{}).value||'';
    const sec=($('#ml-secret')||{}).value||'';
    out.className='testline'; out.textContent='Sending…';
    const r=await j('/api/v1/moonlight/pin',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({pin:pin,pair_secret:sec})}).catch(()=>({ok:false,
        detail:'ROMarr could not reach the host'}));
    // Never "Paired". Neither Wolf nor Sunshine reports whether the PIN was
    // right on this call -- Sunshine returns true for a wrong PIN whenever a
    // request is outstanding (LizardByte/Sunshine#3944) -- so the strongest
    // honest word is "accepted", and the check is the paired-client count.
    if(!isCurrent())return;
    out.className='testline '+(r.ok?'ok':'bad');
    out.textContent=r.ok?'PIN sent. Check Moonlight to confirm pairing.':r.detail||'The host refused the PIN request.';
    if(r.ok) setTimeout(()=>{if(isCurrent())RENDER.status();},1500);
  };
};

// How the supported platforms can actually be played, on THIS install.
//
// It belongs on the status page rather than in the docs because the answer
// depends on the operator's own setup: configuring a stream server moves five
// platforms out of "download only", and nothing else in the UI would show
// that it had worked.
const playCard=r=>`<div class="card status-section status-playback"><h3>Playback Options</h3>
  <div class="status-playback-metrics">
    <div><b>${r.local||0}</b><span>In browser (EmulatorJS)</span></div>
    <div><b>${r.stream||0}</b><span>Via stream server</span></div>
    <div><b>${r.archive||0}</b><span>On Archive.org</span></div>
    <div><b>${r.download_only||0}</b><span>Download only</span></div>
  </div>
  <p class="help"> ${
    (r.download_only||0)>0
      ? `Games for ${r.download_only} ${r.download_only===1?'platform':'platforms'} are download only.`
      : 'Every supported platform also plays here without downloading.'}
    Open <a href="#platforms">Platforms</a> to see the options for each system.</p></div>`;

RENDER.platforms=async()=>{
  const rows=await j('/api/platforms').catch(()=>[]);
  const badge=k=>`<span class="pill">${esc(k)}</span>`;
  $('#page').innerHTML=`<div class="card"><h3>Platforms</h3>
    <p class="help">What ROMarr can request, and how each one plays on this
      install. Disc platforms are included: nine of them run in the browser on
      a stock RomM, and the rest stream from a stream server.</p>
    <table><thead><tr><th>Platform</th><th>Media</th><th>Plays</th>
      <th>Ceiling</th><th>Extensions</th></tr></thead><tbody>
    ${rows.map(p=>`<tr>
      <td>${esc(p.name)}<div style="color:var(--dim);font-size:12px">${esc(p.slug)}</div></td>
      <td>${badge(p.media)}</td>
      <td>${(p.play_routes||[]).map(badge).join(' ')}</td>
      <td style="white-space:nowrap">${p.max_size_mb>=1024
          ? (p.max_size_mb/1024).toFixed(0)+' GB' : p.max_size_mb+' MB'}</td>
      <td style="color:var(--dim);font-size:12px">${esc((p.extensions||[]).join(' '))}</td>
    </tr>`).join('')}
    </tbody></table></div>`;
};

// --- Blocklist -------------------------------------------------------------
// Every other *arr shows you a list of blocked releases. This shows why each
// one is blocked, which is the only form of the answer anybody can act on.
RENDER.blocklist=async()=>{
  const d=await j('/api/v1/blocklist').catch(()=>({items:[]}));
  const items=d.items||[];
  const when=t=>t?new Date(t*1000).toLocaleString():'—';
  $('#page').innerHTML='<div class="card"><h3>Blocklist '
    +'<span class="help" style="margin-left:8px">'+items.length+'</span></h3>'
    +'<p class="help">Releases ROMarr will never take again. Each carries the '
    +'reason it was blocked, so lifting one is a decision rather than a guess.</p>'
    +(items.length
      ?'<table><thead><tr><th>Release</th><th>Indexer</th><th>Reason</th>'
       +'<th>Blocked</th><th></th></tr></thead><tbody>'
       +items.map(i=>'<tr><td><b>'+esc(i.title||'(untitled)')+'</b>'
         +'<div class="help" style="margin:2px 0 0;font-size:11px">'+esc(i.id)+'</div></td>'
         +'<td>'+esc(i.indexer||'—')+'</td>'
         +'<td>'+esc(i.reason||'—')+'</td>'
         +'<td style="white-space:nowrap">'+esc(when(i.blocked_at))+'</td>'
         +'<td><button class="mini" data-un="'+esc(i.id)+'">Unblock</button></td></tr>').join('')
       +'</tbody></table>'
      :'<div class="empty-cat"><b>Nothing blocked</b>'
       +'A release lands here when a download fails or you reject it.</div>')
    +'</div>';
  $('#page').querySelectorAll('button[data-un]').forEach(b=>b.onclick=async()=>{
    b.disabled=true;
    const d=await j('/api/v1/blocklist/'+encodeURIComponent(b.dataset.un),{method:'DELETE'}).catch(()=>({}));
    if(d.message) toast(d.message);
    refreshCounts();
    RENDER.blocklist();
  });
};

// --- Connections -----------------------------------------------------------
RENDER.connections=async()=>{
  const [schema,cfg]=await Promise.all([
    j('/api/v1/connection/schema').catch(()=>({types:[]})),
    j('/api/v1/config').catch(()=>({}))]);
  const conns=await j('/api/v1/connection').catch(()=>({items:[]}));
  const have=conns.items||[];
  const types=schema.list||schema.types||[];
  $('#page').innerHTML='<div class="card"><h3>Connections</h3>'
    +'<p class="help">Where ROMarr tells you what it did. A grab notification '
    +'carries the reasons the release was chosen, not just its name.</p>'
    +(have.length
      ?'<table><thead><tr><th>Name</th><th>Type</th><th>Events</th><th></th></tr></thead><tbody>'
       +have.map((c,i)=>'<tr><td><b>'+esc(c.name||c.type)+'</b></td>'
         +'<td><span class="pill">'+esc(c.type)+'</span></td>'
         +'<td>'+esc((c.events||['all']).join(', '))+'</td>'
         +'<td style="text-align:right"><div class="rowact">'
         +'<button data-cedit="'+i+'">Edit</button></div></td></tr>').join('')
       +'</tbody></table>'
      :'<div class="empty-cat"><b>No connections yet</b>Add one — this is '
       +'where the Discord webhook goes.</div>')
    +'<div class="row" style="margin-top:14px">'
    +'<button class="btn" id="c-add">Add Connection</button>'
    +'<button class="btn ghost" id="ctest">Send a test notification</button>'
    +'<span id="ctestmsg" class="help" style="margin:0"></span></div></div>'

    +'<div class="card"><h3>Available providers</h3>'
    +'<div class="pgrid">'+types.map(t=>
      '<div class="pcard"><h4>'+esc(t.label)+'</h4>'
      +'<div class="desc">'+esc(t.help)+'</div>'
      +'<div class="meta">'+(t.fields||[]).map(f=>'<span class="pill">'+esc(f)+'</span>').join(' ')+'</div>'
      +'</div>').join('')+'</div></div>';

  $('#c-add').onclick=()=>addItem('connection');
  document.querySelectorAll('[data-cedit]').forEach(b=>b.onclick=()=>
    editItem('connection', have[Number(b.dataset.cedit)]));
  $('#ctest').onclick=async()=>{
    const m=$('#ctestmsg'); m.textContent='Sending…';
    const r=await fetch('/api/v1/connection/test',{method:'POST',
      headers:{'Content-Type':'application/json'},body:'{}'});
    const d=await r.json();
    const res=d.results||[];
    m.textContent = res.length
      ? res.map(x=>x.name+': '+(x.ok?'delivered':'failed')).join(' · ')
      : 'No connections configured.';
  };
};

RENDER.emulators=async()=>{
  const version=pageVersion;
  const current=()=>version===pageVersion && activePage==='emulators';
  let offset=0, query='', mode='projects', hostPlatform='', systemFamily='', request=0, inspection=0;
  $('#page').innerHTML=`<div class="card" style="border:1px solid #3b82f6;"><h3>Cartridge &amp; Plug-and-Play Setup</h3>
    <p>Turnkey integration between ROMarr and Cartridge. Auto-install the Cartridge Player, launch it directly, or configure all emulators with one click.</p>
    <div class="row">
      <button class="btn" id="cartridge-auto-install">Auto-Install Cartridge (Windows)</button>
      <button class="btn ghost" id="cartridge-launch">Launch Cartridge</button>
      <button class="btn ghost" id="cartridge-pnp">Plug &amp; Play Setup (All Emulators)</button>
      <a class="btn ghost" href="https://github.com/BlizzHacker/Cartridge/releases" target="_blank" rel="noopener">Cartridge for Android (APK)</a>
      <a class="btn ghost" href="https://apps.microsoft.com/detail/9MXC51W17LH4" target="_blank" rel="noopener">Cartridge for Xbox</a>
    </div>
    <pre id="cartridge-status-result" role="status" style="margin-top:8px;"></pre></div>
    <div class="row" id="emu-tabs" style="margin:8px 0 12px 0;gap:6px;flex-wrap:wrap;">
      <button class="btn" data-emu-tab="hub">Emulators</button>
      <button class="btn ghost" data-emu-tab="systems">Systems &amp; Presets</button>
      <button class="btn ghost" data-emu-tab="storefronts">PC Storefronts</button>
      <button class="btn ghost" data-emu-tab="runners">Server Runners (Wine &amp; Proxmox VM)</button>
    </div>
    <div id="emu-panel-systems" style="display:none;">
      <div class="card"><h3>Systems &amp; Out-of-the-Box Presets</h3>
        <p>Choose your preferred emulator per system, configure or auto-find your BIOS/saves/emulator folders, and apply ready-to-play configs.</p>
        <div class="row" style="flex-wrap:wrap;gap:6px;">
          <input id="dir-bios" placeholder="BIOS / Firmware folder" aria-label="BIOS directory" style="min-width:220px;">
          <input id="dir-saves" placeholder="Saves folder" aria-label="Saves directory" style="min-width:200px;">
          <input id="dir-emus" placeholder="Emulators folder" aria-label="Emulators directory" style="min-width:200px;">
          <button class="btn ghost" id="dir-save">Save Folders</button>
          <button class="btn" id="dir-autofind">Auto-Find Emulators &amp; BIOS</button>
        </div>
        <div class="row" style="margin-top:8px;flex-wrap:wrap;gap:6px;">
          <select id="sys-quality" aria-label="Preset quality">
            <option value="recommended">Recommended Preset</option>
            <option value="performance">Performance Preset</option>
            <option value="high_res">High-Res (4K) Preset</option>
            <option value="handheld">Handheld / Crisp Pixels</option>
          </select>
          <input id="sys-filter" type="search" placeholder="Filter 33 systems (e.g. ps2, switch, xbox)" aria-label="Filter systems">
          <button class="btn ghost" id="sys-refresh">Refresh</button>
        </div>
        <div id="sys-readiness-list" class="pgrid" style="margin-top:10px;"></div>
        <pre id="sys-sf-status" role="status" style="margin-top:8px;"></pre></div>
    </div>
    <div id="emu-panel-storefronts" style="display:none;">
      <div class="card"><h3>PC Storefronts (GOG · Epic · Steam · Battle.net · EA · Ubisoft · Amazon)</h3>
        <p>Connect your PC game launchers to browse, install, and launch your owned PC games directly from ROMarr.</p>
        <div id="sf-list" class="pgrid" style="margin-top:8px;"></div>
        <div id="sf-auth-box" style="margin-top:8px;"></div>
        <div id="sf-games-list" class="pgrid" style="margin-top:10px;"></div>
        <pre id="sf-status" role="status" style="margin-top:8px;"></pre></div>
    </div>
    <div id="emu-panel-runners" style="display:none;">
      <div class="card"><h3>Linux Wine / Proton Runner</h3>
        <p>Create isolated Wine/Proton/umu-launcher prefixes with out-of-the-box DXVK, VKD3D, and launcher recipes for Windows games on Linux servers.</p>
        <div class="row" style="flex-wrap:wrap;gap:6px;">
          <input id="wine-prefix-name" placeholder="Prefix name (e.g. battlenet-main)">
          <select id="wine-recipe" aria-label="Wine recipe">
            <option value="generic">Standard Windows Game (DXVK + VKD3D)</option>
            <option value="gog">GOG Windows Games</option>
            <option value="epic">Epic Games Store</option>
            <option value="battlenet">Battle.net Desktop Agent</option>
            <option value="ea">EA App</option>
          </select>
          <button class="btn" id="wine-create-btn">Create Prefix</button>
          <button class="btn ghost" id="wine-refresh-btn">Check Host Wine Status</button>
        </div>
        <pre id="wine-status-out" role="status" style="margin-top:8px;"></pre></div>
      <div class="card"><h3>Proxmox VE Windows Gaming VM Controller</h3>
        <p>Connect to your Proxmox VE host to list, start, stop, or clone a Windows Gaming VM template on demand.</p>
        <div class="row" style="flex-wrap:wrap;gap:6px;">
          <input id="pve-host" placeholder="Proxmox host (e.g. 192.168.0.5)">
          <input id="pve-node" placeholder="Node (e.g. slimmer)">
          <input id="pve-token-id" placeholder="Token ID (user@pam!romarr)">
          <input id="pve-token-secret" type="password" placeholder="Token Secret">
          <button class="btn" id="pve-list-btn">List VMs</button>
        </div>
        <div id="pve-vm-list" class="pgrid" style="margin-top:10px;"></div>
        <pre id="pve-status-out" role="status" style="margin-top:8px;"></pre></div>
    </div>
    <div id="emu-panel-hub">
    <div class="card"><h3>Emulator Hub</h3>
    <p>Find an emulator, check its setup guide, then add your games. Install buttons install on the
    <b>ROMarr host</b>. Use the upstream downloads on a different gaming device.</p>
    <p class="help">Free and noncommercial projects are included. Each project keeps its own terms.
    Experimental projects and forks can have limited compatibility. A catalog entry is not a gameplay test.</p>
    <div class="row"><select id="emu-mode" aria-label="Catalog"><option value="projects">Emulators and tools</option>
    <option value="cores">RetroArch cores</option><option value="resources">Sources and references</option></select>
    <select id="emu-family" aria-label="System family"><option value="">All system families (2,090)</option><option value="Nintendo">Nintendo (957)</option><option value="Classic Computers">Classic Computers (310)</option><option value="Tools & Compatibility">Tools &amp; Compatibility (198)</option><option value="PlayStation">PlayStation (166)</option><option value="Multi-System & Frontends">Multi-System &amp; Frontends (136)</option><option value="Sega">Sega (114)</option><option value="Atari">Atari (72)</option><option value="Arcade & Neo Geo">Arcade &amp; Neo Geo (50)</option><option value="Mobile & Handheld">Mobile &amp; Handheld (48)</option><option value="Xbox">Xbox (39)</option></select>
    <select id="emu-host" aria-label="Emulator device"><option value="">All devices &amp; builds</option><option value="windows">Windows (321)</option><option value="linux">Linux (276)</option><option value="macos">macOS (199)</option><option value="web">Web / Browser (135)</option><option value="android">Android (133)</option><option value="ios">iOS (44)</option><option value="source">Source / Build from Repo (979)</option><option value="external">External / Classic Sites (490)</option></select>
    <input id="emu-search" type="search" placeholder="Search name, system, license or source" aria-label="Search emulators">
    <button class="btn" id="emu-find">Search</button></div>
    <p><a href="https://emulation.gametechwiki.com/index.php/Main_Page" target="_blank" rel="noopener">Emulation General Wiki</a>
    · <a href="https://docs.libretro.com/" target="_blank" rel="noopener">RetroArch setup and core guides</a>
    · <a href="#hub">ROM Hub plugins for Minerva, Internet Archive and other sources</a></p>
    <div id="emu-count" role="status"></div><div class="row"><button class="btn ghost" id="emu-prev">Previous</button>
    <button class="btn ghost" id="emu-next">Next</button><button class="btn ghost" id="core-config">Prepare RetroArch folders</button></div>
    <pre id="core-config-result" role="status"></pre></div>
    <div id="emu-cards" class="pgrid"></div>
    </div>
    <div class="card"><h3>Inspect a file with your security lab</h3>
      <p class="help">Enter a file path visible to ROMarr and MWM. Arkana copies the selected
      file to your configured analysis lab. Follow its job in MWM.</p>
      <div class="row"><input id="lab-path" placeholder="Full path to the file">
      <button class="btn ghost" data-inspect="mwm">Inspect with MWM</button>
      <button class="btn ghost" data-inspect="arkana">Send to Arkana</button></div>
      <pre id="lab-result" role="status"></pre></div>`;
  const load=async()=>{
    const serial=++request;
    $('#emu-count').textContent='Loading catalog…';
    try{
      const d=await j('/api/v1/emulators'+(mode==='cores'?'/cores':mode==='resources'?'/resources':'')+'?q='+encodeURIComponent(query)+'&host_platform='+encodeURIComponent(hostPlatform)+'&system_family='+encodeURIComponent(systemFamily)+'&offset='+offset);
      if(!current()||serial!==request)return;
      if(d.error)throw new Error(d.error);
      $('#emu-count').textContent=d.total+' matches · '+d.available+' catalog entries · showing '+(d.total?offset+1:0)+'–'+Math.min(offset+d.items.length,d.total)+' · snapshot '+d.verified_date;
      $('#emu-prev').disabled=offset===0;$('#emu-next').disabled=offset+d.items.length>=d.total;
      $('#emu-cards').innerHTML=d.items.map(item=>mode==='resources'?`<div class="card">
        <h3>${esc(item.name)}</h3><p class="help">${esc(item.category)}</p><p>${esc(item.description||'')}</p>
        <div class="row">${item.url?'<a class="btn ghost" href="'+esc(item.url)+'" target="_blank" rel="noopener">Open resource</a>':'<span class="help">Link not verified yet.</span>'}
        ${item.category==='source'?'<a class="btn ghost" href="#hub">Find ROM Hub plugins</a>':''}</div>
        <p class="help">External resource. Availability, access and terms are set by its operator.</p></div>`:mode==='cores'?`<div class="card">
        <h3>${esc(item.name)}</h3><p>${esc(item.systems)}</p><p class="help">${esc(item.description)}</p>
        <p>${esc(item.license)} · ${item.installed?'Installed':'Not installed'}</p>
        <p class="help">${item.firmware.length+' firmware entries. Required files are checked before setup; game compatibility still depends on the core.'}</p>
        <div class="row"><button class="btn" data-core="${esc(item.id)}">Install host core</button>
        <button class="btn ghost" data-ready="${esc(item.id)}">Check firmware</button>
        <a class="btn ghost" href="${esc(item.source)}" target="_blank" rel="noopener">Core details</a></div>
        <pre data-assets="${esc(item.id)}" role="status"></pre></div>`:`<div class="card">
        <h3>${esc(item.name)}</h3><p>${item.system_family?('<b>'+esc(item.system_family)+'</b> · '):''}${esc(item.systems)}</p><p class="help">${esc(item.description||'')}</p>
        <p class="help">${esc(item.license||'See upstream terms')} · ${esc(item.provider||'website')}${item.fork?' · fork':''}${(item.host_platforms&&item.host_platforms.length)?' · '+esc(item.host_platforms.join(', ')):''}</p>
        <p class="help">${item.installed.length?'Installed '+esc(item.installed.join(', ')):'Open the setup guide or check a host release.'}</p>
        <div class="row"><button class="btn" data-autoinstall="${esc(item.id)}">Auto-Install</button>
        <a class="btn ghost" href="${esc(item.website)}" target="_blank" rel="noopener">Source / downloads</a>
        <a class="btn ghost" href="${esc(item.guide)}" target="_blank" rel="noopener">Setup guide</a>
        ${item.managed_releases?`<button class="btn ghost" data-release="${esc(item.id)}">Check release</button><button class="btn ghost" data-forks="${esc(item.id)}">Browse forks</button>`:''}</div>
        ${item.flatpak?'<p><a href="'+esc(item.flatpak)+'" target="_blank" rel="noopener">Flatpak for Linux / SteamOS</a></p>':''}
        <div data-assets="${esc(item.id)}" role="status"></div><div data-fork-list="${esc(item.id)}"></div></div>`).join('');
      document.querySelectorAll('[data-autoinstall]').forEach(button=>button.onclick=async()=>{
        button.disabled=true;
        const id=button.dataset.autoinstall, output=document.querySelector('[data-assets="'+id+'"]');
        output.textContent='Auto-installing '+id+' for this host…';
        try{
          const res=await j('/api/v1/emulators/auto-install',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});
          if(!current()||serial!==request)return;
          if(res.error)throw new Error(res.error);
          output.textContent=res.ok?('Installed via '+(res.method||'portable')+(res.binary?' → '+res.binary:res.path?' → '+res.path:'')):(res.note||'Manual download needed.');
        }catch(error){if(current()&&serial===request)output.textContent=error.message;}
        finally{if(current())button.disabled=false;}
      });
      document.querySelectorAll('[data-release]').forEach(button=>button.onclick=async()=>{
        button.disabled=true;
        const id=button.dataset.release, output=document.querySelector('[data-assets="'+id+'"]');
        output.textContent='Checking the project release…';
        try{
          const release=await j('/api/v1/emulators/release?id='+encodeURIComponent(id));
          if(!current()||serial!==request)return;
          if(release.error)throw new Error(release.error);
          const assets=(release.assets||[]).filter(a=>a.installable);
          output.innerHTML='<p>'+esc((release.tag||'')+(release.note?' · '+release.note:''))+'</p>'
            +(assets.length?assets.map((a,i)=>'<p><button class="mini" data-install="'+i+'">Install '+esc(a.name)+'</button> · '+Math.ceil(a.bytes/1048576)+' MB</p>').join('')
              :'<p class="help">No publisher-SHA-256 portable build matches this host. Open Source / downloads for other packages.</p>');
          output.querySelectorAll('[data-install]').forEach(install=>install.onclick=async()=>{
            const a=assets[Number(install.dataset.install)];
            install.disabled=true;
            const status=document.createElement('p');status.role='status';status.textContent='Downloading, verifying and scanning…';output.append(status);
            try{
              const result=await j('/api/v1/emulators/install',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id,asset:a.name,sha256:a.sha256})});
              if(!current()||serial!==request)return;
              if(result.error)throw new Error(result.error);
              status.textContent='Installed in '+result.path+'. Open the setup guide and add your game folders.';
            }catch(error){if(current()&&serial===request)status.textContent=error.message;}
            finally{if(current())install.disabled=false;}
          });
        }catch(error){if(current()&&serial===request)output.textContent=error.message;}
        finally{if(current())button.disabled=false;}
      });
      document.querySelectorAll('[data-forks]').forEach(button=>{
        let next=1;
        button.onclick=async()=>{
          button.disabled=true;
          const output=document.querySelector('[data-fork-list="'+button.dataset.forks+'"]');
          try{
            const result=await j('/api/v1/emulators/forks?id='+encodeURIComponent(button.dataset.forks)+'&page='+next);
            if(!current()||serial!==request)return;
            if(result.error)throw new Error(result.error);
            output.insertAdjacentHTML('beforeend','<p>'+result.items.map(x=>'<a href="'+esc(x.website)+'" target="_blank" rel="noopener">'+esc(x.repo)+'</a>').join('<br>')+'</p>');
            next++;button.textContent=result.has_next?'More forks':'All returned forks shown';
            button.disabled=!result.has_next;
          }catch(error){if(current()&&serial===request){output.textContent=error.message;button.disabled=false;}}
          if(current()&&button.textContent==='More forks')button.disabled=false;
        };
      });
      document.querySelectorAll('[data-core],[data-ready]').forEach(button=>button.onclick=async()=>{
        button.disabled=true;
        const id=button.dataset.core||button.dataset.ready, output=document.querySelector('[data-assets="'+id+'"]');
        output.textContent=button.dataset.core?'Downloading and checking the official buildbot core…':'Checking firmware files…';
        try{
          const result=await j('/api/v1/emulators/cores/'+(button.dataset.core?'install':'readiness')+(button.dataset.core?'':'?id='+encodeURIComponent(id)),
            button.dataset.core?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})}:undefined);
          if(!current()||serial!==request)return;
          output.textContent=JSON.stringify(result,null,2);
        }catch(error){if(current()&&serial===request)output.textContent=error.message;}
        finally{if(current())button.disabled=false;}
      });
    }catch(error){if(current()&&serial===request)$('#emu-count').textContent=error.message;}
  };
  const search=()=>{query=$('#emu-search').value;offset=0;load();};
  $('#emu-find').onclick=search;
  $('#emu-search').onkeydown=e=>{if(e.key==='Enter')search();};
  $('#emu-mode').onchange=()=>{mode=$('#emu-mode').value;$('#emu-host').disabled=mode!=='projects';if($('#emu-family'))$('#emu-family').disabled=mode!=='projects';search();};
  $('#emu-host').onchange=()=>{hostPlatform=$('#emu-host').value;search();};
  if($('#emu-family'))$('#emu-family').onchange=()=>{systemFamily=$('#emu-family').value;search();};
  $('#emu-prev').onclick=()=>{offset=Math.max(0,offset-60);load();};
  $('#emu-next').onclick=()=>{offset+=60;load();};
  $('#core-config').onclick=async()=>{
    const result=await j('/api/v1/emulators/cores/configure',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
    if(current())$('#core-config-result').textContent=JSON.stringify(result,null,2);
  };
  $('#cartridge-auto-install').onclick=async()=>{
    const out=$('#cartridge-status-result');out.textContent='Downloading and verifying Cartridge Player…';
    try{
      const res=await j('/api/v1/cartridge/install',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
      if(current())out.textContent=JSON.stringify(res,null,2);
    }catch(err){if(current())out.textContent='Install error: '+err.message;}
  };
  $('#cartridge-launch').onclick=async()=>{
    const out=$('#cartridge-status-result');out.textContent='Launching Cartridge Player…';
    try{
      const res=await j('/api/v1/cartridge/launch',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
      if(current())out.textContent=JSON.stringify(res,null,2);
    }catch(err){if(current())out.textContent='Launch error: '+err.message;}
  };
  $('#cartridge-pnp').onclick=async()=>{
    const out=$('#cartridge-status-result');out.textContent='Configuring Plug & Play emulators and system paths…';
    try{
      const res=await j('/api/v1/emulators/plug-and-play',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
      if(current())out.textContent=JSON.stringify(res,null,2);
    }catch(err){if(current())out.textContent='Plug & Play error: '+err.message;}
  };
  document.querySelectorAll('[data-inspect]').forEach(button=>button.onclick=async()=>{
    const inspectVersion=++inspection;
    button.disabled=true;
    const output=$('#lab-result');output.textContent='Contacting your lab…';
    try{
      const result=await j('/api/v1/security/inspect',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({path:$('#lab-path').value,engine:button.dataset.inspect})});
      if(current()&&inspectVersion===inspection)output.textContent=JSON.stringify(result,null,2);
    }catch(error){if(current()&&inspectVersion===inspection)output.textContent=error.message;}
    finally{if(current())button.disabled=false;}
  });
  let cachedSystems=[];
  const renderSystemCards=()=>{
    const sysBox=$('#sys-readiness-list'), out=$('#sys-sf-status');
    if(!sysBox)return;
    const f=(($('#sys-filter')&&$('#sys-filter').value)||'').trim().toLowerCase();
    const list=cachedSystems.filter(s=>!f||(s.system_name+' '+s.platform+' '+(s.selected_emulator||'')).toLowerCase().includes(f));
    sysBox.innerHTML=list.map(s=>{
      const opts=(s.available_emulators||[]).map(e=>`<option value="${esc(e.id)}"${e.id===s.selected_emulator?' selected':''}>${esc(e.label)}</option>`).join('');
      const biosNote=(s.bios&&s.bios.missing&&s.bios.missing.length)?(' · Missing BIOS: '+s.bios.missing.join(', ')):'';
      return `<div class="card"><strong>${esc(s.system_name)}</strong>
        <p class="help">${esc(s.status)}${esc(biosNote)}</p>
        <div class="row" style="flex-wrap:wrap;gap:6px;">
          <select data-emu-pick="${esc(s.platform)}" aria-label="Emulator for ${esc(s.system_name)}">${opts}</select>
          <button class="btn" data-setup-sys="${esc(s.platform)}">Setup &amp; Configure</button>
        </div></div>`;
    }).join('');
    sysBox.querySelectorAll('[data-setup-sys]').forEach(btn=>btn.onclick=async()=>{
      btn.disabled=true;
      const plat=btn.dataset.setupSys;
      const pick=sysBox.querySelector('[data-emu-pick="'+plat+'"]');
      const emu=pick?pick.value:'';
      out.textContent='Installing & configuring '+plat+(emu?' ('+emu+')':'')+'…';
      try{
        const res=await j('/api/v1/systems/setup',{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({platform:plat,emulator:emu,quality:$('#sys-quality').value})});
        if(current()){out.textContent=JSON.stringify(res,null,2);await loadSystemsAndStorefronts();}
      }catch(e){if(current())out.textContent='Setup error: '+e.message;}
      finally{if(current())btn.disabled=false;}
    });
  };
  const loadSystemsAndStorefronts=async()=>{
    const sysBox=$('#sys-readiness-list'), sfBox=$('#sf-list'), out=$('#sys-sf-status');
    if(!sysBox||!sfBox)return;
    try{
      const [sysData,sfData]=await Promise.all([j('/api/v1/systems/readiness'),j('/api/v1/storefronts')]);
      if(!current())return;
      cachedSystems=sysData.systems||[];
      if(sysData.directories){
        if($('#dir-bios'))$('#dir-bios').value=sysData.directories.bios_dir||'';
        if($('#dir-saves'))$('#dir-saves').value=sysData.directories.saves_dir||'';
        if($('#dir-emus'))$('#dir-emus').value=sysData.directories.emulators_dir||'';
      }
      renderSystemCards();
      sfBox.innerHTML=(sfData.storefronts||[]).map(s=>`<div class="card"><strong>${esc(s.name)}</strong>
        <p class="help">${s.authenticated?('Connected'+(s.account?' ('+esc(s.account)+')':'')):'Not connected'} · ${s.local_installed_count||0} local</p>
        <div class="row"><button class="btn ghost" data-sf-auth="${esc(s.store)}">Connect</button>
        <button class="btn ghost" data-sf-games="${esc(s.store)}">Games</button></div></div>`).join('');
      sfBox.querySelectorAll('[data-sf-auth]').forEach(btn=>btn.onclick=async()=>{
        const store=btn.dataset.sfAuth, box=$('#sf-auth-box');
        try{
          const info=await j('/api/v1/storefronts/auth-url?store='+encodeURIComponent(store));
          if(!current())return;
          if(box){
            const isSteam=store==='steam';
            box.innerHTML=`<div class="card"><strong>Connect ${esc(store.toUpperCase())}</strong>
              <p class="help">${esc(info.instructions||'')}</p>
              <div class="row" style="flex-wrap:wrap;gap:6px;">
                ${info.url?`<a class="btn ghost" href="${esc(info.url)}" target="_blank" rel="noopener">Open Login Page ↗</a>`:''}
                ${isSteam?'<input id="sf-steam-id" placeholder="17-digit SteamID64"><input id="sf-api-key" placeholder="Steam Web API Key">'
                  :'<input id="sf-code-in" placeholder="Paste authorizationCode or redirect URL" style="min-width:280px;">'}
                <button class="btn" id="sf-auth-submit">Save &amp; Connect</button>
              </div></div>`;
            $('#sf-auth-submit').onclick=async()=>{
              out.textContent='Connecting '+store+'…';
              const payload=isSteam?{store,steam_id:$('#sf-steam-id').value,api_key:$('#sf-api-key').value}
                :{store,code:$('#sf-code-in').value,url:$('#sf-code-in').value};
              try{
                const res=await j('/api/v1/storefronts/auth',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
                if(current()){out.textContent=JSON.stringify(res,null,2);box.innerHTML='';await loadSystemsAndStorefronts();}
              }catch(err){if(current())out.textContent='Auth error: '+err.message;}
            };
          }
        }catch(e){if(current())out.textContent=e.message;}
      });
      sfBox.querySelectorAll('[data-sf-games]').forEach(btn=>btn.onclick=async()=>{
        const gBox=$('#sf-games-list');
        if(gBox)gBox.innerHTML='<p class="help">Loading '+esc(btn.dataset.sfGames)+' library…</p>';
        try{
          const g=await j('/api/v1/storefronts/games?store='+encodeURIComponent(btn.dataset.sfGames));
          if(!current())return;
          const rows=g.games||[];
          out.textContent=btn.dataset.sfGames.toUpperCase()+': '+rows.length+' games ('+(g.installed||0)+' installed)';
          if(gBox){
            gBox.innerHTML=rows.slice(0,24).map(item=>`<div class="card"><strong>${esc(item.title)}</strong>
              <p class="help">${esc(item.store)} · ${item.installed?'Installed':'Cloud library'}</p>
              <div class="row">
                <button class="btn" data-sf-play="${esc(item.store)}" data-app-id="${esc(item.app_id)}">Play</button>
                <button class="btn ghost" data-sf-inst="${esc(item.store)}" data-app-id="${esc(item.app_id)}">Install</button>
              </div></div>`).join('')||'<p class="help">No games found yet.</p>';
            gBox.querySelectorAll('[data-sf-play]').forEach(pb=>pb.onclick=async()=>{
              out.textContent='Launching '+pb.dataset.appId+'…';
              try{
                const r=await j('/api/v1/storefronts/launch',{method:'POST',headers:{'Content-Type':'application/json'},
                  body:JSON.stringify({store:pb.dataset.sfPlay,app_id:pb.dataset.appId})});
                if(current())out.textContent=JSON.stringify(r,null,2);
              }catch(e){if(current())out.textContent='Launch error: '+e.message;}
            });
            gBox.querySelectorAll('[data-sf-inst]').forEach(ib=>ib.onclick=async()=>{
              out.textContent='Installing '+ib.dataset.appId+'…';
              try{
                const r=await j('/api/v1/storefronts/install',{method:'POST',headers:{'Content-Type':'application/json'},
                  body:JSON.stringify({store:ib.dataset.sfInst,app_id:ib.dataset.appId})});
                if(current())out.textContent=JSON.stringify(r,null,2);
              }catch(e){if(current())out.textContent='Install error: '+e.message;}
            });
          }
        }catch(e){if(current())out.textContent=e.message;}
      });
    }catch(e){if(current()&&out)out.textContent='Could not load systems/storefronts: '+e.message;}
  };
  if($('#sys-filter'))$('#sys-filter').oninput=renderSystemCards;
  if($('#sys-refresh'))$('#sys-refresh').onclick=loadSystemsAndStorefronts;
  if($('#dir-save'))$('#dir-save').onclick=async()=>{
    const out=$('#sys-sf-status');
    try{
      const r=await j('/api/v1/systems/directories',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({bios_dir:$('#dir-bios').value,saves_dir:$('#dir-saves').value,emulators_dir:$('#dir-emus').value})});
      if(current()){out.textContent='Saved folders.\n'+JSON.stringify(r.directories,null,2);await loadSystemsAndStorefronts();}
    }catch(e){if(current())out.textContent=e.message;}
  };
  if($('#dir-autofind'))$('#dir-autofind').onclick=async()=>{
    const out=$('#sys-sf-status');out.textContent='Scanning folders for emulators and BIOS files…';
    try{
      const r=await j('/api/v1/systems/autofind',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
      if(current()){out.textContent=JSON.stringify(r,null,2);await loadSystemsAndStorefronts();}
    }catch(e){if(current())out.textContent=e.message;}
  };
  const loadWineStatus=async()=>{
    const out=$('#wine-status-out');if(!out)return;
    try{const r=await j('/api/v1/backends/wine/status');if(current())out.textContent=JSON.stringify(r,null,2);}
    catch(e){if(current())out.textContent=e.message;}
  };
  if($('#wine-refresh-btn'))$('#wine-refresh-btn').onclick=loadWineStatus;
  if($('#wine-create-btn'))$('#wine-create-btn').onclick=async()=>{
    const out=$('#wine-status-out');out.textContent='Provisioning Wine/Proton prefix…';
    try{
      const r=await j('/api/v1/backends/wine/prefix',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({name:$('#wine-prefix-name').value,recipe:$('#wine-recipe').value})});
      if(current())out.textContent=JSON.stringify(r,null,2);
    }catch(e){if(current())out.textContent='Wine prefix error: '+e.message;}
  };
  if($('#pve-list-btn'))$('#pve-list-btn').onclick=async()=>{
    const out=$('#pve-status-out'), listBox=$('#pve-vm-list');
    const creds=()=>({host:$('#pve-host').value,node:$('#pve-node').value,token_id:$('#pve-token-id').value,token_secret:$('#pve-token-secret').value});
    out.textContent='Querying Proxmox VE VMs…';
    try{
      const r=await j('/api/v1/backends/proxmox/vm',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...creds(),action:'list'})});
      if(!current())return;
      out.textContent='Found '+(r.vms||[]).length+' VMs on '+$('#pve-node').value;
      if(listBox){
        listBox.innerHTML=(r.vms||[]).map(v=>`<div class="card"><strong>${esc(v.name)} (VM ${esc(v.vmid)})</strong>
          <p class="help">${esc(v.status)}${v.template?' · template':''} · ${esc(v.cpus||0)} vCPU</p>
          <div class="row">
            <button class="btn" data-pve-op="start" data-vmid="${esc(v.vmid)}">Start VM</button>
            <button class="btn ghost" data-pve-op="stop" data-vmid="${esc(v.vmid)}">Shutdown</button>
          </div></div>`).join('')||'<p class="help">No QEMU VMs found on this node.</p>';
        listBox.querySelectorAll('[data-pve-op]').forEach(b=>b.onclick=async()=>{
          out.textContent='Sending '+b.dataset.pveOp+' to VM '+b.dataset.vmid+'…';
          try{
            const res=await j('/api/v1/backends/proxmox/vm',{method:'POST',headers:{'Content-Type':'application/json'},
              body:JSON.stringify({...creds(),action:b.dataset.pveOp,vmid:Number(b.dataset.vmid)})});
            if(current())out.textContent=JSON.stringify(res,null,2);
          }catch(err){if(current())out.textContent=err.message;}
        });
      }
    }catch(e){if(current())out.textContent='Proxmox error: '+e.message;}
  };
  document.querySelectorAll('[data-emu-tab]').forEach(btn=>btn.onclick=()=>{
    const tab=btn.dataset.emuTab;
    document.querySelectorAll('[data-emu-tab]').forEach(b=>b.className=b===btn?'btn':'btn ghost');
    ['hub','systems','storefronts','runners'].forEach(k=>{const p=$('#emu-panel-'+k);if(p)p.style.display=k===tab?'':'none';});
    if(tab==='runners')loadWineStatus();
  });
  await Promise.all([load(),loadSystemsAndStorefronts()]);
};

// --- Metadata --------------------------------------------------------------
RENDER.metadata=async()=>{
  const version=pageVersion;
  const current=()=>version===pageVersion && location.hash==='#metadata';
  $('#page').innerHTML='<div class="empty">Loading metadata settings…</div>';
  const [mine,schema]=await Promise.all([
    fetch('/api/v1/metadataprovider').then(r=>{
      if(!r.ok) throw new Error('Could not load providers');
      return r.json();
    }).then(r=>{
      if(!Array.isArray(r?.items) || typeof r.revision!=='string' || !r.revision)
        throw new Error('Invalid provider response');
      return r;
    }).catch(()=>null),
    j('/api/v1/metadata/schema').catch(()=>({providers:[]}))
  ]);
  if(!current()) return;
  // Do not confuse a failed fetch with a provider change.
  const providerVerified=!!mine;
  if(providerVerified){
    if(mine.revision!==metadataProviderRevision) metadataInvalidate();
    metadataProviderRevision=mine.revision;
  }
  $('#page').innerHTML='<div class="card"><h3>Configured providers</h3>'
    +'<p class="help"><b>This is where the keys go.</b> Add RAWG (a free key) '
    +'or IGDB (a Twitch client id + bearer token) and lookups, Discover and '
    +'the Calendar light up.</p>'
    +'<div class="row" style="margin-bottom:10px">'
    +'<button class="btn" id="mp-add">Add Provider</button></div>'
    +(!providerVerified ? '<div class="empty">Unable to verify provider settings. '
      +'The previous Identify result is retained but hidden until they can be verified.</div>' : '')
    +(providerVerified && mine.items.length
      ?'<table><thead><tr><th>Name</th><th>Type</th><th>Enabled</th><th></th></tr></thead><tbody>'
        +mine.items.map((m,i)=>'<tr><td><b>'+esc(m.name||m.type)+'</b></td>'
          +'<td>'+esc(m.type)+'</td>'
          +'<td><span class="dot '+(m.enable!==false?'up':'down')+'"></span></td>'
          +'<td style="text-align:right"><div class="rowact">'
          +'<button data-mpedit="'+i+'">Edit</button></div></td></tr>').join('')
        +'</tbody></table>'
      :providerVerified ? '<div class="empty">No provider configured yet — covers, Discover and '
       +'the Calendar stay dark until one is.</div>' : '')
    +'</div>'
    +'<details class="adv"><summary>Advanced: Provider reference &amp; live filename lookup tester</summary>'
    +'<div class="card"><h3>What each provider needs</h3>'
    +'<p class="help">ROMarr looks a game up by its <b>DAT-verified name</b> when it '
    +'has one, and only falls back to parsing the filename when it does not. '
    +'Every result says which was used, because a cover matched from a guess '
    +'deserves less trust than one matched from a hash.</p>'
    +'<table><thead><tr><th>Provider</th><th>Needs</th><th>Notes</th></tr></thead><tbody>'
    +(schema.providers||[]).map(p=>'<tr><td><b>'+esc(p.label)+'</b></td>'
      +'<td>'+(p.fields||[]).map(f=>'<span class="pill">'+esc(f)+'</span>').join(' ')+'</td>'
      +'<td class="help" style="margin:0">'+esc(p.help)+'</td></tr>').join('')
    +'</tbody></table></div>'

    +'<div class="card"><h3>Try it</h3>'
    +'<p class="help">A live lookup against whatever you have configured.</p>'
    +'<div class="field"><label>Filename</label>'
    +'<input id="mfn" value="'+esc(metadataFilename)+'"></div>'
    +'<details><summary class="help">Look up by a verified dump\'s hashes (ScreenScraper)</summary>'
    +'<div class="row" style="gap:8px;flex-wrap:wrap">'
    +'<div class="field"><label>CRC</label><input id="mcrc" placeholder="8 hex"></div>'
    +'<div class="field"><label>MD5</label><input id="mmd5" placeholder="32 hex"></div>'
    +'<div class="field"><label>SHA-1</label><input id="msha1" placeholder="40 hex"></div>'
    +'</div></details>'
    +'<button class="mini accent" id="mgo">Identify</button>'
    +'<div id="mout" role="status" style="margin-top:12px"></div></div></details>';

  const input=$('#mfn'), output=$('#mout');
  const lookup=async()=>{
    if(!current() || !output.isConnected) return;
    metadataLookup?.abort();
    const filename=input.value.trim();
    metadataFilename=input.value;
    if(!filename){
      metadataLookup=null;
      output.textContent='Enter a filename to identify.';
      return;
    }
    const request=new AbortController();
    metadataLookup=request;
    output.textContent='Looking up...';
    let result, failed=false;
    try{
      const hashQuery=['crc','md5','sha1'].map(k=>{const v=($('#m'+k)?.value||'').trim().toLowerCase();
        return v?'&'+k+'='+encodeURIComponent(v):'';}).join('');
      result=await j('/api/v1/metadata/lookup?filename='
        +encodeURIComponent(filename)+hashQuery,{signal:request.signal});
      if(result?.error) throw new Error('Lookup returned an error');
    }catch(e){failed=true;}
    if(metadataLookup!==request) return;
    metadataLookup=null;
    if(current() && output.isConnected && input.value.trim()===filename){
      if(failed){
        if(metadataCachedFilename===filename) metadataInvalidate();
        output.textContent='Lookup failed. Click Identify to retry.';
      }else{
        output.innerHTML=metaResult(result);
        if(providerVerified && result?.found && result.title && result.matched_by){
          metadataCachedFilename=filename;
          metadataCachedResult=result;
        }else if(providerVerified && metadataCachedFilename===filename) metadataInvalidate();
      }
    }
  };
  input.oninput=()=>{
    metadataFilename=input.value;
    metadataLookup?.abort();
    metadataLookup=null;
    const filename=input.value.trim();
    if(!providerVerified)
      output.textContent='Provider settings unavailable. Click Identify to try a fresh lookup.';
    else if(filename && metadataCachedResult && metadataCachedFilename===filename)
      output.innerHTML=metaResult(metadataCachedResult);
    else output.textContent=filename
      ? 'Click Identify to run a lookup.' : 'Enter a filename to identify.';
  };
  input.onkeydown=e=>{
    if(e.key==='Enter'){e.preventDefault();lookup();}
  };
  $('#mgo').onclick=lookup;
  if(!providerVerified)
    output.textContent='Provider settings unavailable. Click Identify to try a fresh lookup.';
  else if(metadataCachedResult && metadataCachedFilename===input.value.trim())
    output.innerHTML=metaResult(metadataCachedResult);
  else lookup();
  $('#mp-add').onclick=()=>addItem('metadataprovider');
  document.querySelectorAll('[data-mpedit]').forEach(b=>b.onclick=()=>
    editItem('metadataprovider', mine.items[Number(b.dataset.mpedit)]));
};

const metaResult=d=>{
  if(!d||!d.matched_by) return '<div class="help">No answer.</div>';
  const badge = d.matched_by==='dat'
    ? '<span class="pill" style="background:var(--ok);color:#08210d">matched by DAT — exact</span>'
    : '<span class="pill">matched by filename — a guess</span>';
  return '<div class="pcard"><h4>'+esc(d.title||'Not identified')+'</h4>'
    +'<div class="meta">'+badge+(d.source?'<span class="pill">'+esc(d.source)+'</span>':'')+'</div>'
    +(d.summary?'<div class="desc">'+esc(d.summary)+'</div>':'')
    +(d.found?'':'<div class="help" style="margin:0">Configure a provider above to '
      +'turn this into a title, cover and description.</div>')+'</div>';
};

// --- Calendar --------------------------------------------------------------
// The Calendar reads YOUR library. It used to ask a metadata provider for a
// release schedule, which meant a fully-catalogued 166k-game install rendered
// "add a metadata provider with an API key" and nothing else, forever — while
// the library server sat there holding a release date, an added date and an
// updated date for every row. The provider calendar is still here, below the
// real one, for whoever has a key.
let CAL={view:'releases',month:'',day:''};

RENDER.calendar=async()=>{
  const version=pageVersion;
  const current=()=>activePage==='calendar'&&pageVersion===version;
  const view=ROUTE_ARGS[0]==='giveaways'?'giveaways':CAL.view;
  const views=[['releases','Anniversaries'],['added','Added'],['updated','Updated'],
               ['upcoming','Upcoming releases'],['giveaways','Giveaways']];
  const tabs='<div class="row" style="margin-bottom:10px;gap:6px;flex-wrap:wrap">'
    +views.map(([id,label])=>'<button class="btn '+(id===view?'':'ghost')
      +'" data-calview="'+id+'" aria-pressed="'+(id===view)+'">'+label+'</button>').join('')+'</div>';
  const bindViews=()=>document.querySelectorAll('[data-calview]').forEach(button=>button.onclick=()=>{
    CAL.view=button.dataset.calview; CAL.month=''; CAL.day='';
    go(CAL.view==='giveaways'?'calendar/giveaways':'calendar');
  });
  if(view==='giveaways'){
    $('#page').innerHTML='<div class="card">'+tabs+'<div id="cal-giveaways" aria-live="polite">Loading giveaways…</div></div>';
    bindViews();
    const data=await j('/api/v1/lists/offers').catch(()=>({error:'Could not load giveaways'}));
    if(!current())return;
    $('#cal-giveaways').innerHTML=(data.region?'<p class="help">Epic Games · '+esc(data.region)+'</p>':'')
      +(data.error?'<p class="help">'+esc(data.error)+'</p>':'')
      +'<h3>Available now</h3>'+giveawayRows(data.items||[],'active')
      +'<h3>Upcoming giveaways</h3>'+giveawayRows(data.upcoming||[],'upcoming')
      +'<h3>Past giveaways</h3>'+giveawayRows(data.ended||[],'ended')
      +'<p class="help">The calendar records giveaways observed by this server.</p>';
    return;
  }
  const q=new URLSearchParams({view,limit:'120'});
  if(CAL.month)q.set('month',CAL.month);
  if(CAL.day)q.set('day',CAL.day);
  const d=await j('/api/v1/calendar/library?'+q)
    .catch(()=>({items:[],days:[],error:'The library could not be read'}));
  if(!current())return;
  const items=d.items||[], days=d.days||[];
  const cov=d.coverage||{};
  // The share of the shelf this view can place at all. A calendar drawn over
  // 39% of a library that presents itself as the whole library is how
  // somebody concludes they own nothing from 1993.
  const covLine=cov.total
    ? fmt(cov.dated)+' of '+fmt(cov.total)+' games carry a '
      +({released:'release date',added:'date added',
         updated:'date updated'}[cov.field]||'date')
      +' — the rest were never identified, so they cannot be placed on a day.'
    :'';
  const step=n=>{
    const [y,m]=(d.month||'').split('-').map(Number);
    if(!y) return '';
    const t=new Date(Date.UTC(y,m-1+n,1));
    return t.getUTCFullYear()+'-'+String(t.getUTCMonth()+1).padStart(2,'0');
  };
  const busiest=days.reduce((a,x)=>Math.max(a,x.count),0);

  $('#page').innerHTML='<div class="card">'+tabs
    +(d.error?'<div class="panel-note panel-warn">'+esc(d.error)+'</div>':'')
    +(d.note?'<p class="help">'+esc(d.note)+'</p>':'')
    +(d.view!=='upcoming'&&d.month
      ?'<div class="row" style="align-items:center;gap:8px;margin:4px 0 8px">'
        +'<button class="btn ghost" data-calmonth="'+step(-1)+'">‹</button>'
        +'<b style="font-size:14px">'+esc(d.month_name||'')+' '
        +esc((d.month||'').slice(0,4))+'</b>'
        +'<button class="btn ghost" data-calmonth="'+step(1)+'">›</button>'
        +'<span style="flex:1"></span>'
        +'<span class="help" style="margin:0">'+esc(covLine)+'</span></div>'
      +'<div class="cal">'
      +['Mon','Tue','Wed','Thu','Fri','Sat','Sun']
        .map(n=>'<div class="dow">'+n+'</div>').join('')
      +Array.from({length:d.first_weekday||0},
                  ()=>'<button class="pad" disabled></button>').join('')
      +days.map(x=>'<button data-calday="'+x.day+'" '
        +(x.count?'':'disabled ')
        +'class="'+(x.count?'':'none ')
        +(x.day===d.selected_day?'on':'')+'">'
        +'<span>'+x.day+'</span>'
        +(x.count?'<b>'+fmt(x.count)+'</b>':'')+'</button>').join('')
      +'</div>'
      +(busiest?'':'<p class="help">Nothing in this month. Page back — a '
        +'library imported in one batch has its dates where the imports were.</p>')
      :'')
    +'<h3 style="margin-top:14px">'
    +esc(d.view==='upcoming'?'Releasing soon'
        :d.view==='releases'?('Released on '+(d.day||''))
        :((d.view==='added'?'Added ':'Updated ')+(d.day||'')))
    +'</h3>'
    +(items.length
      ?'<p class="help">'+fmt(d.items.length)+' from your own library.</p>'
       +'<div class="grid">'+items.map(g=>'<div class="tile">'
        +'<div class="art" style="background-image:url(\''+esc(g.cover_url||'')+'\')"></div>'
        +'<div class="nm">'+esc(g.title)+'</div>'
        +'<div class="pf">'+esc(g.platform||'')
        +(g.year?' · '+g.year:'')+(g.rating?' · ★'+g.rating:'')
        +'</div></div>').join('')+'</div>'
      :'<div class="empty">'+esc(d.view==='upcoming'
        ?'Nothing dated in the future.'
        :'Nothing on this day.')+'</div>')
    +'</div>'
    +'<div class="card" style="margin-top:14px"><h3>Elsewhere</h3>'
    +'<p class="help" id="cal-web-note">A metadata provider can answer about '
    +'games nobody here owns — everything above needs nothing at all.</p>'
    +'<div id="cal-web"><div class="empty">Checking…</div></div>'
    +'</div>';

  bindViews();
  document.querySelectorAll('[data-calmonth]').forEach(b=>b.onclick=()=>{
    CAL.month=b.dataset.calmonth; CAL.day=''; go('calendar');});
  document.querySelectorAll('[data-calday]').forEach(b=>b.onclick=()=>{
    CAL.day=b.dataset.calday; go('calendar');});

  // Second, and separately: a provider calendar shows a request button
  // because those are games you do not have. Nothing above does — you
  // already own everything on it.
  //
  // On the Upcoming view the window loses its backward half. The library
  // half of that view can only ever say "you own nothing unreleased", which
  // is true and is the point; pairing it with a provider list that is mostly
  // last month's releases answers a question nobody asked.
  //
  // back=-1 rather than back=0, because a window that opens today opens on
  // today's releases — forty of them on a busy day, every one of them
  // already out, filling a shelf headed "still to come".
  const w=await j('/api/v1/calendar'+(d.view==='upcoming'?'?back=-1':''))
    .catch(()=>({items:[],error:'unavailable'}));
  if(!current())return;
  const web=w.items||[];
  const wsrc=w.provider_label||'a metadata provider';
  if(web.length) $('#cal-web-note').textContent=fmt(web.length)+' title(s) from '
    +wsrc+"'s catalogue, "+(d.view==='upcoming'?'still to come':'either side of today')
    +' — none of these are rows in your library, which is why they have a '
    +'Request button and nothing above does.';
  $('#cal-web').innerHTML=web.length
    ?'<div class="pgrid">'+web.map((g,n)=>'<div class="pcard">'
      +'<h4>'+esc(g.title)+'</h4>'
      +'<div class="meta"><span class="pill">'+esc(g.released||'TBA')+'</span>'
      +(g.upcoming?'<span class="pill" style="background:var(--info);color:#06131f">upcoming</span>':'')
      +'<span class="pill">'+esc(g.source||wsrc)+'</span>'
      +'</div>'
      +'<div class="desc">'+esc((g.platforms||[]).slice(0,4).join(', '))+'</div>'
      +'<div class="rowact" style="margin-top:6px"><button data-calreq="'+n+'">Request</button></div>'
      +'</div>').join('')+'</div>'
    :'<div class="empty">'+esc(w.error||'No provider configured.')+'</div>';
  document.querySelectorAll('[data-calreq]').forEach(b=>b.onclick=()=>
    requestGame(web[Number(b.dataset.calreq)]));
};

// Shared by Calendar and Discover: turn a metadata title into a Wanted
// request, resolving the store's platform names to a ROMarr platform.
async function requestGame(g){
  const names=(g.platforms||[]);
  const match=PLATFORMS.find(p=>names.some(n=>
    p.name.toLowerCase()===String(n).toLowerCase()||p.slug===String(n).toLowerCase()));
  let slug=match?match.slug:'';
  if(!slug){
    const pick=prompt('Platform for "'+g.title+'"?\n'
      +PLATFORMS.map(p=>p.slug).join(', '),'');
    const m=PLATFORMS.find(p=>p.slug===(pick||'').toLowerCase()
      ||p.name.toLowerCase()===(pick||'').toLowerCase());
    if(!m){toast('Need a known platform');return;}
    slug=m.slug;
  }
  const r=await j('/api/request',{method:'POST',
    headers:{'content-type':'application/json'},
    body:JSON.stringify({game:g.title,platform:slug})});
  toast(r.ok?('Grabbed '+(r.release||g.title)):(r.error||'Added to Wanted'));
  refreshCounts();
}

// --- Manual Import ---------------------------------------------------------
// Radarr calls this Manual Import and it exists for the same reason: somebody
// arrives with a library already on disk, and telling them to re-download
// everything ROMarr could have adopted is absurd.
// Reports keep claims separate from scanner evidence and require review before publishing.
RENDER.reports=async()=>{
  clearTimeout(RENDER.reports._timer);
  const version=pageVersion,run=(RENDER.reports._runId||0)+1;RENDER.reports._runId=run;
  const current=()=>activePage==='reports'&&pageVersion===version&&RENDER.reports._runId===run;
  let selected='';
  const data=await j('/api/v1/file-reports').catch(()=>null);
  if(!current())return;
  if(!data||data.error){$('#page').innerHTML='<div class="card">Could not read reports. Try again.</div>';return;}
  const labels={'queued':'Waiting for scan','scanning':'Scanning a private copy','interrupted':'Scan interrupted — report again','antivirus-test-fixture':'Antivirus test signature reported (EICAR)','detection-reported':'Scanner reported a detection','reputation-flagged':'Hash reputation flagged','no-detections':'No detections from completed checks','needs-review':'Needs review / scanner unavailable','review-failed':'Review could not finish'};
  $('#page').innerHTML='<div class="card" id="issue-form"><h3>Send ROMarr feedback</h3><p class="help">Tell us what you expected and where you got stuck. You do not need to diagnose the problem. Review the text and remove passwords, API keys and private paths before publishing.</p>'
    +'<div class="field"><label for="issue-kind">What are you reporting?</label><select id="issue-kind">'
    +'<option value="problem">Problem</option><option value="bug">Bug</option>'
    +'<option value="suggestion">Suggestion</option><option value="idea">Idea</option></select></div>'
    +'<div class="field"><label for="issue-title">Issue title</label><input id="issue-title" maxlength="180" placeholder="What went wrong, or what would help?"></div><div class="field"><label for="issue-body">Details to share</label><textarea id="issue-body" maxlength="3000" rows="6" placeholder="Your install method, the steps you tried, and the exact error help us reproduce it."></textarea></div>'
    +'<div class="help" id="issue-evidence"></div><div id="issue-result" role="status"></div><button class="btn ghost" id="issue-review">Review on GitHub</button>'
    +(data.direct_github?'<div style="margin-top:12px"><label><input type="checkbox" id="issue-confirm"> I reviewed this text and want to publish it to BlizzHacker/romarr under this server’s configured account.</label><p><button class="btn" id="issue-submit">Submit to GitHub</button></p></div>':'<p class="help">GitHub opens with your draft. Sign in there and press Submit when you are ready. Your GitHub account will be visible on issues you submit there.</p>')
    +'<p class="help"><a href="https://github.com/BlizzHacker/romarr/fork" target="_blank" rel="noopener noreferrer">Contribute a code change</a></p>'+'</div>'
    +'<div class="card" style="margin-top:16px"><h3>Report a file</h3><p>Found something suspicious or something that is not a game? Report it here. ROMarr scans a private snapshot; it leaves the original in place until you choose quarantine.</p>'
    +'<p class="help">A user report is a claim. Scanner evidence is recorded with the file hash. No detections is not a guarantee of safety, and antivirus cannot prove that a file is a playable game. Configure scanners in <a href="#media">Media Management</a>.</p>'
    +'<div class="field"><label for="report-file">File path inside your library</label><input id="report-file" placeholder="snes/My game.sfc" maxlength="2000"><small>Use a relative path, not a web link or a path to your settings. If antivirus already removed the file, describe the alert in the help form above; do not restore it just to make a report.</small></div>'
    +'<div class="field"><label for="report-category">What seems wrong?</label><select id="report-category"><option value="malware">Malware or virus concern</option><option value="not-a-game">Not a game</option><option value="unwanted-file">Unwanted or nuisance file</option><option value="false-positive">Possible scanner false positive</option></select></div>'
    +'<div class="field"><label for="report-notes">What did you notice? (kept locally)</label><textarea id="report-notes" maxlength="2000" placeholder="For example, my scanner showed a warning, or this opened as a document."></textarea></div><button class="btn" id="report-send">Report and scan</button></div>'
    +'<div class="card" style="margin-top:16px"><h3>Local reports</h3><p class="help">Reports stay on this server. Nothing is posted to GitHub automatically. Quarantine moves a reviewed file out of the library; restore refuses to overwrite an existing file.</p><div id="report-list"></div></div>';
  let items=data.items||[],lastReportRows=null;
  const paint=rows=>{
    items=rows;
    const serialized=JSON.stringify(rows);
    if(serialized===lastReportRows)return;
    lastReportRows=serialized;
    const focused=document.activeElement?.closest('#report-list button[data-action]');
    const focus=focused?{id:focused.dataset.id,action:focused.dataset.action}:null;
    $('#report-list').innerHTML=rows.length?rows.map(r=>'<div style="padding:14px 0;border-top:1px solid var(--line)"><b>'+esc(r.file)+'</b><p>'+esc(labels[r.status]||r.status)+(r.quarantined?' · Quarantined':'')+(r.action_conflict?' · Move conflict — bytes preserved for manual review':'')+'</p>'
      +'<div class="help">'+esc(r.category)+' · '+esc(r.created)+'<br>File fingerprint (SHA-256): <code style="overflow-wrap:anywhere;white-space:normal">'+esc(r.sha256||'Not computed yet')+'</code></div>'
      +(r.action_detail?'<p class="help">'+esc(r.action_detail)+'</p>':'')
      +(r.notes?'<details class="help"><summary>Your notes (kept locally)</summary><p>'+esc(r.notes)+'</p></details>':'')
      +(r.scanners||[]).map(x=>'<p class="help">'+esc(x.engine)+': '+esc(x.status)+' '+esc((x.signatures||[]).join(', '))+' '+esc(x.detail||'')+'</p>').join('')
      +'<div class="row" style="flex-wrap:wrap"><button class="btn ghost" data-action="share" data-id="'+r.id+'">Prepare GitHub report</button>'
      +(r.sha256&&!r.action_conflict&&r.status!=='scanning'&&r.status!=='queued'?'<button class="btn ghost" data-action="'+(r.quarantined?'restore':'quarantine')+'" data-id="'+r.id+'">'+(r.quarantined?'Restore file':'Quarantine file')+'</button>':'')+'</div></div>').join(''):'<p class="help">No reports yet. You can also use the form below for a general issue.</p>';
    if(focus){
      const buttons=Array.from($('#report-list').querySelectorAll('button[data-action]'));
      const target=buttons.find(b=>b.dataset.id===focus.id&&b.dataset.action===focus.action)||buttons.find(b=>b.dataset.id===focus.id);
      if(target)target.focus({preventScroll:true});
      else{$('#report-list').tabIndex=-1;$('#report-list').focus({preventScroll:true});}
    }
  };
  let refreshId=0;
  const refresh=async()=>{
    const attempt=++refreshId;clearTimeout(RENDER.reports._timer);
    const d=await j('/api/v1/file-reports').catch(()=>null);
    if(!current()||attempt!==refreshId)return;
    if(d&&!d.error)paint(d.items||[]);
    clearTimeout(RENDER.reports._timer);
    if(items.some(r=>r.status==='queued'||r.status==='scanning'))RENDER.reports._timer=setTimeout(refresh,1500);
  };
  paint(items);
  if(items.some(r=>r.status==='queued'||r.status==='scanning'))RENDER.reports._timer=setTimeout(refresh,1500);
  $('#report-send').onclick=async()=>{
    const b=$('#report-send');b.disabled=true;
    const r=await j('/api/v1/file-reports/submit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({file:$('#report-file').value,category:$('#report-category').value,notes:$('#report-notes').value})}).catch(()=>({error:'Report could not be sent'}));
    if(!current())return;b.disabled=false;
    if(r.error)toast(r.error);else{toast('Report saved locally. Review the scanner results below.');refresh();}
  };
  $('#report-list').onclick=async e=>{
    const b=e.target.closest('button[data-action]');if(!b)return;
    const r=items.find(x=>x.id===b.dataset.id);if(!r)return;
    if(b.dataset.action==='share'){
      selected=r.id;$('#issue-kind').value='problem';$('#issue-title').value='File report: '+r.file.split('/').pop();
      $('#issue-body').value='Please review this file report. What I noticed: ';
      $('#issue-evidence').textContent='The selected report will include its file name, SHA-256, category, review status and scanner signatures. Local notes and absolute paths are excluded.';
      $('#issue-form').scrollIntoView({block:'start'});return;
    }
    if(b.dataset.action==='quarantine'&&!confirm('Move '+r.file+' to quarantine? This does not delete it.'))return;
    b.disabled=true;
    const x=await j('/api/v1/file-reports/'+b.dataset.action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:r.id})}).catch(()=>({error:'Action could not finish'}));
    if(!current())return;
    if(x.error){toast(x.error);b.disabled=false;}else refresh();
  };
  const publish=async direct=>{
    if(direct&&!$('#issue-confirm').checked){toast('Review and confirm the text first.');return;}
    const r=await j('/api/v1/support/github',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({title:$('#issue-title').value,body:$('#issue-body').value,report_id:selected,kind:$('#issue-kind').value,confirm:direct})}).catch(()=>({error:'Could not prepare the issue'}));
    if(!current())return;
    if(r.error){toast(r.error);return;}
    const a=document.createElement('a');a.href=r.url;a.target='_blank';a.rel='noopener noreferrer';a.className='btn ghost';a.textContent=r.mode==='submitted'?'Open submitted issue':'Open your GitHub draft';$('#issue-result').replaceChildren(a);a.click();
    toast(r.mode==='submitted'?'Issue submitted. Thank you for helping improve ROMarr.':'Your draft is ready on GitHub. Review it before submitting.');
  };
  $('#issue-review').onclick=()=>publish(false);
  if($('#issue-submit'))$('#issue-submit').onclick=()=>publish(true);
};

// The optional guide uses the same editors and connection checks as Settings.
const SETUP={step:0,mode:'organize',initialized:false};
const setupDatState=state=>state.dat_loading
  ?'<p class="help"><b>Loading DATs…</b> Verification starts when they are ready.</p>'
  :(state.dat_loaded?'<p class="help"><b>'+fmt(state.dat_loaded)+' DAT(s) loaded</b> · '+fmt(state.dat_games)+' games</p>':'');
RENDER.setup=async()=>{
  const version=typeof pageVersion==='number'?pageVersion:null;
  const current=()=>version===null||(version===pageVersion&&activePage==='setup');
  const state=await j('/api/v1/setup/status').catch(()=>null);
  if(!current())return;
  if(state&&state.dat_loading){
    // Refresh only the DAT line, so a half-typed form keeps its input.
    const poll=async()=>{
      if(!current())return;
      const s=await j('/api/v1/setup/status').catch(()=>null);
      if(!current())return;
      if(!s||s.dat_loading){setTimeout(poll,3000);return;}
      Object.assign(state,{dat_loading:false,dat_loaded:s.dat_loaded,dat_games:s.dat_games});
      const el=$('#setup-dat-state'); if(el) el.innerHTML=setupDatState(state);
    };
    setTimeout(poll,3000);
  }
  if(!state||state.error){
    $('#page').innerHTML='<div class="card"><h3>Setup Guide</h3><p class="help">We could not read your setup. Refresh this page to try again.</p></div>';
    return;
  }
  if(!SETUP.initialized){SETUP.mode=state.mode||'organize';SETUP.initialized=true;}
  const titles=['Start here','Your library','Downloads','Search sources','Optional extras','Your next step'];
  const order=SETUP.mode==='organize'?[0,1,4,5]:[0,1,2,3,4,5];
  const active=SETUP.step;
  const added=rows=>rows.length?'<ul style="padding-left:20px;margin:12px 0">'
    +rows.map(row=>'<li><b>'+esc(row.name)+'</b>'+(row.enabled?' <span class="pill" style="background:var(--ok);color:#08210d">✓ Proven &amp; Ready</span>':' <span class="help">(disabled)</span>')+'</li>').join('')+'</ul>':'';
  const action=(id,label)=>'<button class="btn ghost" id="'+id+'">'+label+'</button>';
  const hasLib=(state.libraries||[]).some(r=>r&&r.enabled!==false);
  const hasClient=(state.download_clients||[]).some(r=>r&&r.enabled!==false);
  const hasSource=(state.indexers||[]).some(r=>r&&r.enabled!==false);
  const hasDat=(state.dat_loaded||0)>0;
  const proofPill=(ok,label)=>'<span class="proof-pill'+(ok?' ok':'')+'">'+(ok?'✓ ':'○ ')+'<b>'+label+'</b></span>';
  const proofBar='<div class="proof-bar"><div class="row" style="justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">'
    +'<span><b>Live Readiness Proof</b></span>'
    +'<div class="row" style="flex-wrap:wrap;gap:6px">'
    +proofPill(hasLib,'Library')
    +(SETUP.mode==='download'?proofPill(hasClient,'Downloads')+proofPill(hasSource,'Search Sources'):'')
    +proofPill(hasDat,'DAT Checksums')
    +'</div></div></div>';
  let content='';
  if(active===0){
    content='<h3>Welcome to ROMarr</h3><p class="help">Let’s get one game into your library. Choose a starting point; you can add more connections later.</p>'
      +'<div class="pick"><button data-setup-mode="organize" aria-pressed="'+(SETUP.mode==='organize')+'">ROMarr Lite · I already have ROMs<small>Use your own folders or connect a library you already run. Add search, downloads, or integrations whenever you need them.</small></button>'
      +'<button data-setup-mode="download" aria-pressed="'+(SETUP.mode==='download')+'">Find and download games<small>Choose a library, a download client, and a search source. Use built-in engines or services you already run.</small></button></div>'
      +'<p class="help" style="margin-top:16px"><b>ROMarr finds, checks and organizes games.</b> Your emulator plays them. <b>RomM</b> is an optional library frontend with playback support for supported systems. If you already use Sonarr or Radarr, the search-and-import workflow will feel familiar.</p>';
    content+='<p><a class="btn ghost" href="#libraries">I already use RomM — connect my library</a></p><p class="help">New to emulators? Start with one system and a game file you already have. You can use this guide without an indexer, plugins or a RomM server.</p><p class="help">If a full ROMarr server feels like a bit much, you’re always welcome to use our <a href="https://github.com/BlizzHacker/romarr-qbittorrent-plugin" target="_blank" rel="noopener noreferrer">standalone qBittorrent plugin ↗</a> directly with qBittorrent instead.</p>';
  }else if(active===1){
    content='<h3>Where should your ROMs live?</h3><p class="help">Use a plain folder, or connect RomM, Jellyfin / JellyEmu, Gaseous, Retrom, or another supported library. Your existing files stay in place when you add a library.</p>'
      +added(state.libraries)
      +'<div class="row">'+action('setup-folder','Use a folder')+action('setup-library','Connect a library server')+'</div>'
      +'<p class="help">Choose the path ROMarr can see, such as <code>/roms</code>. If you use Docker, mount your ROM folder into the container first. Use <b>Test</b> in the form to check the path before saving.</p>'
      +'<p class="help">You can preview files in <a href="#manualimport">Manual Import</a> before copying them into your library. Review the platform and destination first. DAT-verified single files can use the canonical name; multi-file disc sets keep their referenced filenames.</p>'
      +'<h4 style="margin-top:20px">New to RomM? Set up a beautiful self-hosted library</h4>'
      +'<p class="help"><b><a href="https://romm.app" target="_blank" rel="noopener">RomM</a></b> is an open-source, self-hosted ROM manager and browser player that pairs seamlessly with ROMarr. Every verified game you organize can trigger a RomM library scan automatically with box art, metadata, saves, and handheld companions (Argosy, Grout, Playnite). <i>ROMarr is an independent community tool and is not affiliated with or endorsed by the RomM team.</i></p>'
      +'<div class="row" style="flex-wrap:wrap;gap:8px;margin-top:8px">'
      +'<a class="btn ghost" href="https://docs.romm.app/latest/Getting-Started/Quick-Start-Guide/" target="_blank" rel="noopener">RomM Quick-Start Setup Guide</a>'
      +'<a class="btn ghost" href="https://github.com/rommapp/romm" target="_blank" rel="noopener">RomM on GitHub</a>'
      +'<a class="btn ghost" href="https://docs.romm.app/latest/ecosystem/" target="_blank" rel="noopener">RomM Ecosystem Apps</a>'
      +'</div>';
  }else if(active===2){
    content='<h3>Choose what downloads your files</h3><p class="help">Download on the ROMarr host, or connect an app you already run. Choose the protocol your source provides.</p>'
      +added(state.download_clients)
      +'<div class="row" style="margin-bottom:8px"><button class="btn" id="setup-oneclick-hub">1-Click Enable Direct HTTP &amp; ROM Hub Downloads</button></div>'
      +'<div class="row">'
      +action('setup-usenet','Built-in Usenet')+action('setup-torrent','Standalone torrents')
      +action('setup-direct','Direct HTTP')+action('setup-hub-client','ROM Hub')
      +action('setup-client','Connect an existing client')+'</div>'
      +'<p class="help"><b>Usenet:</b> enter your provider’s NNTP server and login in Built-in Usenet. If you use SABnzbd or NZBGet, configure the provider in that app, then connect it here. Add your Newznab search source in the next step.</p>'
      +'<p class="help"><b>Standalone torrents and Direct HTTP</b> use MDM. Install that engine from <a href="#clients">Download Clients</a> first if needed. The ROM Hub client works with supported plugins from <a href="#hub">Plugins</a>.</p>'
      +'<p class="help">Press <b>Test</b> before saving. For an external client, enter the address ROMarr can reach; <code>localhost</code> in a separate Docker container points back to ROMarr.</p>'
      +'<p class="help">Choose a writable finished-download folder visible to ROMarr. External clients with different paths can use <a href="#media">Media Management → Remote path mappings</a>.</p>';
  }else if(active===3){
    content='<h3>Where should ROMarr search?</h3><p class="help">For Usenet, a <b>Newznab indexer</b> finds NZB release listings. Your provider supplies the files, and your download client retrieves them. A provider login alone does not add search results.</p>'
      +added(state.indexers)+'<div class="row">'+action('setup-newznab','Add a Usenet indexer')
      +action('setup-prowlarr','Connect Prowlarr')+action('setup-indexer','Other indexers')+'</div>'
      +'<p class="help">Use the indexer’s URL and API key, then press <b>Test</b>. Prowlarr is optional if you want to manage several indexers. Torrent sources use Torznab; you can use Usenet without a torrent indexer.</p>'
      +'<p class="help"><b>No indexer account?</b> A Hydra Launcher source is a public list that needs no key. <a href="#indexers">Indexers → Hydra Launcher sources</a> checks one and tells you which download client it needs before you save it.</p>'
      +'<p class="help">Game coverage varies. In <a href="#search">Interactive Search</a>, try one title your source lists before adding a large Wanted list. No results and a failed download need different checks.</p>'
      +'<p class="help"><a href="#hub">ROM Hub plugins</a> offer other supported sources, including direct downloads. Configure a ROM Hub client and an enabled searchable plugin. Availability and access requirements depend on the source.</p>';
  }else if(active===4){
    content='<h3>Add confidence and more sources</h3><p class="help">Both of these are optional. You can start with your existing files and return later.</p>'
      +'<h4>Verify with DATs</h4><p class="help">A No-Intro or Redump DAT is a checklist of known file hashes. It lets ROMarr verify a dump and compare your collection with a complete set.</p>'
      +'<div id="setup-dat-state">'+setupDatState(state)+'</div>'
      +'<div class="field"><label for="setup-dat-path">Folder containing your DAT files</label><input id="setup-dat-path" value="'+esc(state.dat_path)+'" placeholder="/dats"></div>'
      +action('setup-dats','Check and load DATs')+'<div id="setup-dat-result" role="status" class="testline"></div>'
      +'<h4 style="margin-top:22px">Connect Your Plugins (Self-Hosted Forges)</h4>'
      +'<p class="help"><b>ROMarr ships completely independent</b> with zero preinstalled plugins. Plugin repositories are hosted on dedicated self-hosted Git forges (<code>git.romarr.app</code>, <code>git.moveweight.com</code>, and <code>git.blizzhackers.net</code>) so your sources stay independent, fast, and always available.</p>'
      +(state.hub_available
        ?'<div class="row" style="flex-wrap:wrap;gap:8px;margin:10px 0">'
          +'<button class="btn" id="setup-starter-plugins">1-Click Connect Official Forge &amp; Install Starter Plugins</button>'
          +'<button class="btn ghost" id="setup-community-forges">Connect Community &amp; Unofficial Catalogs</button>'
          +'<a class="btn ghost" href="#hub">Browse ROM Hub plugins</a>'
          +'</div>'
          +'<div id="setup-hub-result" role="status" class="testline"></div>'
          +'<p class="help"><b>Official starter pack</b> connects <code>git.romarr.app</code> and installs 5 freeware/homebrew sources (Archive.org, Homebrew Hub, Libretro Content, ScummVM Freeware, Universal-DB). <b>Community &amp; Unofficial catalogs</b> adds the MoveWeight, BlizzHackers, and Unofficial listings (all 60 plugins, including separated downloaders). See the <a href="https://github.com/BlizzHacker/rom-hub/wiki/Unofficial-search-plugins" target="_blank" rel="noopener">Unofficial Plugins Wiki</a> or <a href="https://romarr.app/#plugin-contact" target="_blank" rel="noopener">contact the maintainer</a>.</p>'
        :'<a class="btn ghost" href="#hub">Browse ROM Hub plugins</a>'
          +'<p class="help">ROM Hub is not available in this installation. The Plugins page explains how to add it; your folder and indexer setup can still work.</p>');
  }else{
    content='<h3>Choose your first small task</h3><p class="help">You’re ready to try one small task. Finishing this guide saves your choices; check History after your first import to confirm it worked. You can reopen this guide from <b>Settings → Setup Guide</b> whenever you need it.</p>'
      +(SETUP.mode==='organize'
        ?'<p><a class="btn" href="#manualimport">Preview existing ROMs</a></p><p class="help">Manual Import shows what ROMarr recognizes before you import. For missing games and DAT comparison, open <a href="#collections">Collections</a>. Exact duplicate cleanup starts with an audit under <a href="#stats">Stats</a>.</p>'
        :'<p><a class="btn" href="#search">Preview a game search</a></p><p class="help">Interactive Search shows the available releases before you choose one. Follow its progress in <a href="#queue">Queue</a>. If you prefer to start with files you already have, use <a href="#manualimport">Manual Import</a>.</p>')
      +'<h4 style="margin-top:22px">Want a dedicated player?</h4><p class="help">Cartridge is an optional companion for a RomM library. Choose the version for your device; ROMarr works without it.</p>'
      +'<div class="row" style="flex-wrap:wrap"><a class="btn ghost" href="https://github.com/BlizzHacker/romarr/releases/download/v1.8.0/Cartridge-Windows-Portable-0.2.0-x64.exe" target="_blank" rel="noopener">Cartridge for Windows</a><a class="btn ghost" href="https://apps.microsoft.com/detail/9MXC51W17LH4" target="_blank" rel="noopener">Cartridge for Xbox</a></div>'
      +'<h4 style="margin-top:22px">Mobile App Beta &amp; Community</h4><p class="help">Help ROMarr reach Google Play: join the testers group with the Google account you use on Play, then tap Become a tester. You can connect with the community on Discord or back ROMarr on Open Collective.</p>'
      +'<div class="row" style="flex-wrap:wrap"><a class="btn ghost" href="https://groups.google.com/g/romarr-testers" target="_blank" rel="noopener">📲 1. Join the Android testers group</a><a class="btn ghost" href="https://play.google.com/apps/testing/org.romarr.android" target="_blank" rel="noopener noreferrer">2. Become a tester on Google Play</a><a class="btn ghost" href="https://discord.gg/ywNFceuAd" target="_blank" rel="noopener noreferrer">Join ROMarr Discord</a><a class="btn ghost" href="https://opencollective.com/romarr" target="_blank" rel="noopener noreferrer">Support on Open Collective</a></div>'
      +'<p class="help">Stuck? You do not need to know the technical terms. Tell us the last step you reached. <a href="https://github.com/BlizzHacker/romarr/issues" target="_blank" rel="noopener">Open a GitHub issue</a> with your ROMarr version, what you expected, and the relevant error. Remove passwords and API keys from logs.</p>';
  }
  $('#page').innerHTML='<div class="card" style="max-width:900px"><div class="row" style="justify-content:space-between"><span class="help">Setup Guide</span><button class="btn ghost" id="setup-dismiss">Set up later</button></div>'
    +proofBar
    +'<div class="row" style="flex-wrap:wrap;gap:6px;margin:12px 0 24px">'+order.map((step,n)=>
      '<button class="chip '+(step===active?'on':'')+'" data-setup-step="'+step+'">'+(n+1)+'. '+titles[step]+'</button>').join('')+'</div>'
    +content+'<div class="row" style="margin-top:24px;justify-content:space-between">'
    +'<button class="btn ghost" id="setup-back" '+(active===0?'disabled':'')+'>Back</button>'
    +'<span class="row">'+(active>0&&active<5?'<button class="btn ghost" id="setup-skip">Skip this step</button>':'')
    +'<button class="btn" id="setup-next">'+(active===5?'Finish guide':'Continue')+'</button></span></div></div>';
  const finish=async()=>{
    const result=await j('/api/v1/setup/complete',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({mode:SETUP.mode})}).catch(()=>({error:'Could not save. Please try again.'}));
    if(result.error){toast(result.error);return;}
    go('library');
  };
  $('#setup-dismiss').onclick=finish;
  $('#setup-back').onclick=()=>{SETUP.step=order[Math.max(0,order.indexOf(active)-1)];RENDER.setup();};
  const next=()=>{if(active===5){finish();return;}SETUP.step=order[order.indexOf(active)+1];RENDER.setup();};
  $('#setup-next').onclick=next;
  const skip=$('#setup-skip');if(skip)skip.onclick=next;
  document.querySelectorAll('[data-setup-step]').forEach(btn=>btn.onclick=()=>{
    SETUP.step=Number(btn.dataset.setupStep);RENDER.setup();});
  document.querySelectorAll('[data-setup-mode]').forEach(btn=>btn.onclick=()=>{
    SETUP.mode=btn.dataset.setupMode;RENDER.setup();});
  const bind=(id,fn)=>{const button=$('#'+id);if(button)button.onclick=fn;};
  const saved=()=>{if(current())RENDER.setup();};
  bind('setup-folder',()=>editItem('library',{type:'folder',name:'My ROMs',path:state.library_path,is_default:true},saved));
  bind('setup-library',()=>addItem('library',saved));
  bind('setup-client',()=>addItem('downloadclient',saved));
  bind('setup-usenet',()=>editItem('downloadclient',{type:'builtin_nzb'},saved));
  bind('setup-torrent',()=>editItem('downloadclient',{type:'mdm_torrent'},saved));
  bind('setup-direct',()=>editItem('downloadclient',{type:'mdm_http'},saved));
  bind('setup-hub-client',()=>editItem('downloadclient',{type:'hub'},saved));
  bind('setup-oneclick-hub',async()=>{
    const btn=$('#setup-oneclick-hub'); if(btn)btn.disabled=true;
    const base=state.library_path||'/downloads';
    const cfgAll=await j('/api/v1/config').catch(()=>({}));
    const existingList=Array.isArray(cfgAll.download_clients)?cfgAll.download_clients:[];
    const ensureOne=async(type,name)=>{
      const found=existingList.find(x=>x&&String(x.type||'').toLowerCase()===type);
      if(found){
        if(found.enable!==false) return {already:true};
        return j('/api/v1/downloadclient',{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({...found,enable:true})}).catch(e=>({error:e.message||'Request failed'}));
      }
      return j('/api/v1/downloadclient',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({type,name,enable:true,save_path:base})}).catch(e=>({error:e.message||'Request failed'}));
    };
    const r1=await ensureOne('direct','Direct HTTP');
    const r2=await ensureOne('hub','ROM Hub');
    const isDup=r=>r&&(r.already||(r.error&&/already set up/i.test(String(r.error))));
    const okNames=[!r1.error&&!isDup(r1)?'Direct HTTP':null,!r2.error&&!isDup(r2)?'ROM Hub':null].filter(Boolean);
    const already=[isDup(r1)?'Direct HTTP':null,isDup(r2)?'ROM Hub':null].filter(Boolean);
    const errs=[r1.error&&!isDup(r1)?('Direct HTTP: '+r1.error):null,r2.error&&!isDup(r2)?('ROM Hub: '+r2.error):null].filter(Boolean);
    if(okNames.length&&!errs.length) toast('Enabled '+okNames.join(' & ')+(already.length?' ('+already.join(' & ')+' already enabled)':''));
    else if(already.length&&!errs.length) toast(already.join(' & ')+' already enabled');
    else if(okNames.length) toast('Enabled '+okNames.join(', ')+'; failed: '+errs.join('; '));
    else toast('Could not enable built-in clients: '+errs.join('; '));
    if(btn)btn.disabled=false;
    saved();
  });
  bind('setup-starter-plugins',async()=>{
    const btn=$('#setup-starter-plugins'),out=$('#setup-hub-result');
    if(btn)btn.disabled=true;
    if(out)out.textContent='Connecting git.romarr.app and installing starter plugins...';
    const r=await j('/api/v1/hub/starter-pack',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'}).catch(e=>({ok:false,error:e.message||'Request failed'}));
    if(btn)btn.disabled=false;
    if(r.ok){
      const count=Object.keys(r.results||{}).length;
      if(out)out.textContent='Connected git.romarr.app and ready ('+count+' starter plugins verified).';
      toast('Connected official forge & installed starter plugins');
    }else{
      if(out)out.textContent=r.error||'Could not install starter plugins';
      toast(r.error||'Starter plugin setup failed');
    }
  });
  bind('setup-community-forges',async()=>{
    const btn=$('#setup-community-forges'),out=$('#setup-hub-result');
    if(btn)btn.disabled=true;
    if(out)out.textContent='Connecting MoveWeight, BlizzHackers, and Unofficial catalogs...';
    const r=await j('/api/v1/hub/catalog/preset',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({presets:['romarr','unofficial','moveweight','blizzhackers']})}).catch(e=>({ok:false,error:e.message||'Request failed'}));
    if(btn)btn.disabled=false;
    if(r.ok){
      if(out)out.textContent='Connected all self-hosted forge catalogs (git.romarr.app, git.moveweight.com, git.blizzhackers.net). Open Plugins to browse all 60.';
      toast('Connected community & unofficial forge catalogs');
    }else{
      if(out)out.textContent=r.error||'Could not connect catalogs';
      toast(r.error||'Catalog connection failed');
    }
  });
  bind('setup-newznab',()=>editItem('indexer',{type:'newznab'},saved));
  bind('setup-prowlarr',()=>editItem('indexer',{type:'prowlarr'},saved));
  bind('setup-indexer',()=>addItem('indexer',saved));
  bind('setup-dats',async()=>{
    const button=$('#setup-dats'),out=$('#setup-dat-result');
    button.disabled=true;out.textContent='Checking your DAT folder…';out.className='testline';
    const result=await j('/api/v1/setup/dats',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({directory:$('#setup-dat-path').value})})
      .catch(()=>({error:'Could not check that folder. Please try again.'}));
    out.className='testline '+(result.ok?'ok':'bad');out.textContent=result.message||result.error;
    button.disabled=false;
  });
};

RENDER.getstarted=async()=>{
  // The question a capable new self-hoster actually asked: "if I host ROMs,
  // where do I play them?" ROMarr acquires and files; something else plays.
  // Saying so plainly beats implying ROMarr is a frontend it is not.
  const [status,setup,libs,plat]=await Promise.all([
    j('/api/v1/system/status').catch(()=>({})),
    j('/api/v1/setup/status').catch(()=>({})),
    j('/api/v1/library').catch(()=>({items:[]})),
    j('/api/platforms').catch(()=>({platforms:[]}))
  ]);
  const items=libs.items||[];
  const platforms=plat.platforms||[];
  const ok=x=>x?'<span class="pill" style="background:var(--ok);color:#08210d">ready</span>'
                :'<span class="pill" style="background:var(--warn);color:#2a1c05">not set up</span>';

  const anyCount=value=>Array.isArray(value)?value.length>0:Number(value||0)>0;
  const indexerRows=Array.isArray(status.indexers)?status.indexers
    :(Array.isArray(setup.indexers)?setup.indexers:[]);
  const indexerOk=!!status.prowlarr
    ||indexerRows.some(row=>row&&(typeof row.enabled==='boolean'
      ?row.enabled:row.configured!==false))
    ||(!Array.isArray(status.indexers)&&anyCount(status.indexers));
  const clientRows=Array.isArray(status.clients)?status.clients
    :(Array.isArray(setup.download_clients)?setup.download_clients:[]);
  const clientOk=!!(status.qbittorrent||status.sabnzbd||status.nzbget)
    ||clientRows.some(row=>row&&(typeof row.configured==='boolean'
      ?row.configured&&row.ok!==false:!!row.enabled))
    ||(!Array.isArray(status.download_clients)&&anyCount(status.download_clients));
  const libOk=items.some(l=>l.ok);
  const datOk=(status.dats||0)>0||!!status.dat_games;

  const step=(n,title,done,body)=>'<div style="display:flex;gap:14px;'
    +'padding:14px 0;border-bottom:1px solid var(--line)">'
    +'<div style="flex:0 0 30px;height:30px;border-radius:50%;display:flex;'
    +'align-items:center;justify-content:center;font-weight:600;'
    +'background:'+(done?'var(--ok)':'var(--rail-2)')+';'
    +'color:'+(done?'#08210d':'var(--dim)')+'">'+(done?'✓':n)+'</div>'
    +'<div style="flex:1"><div style="font-weight:600;margin-bottom:3px">'
    +title+' '+ok(done)+'</div>'
    +'<div class="help" style="margin:0">'+body+'</div></div></div>';

  const counts={};
  platforms.forEach(p=>{const r=(p.play&&p.play.route)||'unknown';
    counts[r]=(counts[r]||0)+1;});
  const routeRow=(k,label,what)=>counts[k]
    ?'<tr><td><b>'+counts[k]+'</b> platforms</td><td>'+esc(label)+'</td>'
     +'<td class="help" style="margin:0">'+what+'</td></tr>':'';

  $('#page').innerHTML=
    '<div class="card"><h3>Quick Start</h3>'
    +'<p class="help">Find, verify, and organize your games in minutes. Press <b>Ctrl+K</b> (or <b>⌘K</b>) anywhere to jump to any game, search, or setting.</p>'
    +'<div class="row" style="flex-wrap:wrap;gap:10px;margin:12px 0">'
    +'<a class="btn" href="#setup">Open Setup Guide</a>'
    +'<a class="btn ghost" href="#search">Interactive Search</a>'
    +'<a class="btn ghost" href="#hub">Starter Plugins</a>'
    +'<a class="btn ghost" href="#manualimport">Adopt Existing ROMs</a>'
    +'</div>'
    +'<details class="adv"><summary>How ROMarr fits with your emulators &amp; library server</summary>'
    +'<p class="help"><b>Your emulator plays the games.</b> RomM is an optional '
    +'library frontend with playback for supported systems. You can also use a plain folder. '
    +'If you use Sonarr or Radarr, the search-and-import workflow will feel familiar.</p>'
    +'<div style="font-family:ui-monospace,monospace;font-size:12.5px;'
    +'background:var(--bg);border:1px solid var(--line);border-radius:6px;'
    +'padding:14px;overflow-x:auto;line-height:1.9">'
    +'<b>Acquire</b> → <b>Verify</b> → <b>File</b> → <b>Scan</b> → <b>Play</b><br>'
    +'<span style="color:var(--dim)">indexers &nbsp; DAT hashes &nbsp; '
    +'library root &nbsp; library server &nbsp; a frontend</span><br>'
    +'<span style="color:var(--dim)">└─ ROMarr does the first four ─┘ &nbsp; '
    +'└ you choose this ┘</span>'
    +'</div></details></div>'

    +'<div class="card" style="margin-top:16px"><h3>Your setup</h3>'
    +step(1,'An indexer',indexerOk,
       'Prowlarr, or Torznab/Newznab indexers added directly under '
       +'<a href="#indexers">Indexers</a>. This is where releases are found.')
    +step(2,'A download client',clientOk,
       'Built-in Usenet, standalone MDM torrents/direct HTTP, ROM Hub, or an external '
       +'qBittorrent/SABnzbd/NZBGet client. Choose under <a href="#clients">Download Clients</a>.')
    +step(3,'A library',libOk,
       'Where ROMs are filed and what serves them. RomM, Gaseous, Retrom, or '
       +'a plain folder that Batocera, ES-DE, EmuDeck or LaunchBox reads. '
       +'Set under <a href="#libraries">Libraries</a>.')
    +step(4,'DATs (optional, recommended)',datOk,
       'No-Intro and Redump checksums. With them ROMarr can say a file is the '
       +'exact known-good dump rather than merely the right size — and '
       +'<a href="#collections">Collections</a> can tell you what a complete '
       +'set is missing.')
    +'</div>'

    +'<details class="adv"><summary>Where you actually play &amp; supported frontends</summary>'
    +'<div class="card" style="margin-top:10px"><h3>Where you actually play</h3>'
    +'<p class="help">ROMarr files the ROM; one of these runs it. You do not '
    +'need all of them — one is enough.</p>'
    +'<table><thead><tr><th>If your library is</th><th>You play in</th></tr></thead><tbody>'
    +'<tr><td>RomM</td><td>RomM\'s built-in EmulatorJS, in the browser</td></tr>'
    +'<tr><td>Gaseous or Retrom</td><td>Their own web players and clients</td></tr>'
    +'<tr><td>A folder</td><td>Batocera, RetroPie, Recalbox, ES-DE, EmuDeck, '
    +'Lakka, muOS, LaunchBox or Playnite — they all read a per-platform '
    +'directory, which is exactly what ROMarr writes</td></tr>'
    +'</tbody></table>'
    +'<p class="help">ROMarr can also export your library as LaunchBox XML, an '
    +'ES-DE <code>gamelist.xml</code> or Playnite JSON — see '
    +'<a href="#status">System</a>.</p>'
    +(Object.keys(counts).length
      ?'<h3 style="margin-top:18px">On this install</h3>'
       +'<table><thead><tr><th></th><th>Route</th><th>What that means</th>'
       +'</tr></thead><tbody>'
       +routeRow('browser','Browser emulator',
          'Playable in the browser through your library server.')
       +routeRow('stream','Streamed',
          'Too heavy for the browser; rendered by a headless RetroArch and '
          +'streamed to you.')
       +routeRow('download','Download only',
          'ROMarr fetches and verifies it; you play it in a native emulator.')
       +'</tbody></table>':'')
    +'</div></details>'

    +'<div class="card" style="margin-top:16px"><h3>Next</h3>'
    +'<p class="help">'
    +'<a href="#add">Request a game</a> to watch the whole chain run once, or '
    +'<a href="#manualimport">Manual Import</a> to adopt ROMs you already have. '
    +'If you want a whole system at once, <a href="#collections">Collections</a> '
    +'compares a DAT against your shelf and requests only what is missing.'
    +'</p></div>';
};

// Shared torrent clients also hold films and TV. The picker lists only
// game-looking torrents; the rest are fetched too but stay hidden until
// "Show them anyway" reveals them in place, so DAT, platform and plan
// choices already made on this page are kept.
RENDER.collections=async()=>{
  const version=pageVersion;
  const current=()=>activePage==='collections'&&pageVersion===version;
  const st=await j('/api/v1/collection').catch(()=>({dats:[],batches:[]}));
  if(!current())return;
  const sourceState=await j('/api/v1/collection/source?all=1').catch(()=>({torrents:[],jobs:[]}));
  if(!current())return;
  const allSources=sourceState.torrents||[];
  const sourceTorrents=allSources.filter(t=>t.game!==false)
    .concat(allSources.filter(t=>t.game===false));
  const hiddenSources=allSources.length-allSources.filter(t=>t.game!==false).length;
  const dats=st.dats||[];
  // The platform each DAT most likely covers, worked out on the server from
  // the DAT name. Only a default: a set with no platform requested every
  // title for nowhere, which is how a first set "did nothing".
  const datPlatforms=st.dat_platforms||{};
  const passMinutes=st.interval_minutes||10;
  const firstPlatform=dats.length?(datPlatforms[dats[0]]||''):'';
  const helpHidden=collectionsHelpHidden();
  const inputStyle='padding:7px 10px;background:var(--bg);color:var(--fg);'
    +'border:1px solid var(--line);border-radius:6px';
  const field=(label,control,hint)=>'<div class="field" style="flex:1;min-width:220px;margin:0">'
    +'<label>'+label+'</label>'+control
    +(hint?'<div class="help" style="margin:0">'+hint+'</div>':'')+'</div>';
  const regionsDefault=(SETTINGS.preferred_regions&&SETTINGS.preferred_regions.length
    ?SETTINGS.preferred_regions:['usa','world','europe','japan'])
    .map(r=>String(r).toLowerCase()).join(',');
  const languagesOpen=(SETTINGS.translation_policy||'exclude')!=='exclude'
    ||(SETTINGS.preferred_languages||[]).length>0;
  $('#page').innerHTML=collectionsHowItWorks(passMinutes,helpHidden)
    +'<div class="card" id="cplan-card"'+(helpHidden?'':' style="margin-top:16px"')+'>'
    +'<div class="row" style="justify-content:space-between;align-items:center">'
    +'<h3 style="margin:0">Plan a set</h3>'
    +'<a href="#collections" id="chelp-show" class="help"'+(helpHidden?'':' style="display:none"')
    +'>How this works</a></div>'
    +(dats.length
      ?'<p class="help" style="margin-top:8px">Compare a DAT with your library. Nothing is '
       +'requested until you press <b>Request missing</b>.</p>'
       +'<div class="row" style="flex-wrap:wrap;gap:12px;align-items:flex-start">'
       +field('DAT (the checklist)','<select id="cdat">'+dats.map(d=>'<option>'+esc(d)+'</option>').join('')+'</select>',
          'From your DAT directory. One DAT lists every game of one system.')
       +field('Platform','<select id="cplat"><option value="">choose the platform this DAT is for</option>'
          +PLATFORMS.map(p=>'<option value="'+esc(p.slug)+'"'+(p.slug===firstPlatform?' selected':'')+'>'
            +esc(p.name)+'</option>').join('')+'</select>',
          'Where these games live in your library. ROMarr picks it from the DAT name when it can; '
          +'missing games are requested for this platform.')
       +'</div>'
       +'<div class="row" style="flex-wrap:wrap;gap:12px;margin-top:12px;align-items:flex-start">'
       +field('Region order','<input id="cregions" value="'+esc(regionsDefault)+'" '
          +'placeholder="usa,world,europe,japan" style="'+inputStyle+'">',
          'Comma-separated, best first. When a game has several dumps, the earliest region in this list wins.')
       +'<div class="field" style="flex:1;min-width:220px;margin:0"><label>Rules</label>'
       +'<label class="help" style="margin:0;text-transform:none;letter-spacing:0;font-weight:400;font-size:12.5px;" title="Keep one dump per game (the best one by your region order) instead of every regional version and revision">'
       +'<input type="checkbox" id="c1g1r" checked> One game, one ROM (1G1R): one dump per game</label>'
       +'<label class="help" style="margin:0;text-transform:none;letter-spacing:0;font-weight:400;font-size:12.5px;" title="Treat the region list as an allowlist: omit a title when no dump matches one of your regions">'
       +'<input type="checkbox" id="cstrict"'+((SETTINGS.region_mode||'prefer')==='strict'?' checked':'')+'> '
       +'Only my regions: skip games with no dump in the list</label></div>'
       +'</div>'
       +'<div class="field" style="margin:12px 0 0"><label>Leave out</label>'
       +'<div class="row" style="flex-wrap:wrap;gap:14px">'
       +[['proto','prototypes'],['beta','betas'],['demo','demos and kiosk'],
         ['hack','hacks and trainers'],['unlicensed','unlicensed and pirate']].map(k=>
          '<label class="help" style="margin:0;text-transform:none;letter-spacing:0;font-weight:400;font-size:12.5px;"><input type="checkbox" class="cex" '
          +'value="'+k[0]+'" checked> '+k[1]+'</label>').join('')
       +'</div><div class="help" style="margin:0">Ticked kinds are not part of the set. Untick one to include it.</div></div>'
       +'<details id="clang"'+(languagesOpen?' open':'')+' style="margin-top:12px">'
       +'<summary class="help" style="cursor:pointer;margin:0">Translations and languages (optional)</summary>'
       +'<div class="row" style="flex-wrap:wrap;gap:12px;margin-top:10px;align-items:flex-start">'
       +field('Fan translations','<select id="ctrans">'
       +[['exclude','Leave them out (published dumps only)'],
         ['fill','Fill gaps: use one only where no dump is in your regions'],
         ['prefer','Prefer: use one over the region winner'],
         ['keep_both','Keep both: original plus translation under Translations/']].map(o=>
          '<option value="'+o[0]+'"'+((SETTINGS.translation_policy||'exclude')===o[0]?' selected':'')
          +'>'+o[1]+'</option>').join('')
       +'</select>','What to do with a fan translation of a game.')
       +field('Translation languages','<input id="ctranslangs" placeholder="'+esc((SETTINGS.translation_langs||['en']).join(', '))+'" '
          +'value="'+esc((SETTINGS.translation_langs||['en']).join(', '))+'" '
          +'style="'+inputStyle+'" title="Comma-separated codes, e.g. de, en">',
          'Which translations count, e.g. <code>en</code> or <code>de, en</code>.')
       +field('Preferred game languages','<input id="cpreflangs" placeholder="Optional: French, English" '
          +'value="'+esc((SETTINGS.preferred_languages||[]).join(', '))+'" '
          +'style="'+inputStyle+'" title="Optional ordered languages, e.g. French, English. Empty disables language filtering.">',
          'Optional. When set, language is picked before region and games in other languages are left out.')
       +'</div></details>'
       +'<div class="row" style="margin-top:14px;gap:10px;align-items:center">'
       +'<button class="btn" id="cplan">Preview plan</button>'
       +'<span class="help" style="margin:0">Reads the DAT and your library. Nothing is downloaded.</span></div>'
      :collectionsNoDat())
    +'<div id="cres" style="margin-top:16px"></div></div>'
    +'<details class="adv" style="margin-top:16px"><summary>Advanced: Fill a set from a whole-set torrent you already have (optional)</summary>'
    +'<div class="card" style="margin-top:8px"><h3>Fill a set from a torrent you already have (optional)</h3>'
    +(sourceState.errors||[]).map(error=>'<div class="panel-note panel-warn">'+esc(error)+'</div>').join('')
    +(hiddenSources>0
      ?'<p class="help" id="csrc-hidden">'+esc(String(hiddenSources))
       +(hiddenSources===1?' torrent that does not look like a game is':' torrents that does not look like games are')
       +' hidden (films, TV, music). '
       +'<a href="#collections" id="csrc-show-all">Show them anyway</a></p>'
      :'')
    +(sourceTorrents.length&&dats.length
      ?'<p class="help">Use this instead of searching when a whole-set torrent (for example a No-Intro pack) '
       +'is already in qBittorrent or Transmission. Pick the DAT and platform above, choose the torrent, then '
       +'<b>Preview source plan</b>. ROMarr downloads only the files your set is missing, one batch at a time '
       +'within the staging budget, checks each against the DAT, imports it, and finally puts the torrent’s '
       +'file selection and paused state back the way they were. The budget limits ROMarr’s staging copies; '
       +'the torrent’s own files stay in the client and need their own space.</p>'
       +'<div class="row" id="csrc-row" style="flex-wrap:wrap'
       +(hiddenSources===allSources.length?';display:none':'')+'">'
       +'<select id="csrc-torrent">'+sourceTorrents.map(t=>
         '<option value="'+esc(t.hash)+'" data-client="'+esc(t.client_id)+'"'
         +(t.game===false?' hidden data-nongame="1"':'')+'>'
         +esc(t.client_name+' · '+t.name+' · '+t.state)+'</option>').join('')+'</select>'
       +'<label class="help" title="The most ROMarr copies out of the torrent at once">Staging budget (GiB) '
       +'<input id="csrc-cap" type="number" min="0.01" step="1" value="100" style="width:90px"></label>'
       +'<button class="btn" id="csrc-plan">Preview source plan</button></div>'
       +'<div id="csrc-out" style="margin-top:10px"></div>'
      :(sourceTorrents.length
        ?'<p class="help">Load a DAT before previewing missing collection files.</p>'
        :'<p class="help">No set torrents found. This part is optional: <b>Request missing</b> above '
         +'searches your configured sources, including enabled game plugins with a download client. '
         +'To use a set torrent you already have, add it to qBittorrent or '
         +'Transmission (and enable that client under <a href="#clients">Download Clients</a> if it is off), '
         +'then come back here.</p>'))
    +'<div id="csrc-jobs" style="margin-top:10px"></div></div></details>'
    +'<div class="card" style="margin-top:16px"><h3>Sets in progress</h3>'
    +'<p class="help">Each set requests a few titles per pass, by itself every '+esc(String(passMinutes))
    +' minutes. <b>Run next</b> does a pass now. Requested games show up under Queue and Wanted like any other request.</p>'
    +'<div id="cbatch"></div></div>';
  const showAllSources=$('#csrc-show-all');
  if(showAllSources)showAllSources.onclick=e=>{
    e.preventDefault();
    document.querySelectorAll('#csrc-torrent option[data-nongame]').forEach(o=>{o.hidden=false;});
    const row=$('#csrc-row'); if(row)row.style.display='';
    const note=$('#csrc-hidden'); if(note)note.textContent='Showing every torrent in the client.';
  };
  const helpPanel=$('#chelp'), helpShow=$('#chelp-show'), helpHide=$('#chelp-hide'), planCard=$('#cplan-card');
  const setHelp=hidden=>{
    collectionsHelpRemember(hidden);
    if(helpPanel&&helpPanel.style)helpPanel.style.display=hidden?'none':'';
    if(helpShow&&helpShow.style)helpShow.style.display=hidden?'':'none';
    if(planCard&&planCard.style)planCard.style.marginTop=hidden?'0':'16px';
  };
  if(helpHide)helpHide.onclick=e=>{if(e&&e.preventDefault)e.preventDefault();setHelp(true);};
  if(helpShow)helpShow.onclick=e=>{if(e&&e.preventDefault)e.preventDefault();setHelp(false);};

  const BATCH_STATE={pending:'waiting for the next pass',running:'requesting',
    paused:'paused',done:'finished'};
  const drawBatches=async()=>{
    if(!current())return;
    const s=await j('/api/v1/collection').catch(()=>({batches:[]}));
    if(!current())return;
    const cb=$('#cbatch');
    const b=s.batches||[];
    cb.innerHTML=b.length
      ?'<table><thead><tr><th>Set</th><th>Progress</th><th>Requested</th>'
       +'<th>Failed</th><th>Left</th><th></th></tr></thead><tbody>'
       +b.map(x=>'<tr data-id="'+esc(x.id)+'"><td>'+esc(x.dat||x.platform||x.id)
         +(x.platform?'<div class="help" style="margin:0">'+esc(x.platform)+'</div>':'')+'</td>'
         +'<td style="min-width:150px"><div style="background:var(--bg);'
         +'border:1px solid var(--line);border-radius:4px;height:16px;overflow:hidden">'
         +'<div style="height:100%;width:'+x.percent+'%;background:var(--accent)"></div>'
         +'</div><span class="help" style="margin:0">'+x.percent+'% — '+esc(BATCH_STATE[x.status]||x.status)+'</span>'
         +(x.waiting?'<div class="help" style="margin:0;color:var(--warn,#d9a23d)">'+esc(x.waiting)+'</div>':'')+'</td>'
         +'<td>'+x.done+'</td><td>'+x.failed
         +((x.failures||[]).length
           ?'<details><summary class="help" style="margin:0;cursor:pointer">why</summary>'
            +'<ul style="margin:6px 0 0 16px">'+x.failures.map(f=>
              '<li class="help" style="margin:0">'+esc(f.title)+' — '+esc(f.reason)+'</li>').join('')
            +'</ul>'+(x.failed>x.failures.length?'<div class="help" style="margin:0">and '
              +(x.failed-x.failures.length)+' more</div>':'')+'</details>'
           :'')+'</td><td>'+x.remaining+'</td>'
         +'<td class="row" style="gap:6px">'
         +(x.remaining&&x.status!=='paused'?'<button class="btn ghost cstep">Run next</button>':'')
         +(x.status==='done'?'':'<button class="btn ghost cact" data-a="'+(x.status==='paused'?'resume':'pause')+'">'
           +(x.status==='paused'?'Resume':'Pause')+'</button>')
         +(x.failed?'<button class="btn ghost cact" data-a="retry">Retry failed</button>':'')
         +'<button class="btn ghost cact" data-a="cancel">'+(x.status==='done'?'Remove':'Cancel')+'</button></td></tr>').join('')
       +'</tbody></table>'
      :'<div class="empty">No set is being acquired yet. Preview a plan above, then press '
       +'<b>Request missing</b>.</div>';

    cb.querySelectorAll('.cstep').forEach(el=>el.onclick=async e=>{
      const id=e.target.closest('tr').dataset.id;
      e.target.disabled=true; e.target.textContent='Running…';
      await j('/api/v1/collection/step',{method:'POST',
        headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});
      drawBatches();
    });
    cb.querySelectorAll('.cact').forEach(el=>el.onclick=async e=>{
      const id=e.target.closest('tr').dataset.id, action=e.target.dataset.a;
      if(action==='cancel'&&!confirm('Remove this set from the list? Titles already requested stay requested.')) return;
      await j('/api/v1/collection/control',{method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({id:id,action:action})});
      drawBatches();
    });
  };
  drawBatches();

  let sourceJobsSeq=0;
  const drawSourceJobs=async()=>{
    if(!current())return;
    const seq=++sourceJobsSeq;
    const state=await j('/api/v1/collection/source').catch(()=>({jobs:[]}));
    if(!current()||seq!==sourceJobsSeq)return;
    const node=$('#csrc-jobs');
    const jobs=state.jobs||[];
    node.innerHTML=jobs.length?'<h4>Selective torrent jobs</h4>'+jobs.map(x=>
      '<div class="row" style="justify-content:space-between;border-top:1px solid var(--line);padding:7px 0">'
      +'<span class="help">'+esc(x.torrent_name)+' · '+esc(x.status)+' · batch '
      +(x.batch||1)+'/'+(x.batches||1)+' · '+(x.done||0)+'/'+(x.total||0)+'</span>'
      +(x.errors||[]).map(error=>'<div class="panel-note panel-warn">'+esc(error)+'</div>').join('')
      +(x.status==='running'?'<span class="row"><button class="btn ghost csrc-step" data-id="'
       +esc(x.id)+'">Run next</button><button class="btn ghost csrc-cancel" data-id="'
       +esc(x.id)+'">Cancel</button></span>'
       :x.status==='restore-needed'?'<button class="btn ghost csrc-restore" data-id="'
       +esc(x.id)+'">Restore torrent priorities</button>':'')
      +'</div>').join(''):'';
    node.querySelectorAll('.csrc-step').forEach(btn=>btn.onclick=async()=>{
      btn.disabled=true;
      const r=await j('/api/v1/collection/source/step',{method:'POST',
        headers:{'Content-Type':'application/json'},body:JSON.stringify({id:btn.dataset.id})});
      if(!current())return;
      if(r.error)toast(r.error);
      else if(r.waiting)toast(r.message||'Still downloading');
      drawSourceJobs();
    });
    node.querySelectorAll('.csrc-restore').forEach(btn=>btn.onclick=async()=>{
      btn.disabled=true;
      const r=await j('/api/v1/collection/source/control',{method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({id:btn.dataset.id,action:'restore'})});
      if(!current())return;
      if(r.error)toast(r.error);
      drawSourceJobs();
    });
    node.querySelectorAll('.csrc-cancel').forEach(btn=>btn.onclick=async()=>{
      if(!confirm('Cancel acquisition and restore the torrent’s original file priorities?'))return;
      btn.disabled=true;
      const r=await j('/api/v1/collection/source/control',{method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({id:btn.dataset.id,action:'cancel'})});
      if(!current())return;
      if(r.error)toast(r.error);
      drawSourceJobs();
    });
  };
  drawSourceJobs();
  const sourceSelect=$('#csrc-torrent');
  const sourcePlanButton=$('#csrc-plan');
  const sourcePlatform=$('#cplat');
  const sourceDat=$('#cdat');
  const sourceCap=$('#csrc-cap');
  let sourcePlanSeq=0;
  const invalidateSourcePreview=()=>{
    sourcePlanSeq++;
    const out=$('#csrc-out');
    if(out)out.innerHTML='<p class="help">Selection changed. Preview the source plan again before starting.</p>';
  };
  // Picking another DAT moves the platform to that DAT's own, until the
  // operator chooses a platform themselves; after that their choice stays.
  let platformChosen=false, settingPlatform=false;
  if(sourcePlatform&&sourcePlatform.addEventListener&&sourceDat&&sourceDat.addEventListener){
    sourcePlatform.addEventListener('change',()=>{
      if(!settingPlatform)platformChosen=true;
      invalidateSourcePreview();
    });
    sourceDat.addEventListener('change',()=>{
      const guess=datPlatforms[sourceDat.value]||'';
      // Until the operator picks a platform, it follows the DAT -- including
      // back to blank, so a DAT with no known platform never inherits the
      // previous DAT's.
      if(!platformChosen&&sourcePlatform.value!==guess){
        settingPlatform=true;
        sourcePlatform.value=guess;
        if(sourcePlatform.dispatchEvent&&typeof Event==='function')
          sourcePlatform.dispatchEvent(new Event('change',{bubbles:true}));
        settingPlatform=false;
      }
      invalidateSourcePreview();
    });
  }
  if(sourceSelect&&sourceSelect.addEventListener)
    sourceSelect.addEventListener('change',invalidateSourcePreview);
  if(sourceCap)sourceCap.addEventListener('input',invalidateSourcePreview);
  const sourceRequest=()=>{
    const opt=sourceSelect.selectedOptions[0];
    const cap=Math.floor((parseFloat(sourceCap.value)||0)*1024*1024*1024);
    return {client_id:opt.dataset.client,torrent_hash:opt.value,
      dat:sourceDat.value,
      platform:sourcePlatform.value.trim()||datPlatforms[sourceDat.value]||'',
      cap_bytes:cap};
  };
  if(sourceSelect&&sourcePlanButton)sourcePlanButton.onclick=async()=>{
    const seq=++sourcePlanSeq;
    const request=sourceRequest();
    const body=JSON.stringify(request);
    const matchesPreview=()=>seq===sourcePlanSeq&&body===JSON.stringify(sourceRequest());
    const out=$('#csrc-out');
    out.innerHTML='<div class="empty">Reading source file list…</div>';
    const d=await j('/api/v1/collection/source/plan',{method:'POST',
      headers:{'Content-Type':'application/json'},body});
    if(!current()||!matchesPreview())return;
    if(d.error){out.innerHTML='<div class="panel-note panel-warn">'+esc(d.error)+'</div>';return;}
    const groups=(d.batches||[]).flatMap((b,n)=>
      (b.groups||[]).map(g=>'<li>Batch '+(n+1)+': '+esc(g.title)+' · '
       +g.files.length+' file(s) · '+fmtBytes(g.size)+'</li>')).join('');
    out.innerHTML='<p class="help">'+d.matched_titles+' missing title(s) matched in '
      +(d.batches||[]).length+' batch(es); '+fmtBytes(d.total_bytes)
      +' staged payload plus '+fmtBytes(d.reserve_bytes)+' piece reserve.</p>'
      +'<ul>'+groups+'</ul>'
      +(d.skipped||[]).map(x=>'<p class="help">'+esc(x.title)+': '+esc(x.reason)+'</p>').join('')
      +((d.unmatched||[]).length?'<details><summary class="help">Unmatched titles ('+
        d.unmatched.length+')</summary><div class="help">'+d.unmatched.map(x=>
        esc(x.title)+' — '+esc(x.reason)).join('<br>')+'</div></details>':'')
      +'<button class="btn" id="csrc-start"'+(request.platform?'':' disabled')+'>Start selective acquisition</button>'
      +(request.platform?'':'<span class="help" style="margin-left:8px">Choose the <b>Platform</b> in '
        +'<b>Plan a set</b> above, then preview again.</span>');
    const start=$('#csrc-start');
    start.onclick=async()=>{
      if(!current()||seq!==sourcePlanSeq)return;
      if(!matchesPreview()){invalidateSourcePreview();return;}
      if(!request.platform){start.disabled=true;return;}
      if(!confirm('Start this selective torrent workflow? ROMarr will temporarily change the selected torrent’s file priorities and restore their original values when the job ends or is cancelled.'))return;
      start.disabled=true;
      const r=await j('/api/v1/collection/source/start',{method:'POST',
        headers:{'Content-Type':'application/json'},body});
      if(!current())return;
      if(r.error){toast(r.error);start.disabled=!request.platform;return;}
      toast('Selective acquisition started');
      drawSourceJobs();
    };
  };

  enhancePlatformSelect($('#cplat'));
  const planBtn=$('#cplan');
  if(!planBtn) return;
  let cplanSeq=0;
  planBtn.onclick=async()=>{
    const out=$('#cres');
    const seq=++cplanSeq;
    out.innerHTML='<div class="empty">Planning…</div>';
    const ex=[...document.querySelectorAll('.cex')].filter(c=>c.checked)
      .map(c=>c.value);
    const previewPolicy={
      dat:$('#cdat').value,
      platform:$('#cplat').value,
      one_game_one_rom:$('#c1g1r').checked,
      regions:($('#cregions').value.trim()||'').split(',').map(s=>s.trim()).filter(Boolean),
      region_mode:$('#cstrict').checked?'strict':'prefer',
      translation_policy:$('#ctrans').value,
      translation_langs:($('#ctranslangs').value.trim()||'').split(',').map(s=>s.trim()).filter(Boolean),
      preferred_languages:($('#cpreflangs').value.trim()||'').split(',').map(s=>s.trim()).filter(Boolean),
      exclude:ex,
    };
    const q='dat='+encodeURIComponent(previewPolicy.dat)
      +'&platform='+encodeURIComponent(previewPolicy.platform)
      +'&onegame='+(previewPolicy.one_game_one_rom?'1':'0')
      +'&regions='+encodeURIComponent(previewPolicy.regions.join(','))
      +'&region_mode='+previewPolicy.region_mode
      +'&translation_policy='+encodeURIComponent(previewPolicy.translation_policy)
      +'&translation_langs='+encodeURIComponent(previewPolicy.translation_langs.join(','))
      +'&preferred_languages='+encodeURIComponent(previewPolicy.preferred_languages.join(','))
      +'&exclude='+encodeURIComponent(previewPolicy.exclude.join(','));
    const d=await j('/api/v1/collection/plan?'+q).catch(()=>({error:'plan failed'}));
    if(!current()||seq!==cplanSeq)return;
    if(d.error){out.innerHTML='<div class="panel-note panel-warn">'+esc(d.error)+'</div>';return;}
    out.innerHTML=collectionsPlanHtml(d,previewPolicy.platform,passMinutes);
    wireCollectionPlanRows(out,d.titles);
    const startBtn=$('#cstart');
    if(!startBtn)return;
    startBtn.onclick=async e=>{
      e.target.disabled=true; e.target.textContent='Queueing…';
      const r=await j('/api/v1/collection/start',{method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({
          ...previewPolicy,
          per_pass:parseInt($('#cpp').value,10)||5})});
      if(!current())return;
      if(r.error){
        toast(r.error);
        e.target.disabled=false; e.target.textContent='Request '+d.counts.missing+' missing';
        return;
      }
      toast(r.queued?('Queued '+r.queued+' titles. See Sets in progress below.'):(r.message||'Nothing to queue'));
      e.target.textContent='Queued';
      drawBatches();
    };
  };
};

// The dismissible "How this works" panel. Remembered per browser only: it is
// a convenience, so a private window or blocked storage simply shows it again.
const COLLECTIONS_GUIDE='https://github.com/BlizzHacker/romarr/blob/main/docs/COLLECTIONS.md';
const COLLECTIONS_HELP_KEY='romarr.collections.help.hidden';
function collectionsHelpHidden(){
  try{return localStorage.getItem(COLLECTIONS_HELP_KEY)==='1';}catch(_){return false;}
}
function collectionsHelpRemember(hidden){
  try{
    if(hidden)localStorage.setItem(COLLECTIONS_HELP_KEY,'1');
    else localStorage.removeItem(COLLECTIONS_HELP_KEY);
  }catch(_){}
}
function collectionsHowItWorks(passMinutes,hidden){
  return '<div class="card" id="chelp"'+(hidden?' style="display:none"':'')+'>'
    +'<div class="row" style="justify-content:space-between;align-items:center">'
    +'<h3 style="margin:0">How Collections works</h3>'
    +'<button class="btn ghost" id="chelp-hide" title="Hide this panel. Bring it back with How this works.">Hide</button></div>'
    +'<p class="help" style="margin-top:8px">A collection is a whole set for one system, such as every USA '
    +'SNES game. A DAT is the checklist for that set. ROMarr compares it with what is on disk and requests '
    +'only what is missing.</p>'
    +'<ol class="help" style="margin:0 0 8px 18px;padding:0">'
    +'<li><b>Load a DAT</b> (No-Intro for cartridges, Redump for discs) under '
    +'<a href="#media">Settings → Media Management</a>.</li>'
    +'<li><b>Pick the DAT and its platform</b> below. ROMarr fills in the platform when the DAT name says which system it is.</li>'
    +'<li><b>Choose your rules</b>: one game, one ROM, your region order, and what to leave out.</li>'
    +'<li><b>Preview the plan</b>. Nothing is downloaded. You see what you have, what is missing, and why each dump was picked.</li>'
    +'<li><b>Request the missing games</b>. ROMarr works through them a few at a time, every '
    +esc(String(passMinutes))+' minutes, through your indexers and download clients. Imports are checked against the DAT.</li>'
    +'</ol>'
    +'<p class="help" style="margin:0">Already have a whole-set torrent in qBittorrent or Transmission? '
    +'Use <b>Fill a set from a torrent you already have</b> instead of searching. '
    +'<a href="'+COLLECTIONS_GUIDE+'" target="_blank" rel="noopener">Read the Collections guide</a> '
    +'for worked examples and what every status means.</p></div>';
}
function collectionsNoDat(){
  return '<div class="empty-cat"><b>No DAT loaded yet</b>'
    +'<p class="help" style="margin:8px 0 0">A DAT is the checklist of every game in a set. '
    +'Collections needs at least one.</p>'
    +'<ol class="help" style="text-align:left;display:inline-block;margin:12px auto 0">'
    +'<li>Download the DAT for your system: <a href="https://datomatic.no-intro.org" target="_blank" rel="noopener">No-Intro</a> '
    +'for cartridges, <a href="http://redump.org/downloads/" target="_blank" rel="noopener">Redump</a> for discs.</li>'
    +'<li>Unzip the <code>.dat</code> files into one folder ROMarr can read.</li>'
    +'<li>Enter that folder as <b>DAT directory</b> under <a href="#media">Settings → Media Management</a> and save.</li>'
    +'<li>Come back here. Large DATs can take a minute to load.</li></ol>'
    +'<p class="help" style="margin:10px 0 0"><a href="'+COLLECTIONS_GUIDE+'" target="_blank" rel="noopener">'
    +'Read the Collections guide</a></p></div>';
}
function collectionsPlanHtml(d,platform,passMinutes){
  const c=d.counts;
  const scan=d.library_scan;
  const scanned=scan?(scan.folders||[]).map(f=>{
    const result=f.files==null?'unavailable':f.files.toLocaleString()+' files scanned';
    return '<p class="help" style="margin:4px 0"><code>'+esc(f.path)+'</code> · '+result+'</p>';
  }).join(''):'';
  const scanNote=scan&&scan.used_cache
    ?'<p class="help" style="margin:4px 0 12px">Used '+scan.cached_rows.toLocaleString()
      +' cached library entries. Check the library mount and platform folder for a complete disk scan.</p>':'';
  const tile=(n,label,colour,hint)=>'<div style="flex:1;min-width:110px;padding:10px 12px;'
    +'background:var(--bg);border:1px solid var(--line);border-radius:6px"'
    +(hint?' title="'+esc(hint)+'"':'')+'>'
    +'<div style="font-size:22px;font-weight:600;color:'+colour+'">'+n+'</div>'
    +'<div class="help" style="margin:0">'+label+'</div></div>';
  const action=c.missing
    ?(platform
      ?'<div class="row" style="align-items:center;gap:10px"><button class="btn" id="cstart">Request '+c.missing
       +' missing</button>'
       +'<label class="help" style="margin:0" title="How many titles each pass requests">'
       +'<input id="cpp" type="number" min="1" max="50" value="5" style="width:60px;padding:5px;'
       +'background:var(--bg);color:var(--fg);border:1px solid var(--line);border-radius:4px"> per pass, every '
       +esc(String(passMinutes))+' minutes</label></div>'
      :'<div class="panel-note panel-warn">Choose the platform this DAT is for, then preview again. '
       +'Without a platform ROMarr cannot read the right library folder or file the games it finds.</div>')
    :'<div class="panel-note">Nothing is missing. Every title this plan expects is already in your library.</div>';
  return '<div class="row" style="gap:10px;flex-wrap:wrap">'
    +tile(c.expected,'in the set','var(--fg)','Titles the DAT lists that fit your rules')
    +tile(c.have,'you have','var(--ok)','In the set and already on disk')
    +tile(c.missing,'missing','var(--warn)','In the set and not found on disk')
    +tile(c.bad,'bad dumps','var(--bad)','On disk, but the DAT marks the dump as bad')
    +tile(c.excluded,'left out by your rules','var(--dim)','Prototypes, betas, demos and the other kinds you ticked')
    +((c.region_omitted||0)?tile(c.region_omitted,'omitted — no dump in your regions','var(--dim)'):'')
    +((c.language_omitted||0)?tile(c.language_omitted,'omitted — language not in preference','var(--dim)'):'')
    +((c.unknown_language||0)?tile(c.unknown_language,'unknown language (not counted)','var(--dim)'):'')
    +'</div>'
    +'<p class="help" style="margin:12px 0">'+esc(d.dat)+(d.dat_version?' ('+esc(d.dat_version)+')':'')
    +' — region order '+esc((d.policy.regions||[]).join(' → '))
    +((d.policy.preferred_languages||[]).length?' · preferred languages '+esc(d.policy.preferred_languages.join(' → ')):'')
    +(d.policy.region_mode==='strict'?' (strict: titles without a matching-region dump are omitted)':'')+'.</p>'
    +scanned+scanNote
    +action
    +'<div class="row" style="margin-top:14px;gap:10px;flex-wrap:wrap">'
    +'<label>Show <select data-plan-status>'
    +'<option value="">All statuses</option><option value="missing">Missing only</option>'
    +'<option value="bad">Bad dumps</option><option value="verified">Verified</option>'
    +'<option value="unknown">Present only</option></select></label>'
    +'<label>Sort <select data-plan-order><option value="title">Title</option>'
    +'<option value="status">Status (missing first)</option></select></label></div>'
    +'<table style="margin-top:8px"><thead><tr><th>Title</th><th>Status</th>'
    +'<th>Why this dump</th></tr></thead><tbody data-plan-rows></tbody></table>'
    +'<div class="row" style="align-items:center;gap:10px">'
    +'<button class="btn ghost" data-plan-prev type="button">Previous</button>'
    +'<button class="btn ghost" data-plan-next type="button">Next</button>'
    +'<span class="help" data-plan-range role="status"></span></div>'
    +((d.unknown_language_titles||[]).length
      ?'<details style="margin-top:14px"><summary class="help" style="margin:0;cursor:pointer">'
       +'Unknown language metadata ('+d.unknown_language_titles.length+' games — not counted as missing)</summary>'
       +'<table style="margin-top:8px"><thead><tr><th>Title</th><th>Status</th><th>Note</th></tr></thead><tbody>'
       +d.unknown_language_titles.slice(0,200).map(u=>
         '<tr><td>'+esc(u.name)+'</td><td><span class="pill">'+esc(u.status||'missing')+'</span></td><td class="help" style="margin:0">'+esc(u.why||'')+'</td></tr>'
       ).join('')+'</tbody></table></details>':'');
}


function wireCollectionPlanRows(root,titles){
  const status=root.querySelector('[data-plan-status]'), order=root.querySelector('[data-plan-order]');
  const prev=root.querySelector('[data-plan-prev]'), next=root.querySelector('[data-plan-next]');
  const body=root.querySelector('[data-plan-rows]'), range=root.querySelector('[data-plan-range]');
  const pageSize=300, rank={missing:0,bad:1,unknown:2,verified:3};
  let offset=0, filtered=[];
  const pill=t=>t.status==='verified'
    ?'<span class="pill" style="background:var(--ok);color:#08210d" title="On disk and hash-verified against the DAT">verified</span>'
    :t.status==='bad'
      ?'<span class="pill" style="background:var(--bad);color:#2a0b0b" title="On disk, but a DAT marks this dump as bad. Replace it.">bad dump</span>'
      :t.status==='missing'
        ?'<span class="pill" style="background:var(--warn);color:#2a1c05" title="Not found in this platform’s library folder">missing</span>'
        :'<span class="pill" title="Matched by name or ZIP metadata. ROMarr has not verified the file contents.">present</span>';

  const draw=()=>{
    body.innerHTML=filtered.slice(offset,offset+pageSize).map(t=>{
      const clones=(t.discarded||[]).length
        ?'<details><summary class="help" style="margin:0;cursor:pointer">'
         +t.discarded.length+' other dump'+(t.discarded.length>1?'s':'')+'</summary>'
         +'<ul style="margin:6px 0 0 16px">'+t.discarded.map(x=>
           '<li class="help" style="margin:0">'+esc(x.name)+' — '+esc(x.why)+'</li>').join('')
         +'</ul></details>':'';
      return '<tr><td>'+esc(t.name)
        +(t.outside_preference?' <span class="pill" title="No dump in your preferred regions; kept so the game is not lost">outside regions</span>':'')
        +'</td><td>'+pill(t)+'</td><td class="help" style="margin:0">'+esc(t.why)
        +clones+'</td></tr>';

    }).join('')||'<tr><td colspan="3">No titles match this filter.</td></tr>';
    prev.hidden=next.hidden=filtered.length<=pageSize;
    prev.disabled=!offset;
    next.disabled=offset+pageSize>=filtered.length;
    range.textContent=filtered.length?('Showing '+(offset+1)+'–'
      +Math.min(offset+pageSize,filtered.length)+' of '+filtered.length+' titles'):'0 titles';
  };
  const refresh=()=>{
    offset=0;
    filtered=status.value?titles.filter(t=>(t.status||'unknown')===status.value):titles.slice();
    const byName=(a,b)=>a.name.localeCompare(b.name,undefined,{sensitivity:'base',numeric:true});
    filtered.sort(order.value==='status'
      ?(a,b)=>(rank[a.status]??2)-(rank[b.status]??2)||byName(a,b)
      :byName);
    draw();
  };
  status.onchange=order.onchange=refresh;
  prev.onclick=()=>{offset=Math.max(0,offset-pageSize);draw();};
  next.onclick=()=>{offset+=pageSize;draw();};
  refresh();
}

RENDER.manualimport=async()=>{
  $('#page').innerHTML='<div class="card"><h3>Manual Import</h3>'
    +'<p class="help">Point ROMarr at a directory you already have. It works out '
    +'which platform each file belongs to and verifies against your DATs, then '
    +'you choose what to adopt.</p>'
    +'<div class="row"><input id="mipath" placeholder="/downloads/roms" '
    +'style="flex:1;padding:8px 12px;background:var(--bg);color:var(--fg);'
    +'border:1px solid var(--line);border-radius:6px">'
    +'<button class="btn" id="miscan">Scan</button></div>'
    +'<div id="mires" style="margin-top:14px"></div></div>';

  const opts=sel=>PLATFORMS.map(p=>'<option value="'+esc(p.slug)+'"'
      +(p.slug===sel?' selected':'')+'>'+esc(p.name)+'</option>').join('');

  // The distinction the whole page turns on. UNKNOWN means "not in the DAT you
  // loaded" -- normal for homebrew, translations and anything newer than your
  // DAT -- and must never be presented as a problem. Only a bad dump is.
  const verdict=v=>v==='verified'
    ? '<span class="pill" style="background:var(--ok);color:#08210d">verified</span>'
    : v==='bad-dump'
      ? '<span class="pill" style="background:var(--bad);color:#2a0b0b">bad dump</span>'
      : '<span class="pill" title="Not in your DAT. Often perfectly fine.">unknown</span>';

  // The bytes' opinion when it contradicts the platform. A warning, never a
  // refusal: shown on the scan row and again on the import result, because
  // the operator may have picked the other platform after the scan.
  const headerPill=x=>x.header_says
    ? '<br><span class="pill" style="background:var(--warn);color:#2a1c05" title="'
      +esc(x.header_detail||'')+'">header says '+esc(x.header_says)+'</span>'
    : '';

  async function adopt(row, force){
    const btn=row.querySelector('.mi-go');
    const st=row.querySelector('.mi-st');
    btn.disabled=true; st.textContent='Importing…';
    const d=await j('/api/v1/manualimport',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({path:row.dataset.path,
        platform:row.querySelector('.mi-pf').value, force:!!force})})
      .catch(()=>({ok:false,refused:[{reason:'request failed'}]}));

    if(d.ok){
      const one=d.imported[0]||{};
      st.innerHTML=(one.forced
        ? '<span style="color:var(--warn)">imported (forced)</span>'
        : '<span style="color:var(--ok)">imported</span>')+headerPill(d);
      btn.remove();
      row.querySelector('.mi-pf').disabled=true;
      return;
    }
    const bad=(d.refused||[])[0]||{};
    st.innerHTML='<span style="color:var(--bad)">'+esc(bad.reason||'refused')+'</span>';
    btn.disabled=false;
    if(bad.needs_force){
      // Never a silent reinterpretation: forcing is a second, separate act,
      // and the button says exactly what it does.
      btn.textContent='Import anyway';
      btn.style.background='var(--bad)';
      btn.onclick=()=>{
        if(confirm('This file did not match a known dump.\n\n'
          +'Import it anyway? It will be recorded as a forced import, and '
          +'ROMarr will not claim it is verified.')) adopt(row,true);
      };
    }
  }

  const miView=typeof pageVersion==='number'?pageVersion:null;
  let miScanId=0;
  const miPageSize=200;
  async function scanPage(path, offset){
    const run=++miScanId;
    const out=$('#mires');
    out.innerHTML='<div class="empty">Scanning…</div>';
    let d;
    try{
      const params=new URLSearchParams({path,offset,limit:miPageSize});
      const r=await fetch('/api/v1/manualimport?'+params);
      const text=await r.text();
      try{ d=JSON.parse(text); }catch(_){ d={error:'Scan failed (HTTP '+r.status+'): '+(text.slice(0,200)||r.statusText||'empty response')}; }
      if(!r.ok && !d.error) d.error='Scan failed (HTTP '+r.status+' '+r.statusText+')';
    }catch(err){
      d={error:'Scan request failed: '+(err&&err.message?err.message:String(err))};
    }
    if(run!==miScanId||(miView!==null&&miView!==pageVersion)||!out.isConnected)return;
    if(d.error){out.innerHTML='<div class="panel-note panel-warn">'+esc(d.error)+'</div>';return;}
    const c=d.candidates||[];
    const warns=Array.isArray(d.warnings)&&d.warnings.length
      ? '<div class="panel-note panel-warn">'+d.warnings.map(w=>esc(w)).join('<br>')+'</div>' : '';
    out.innerHTML=warns+'<p class="help">'+(c.length?'Showing '+(offset+1)+'–'+(offset+c.length):'No results on this page')+'</p>'
      +'<div class="row" style="margin-bottom:10px">'
      +(offset?'<button class="btn ghost" id="miprev">Previous page</button>':'')
      +(d.next_offset!=null?'<button class="btn ghost" id="minext">Next page</button>':'')+'</div>'
      +(c.length
        ?'<div class="row" style="margin-bottom:10px">'
         +'<button class="btn ghost" id="miall">Import verified files on this page</button></div>'
         +'<table><thead><tr><th>File</th><th>Platform</th><th>Why</th>'
         +'<th>DAT</th><th></th><th></th></tr></thead><tbody>'
         +c.map(x=>'<tr data-path="'+esc(x.path||'')+'" '
           +'data-verdict="'+esc(x.verdict)+'">'
           +'<td>'+esc(x.filename)+'</td>'
           +'<td><select class="mi-pf">'+opts(x.platform)+'</select></td>'
           +'<td class="help" style="margin:0">'+esc(x.reason)+'</td>'
           +'<td>'+(x.hollow?'<span class="pill" style="background:var(--bad);color:#2a0b0b" title="'+esc(x.hollow)+'">EMPTY FILE</span><br>':'')+verdict(x.verdict)+headerPill(x)+'</td>'
           +'<td><button class="btn mi-go">Import</button></td>'
           +'<td class="mi-st help" style="margin:0"></td></tr>').join('')
         +'</tbody></table>'
        :'<div class="empty-cat"><b>Nothing importable there</b>'
         +'Check the path, or that the files carry extensions ROMarr knows.</div>');

    const prev=out.querySelector('#miprev'), next=out.querySelector('#minext');
    if(prev)prev.onclick=()=>scanPage(path,Math.max(0,offset-miPageSize));
    if(next)next.onclick=()=>scanPage(path,d.next_offset);
    out.querySelectorAll('.mi-pf').forEach(el=>enhancePlatformSelect(el));
    out.querySelectorAll('tbody tr').forEach(row=>{
      const btn=row.querySelector('.mi-go');
      if(btn) btn.onclick=()=>adopt(row,false);
    });
    const all=out.querySelector('#miall');
    if(all) all.onclick=async()=>{
      all.disabled=true;
      // Verified only. A bulk button that also forced bad dumps would be a
      // way to override verification without ever deciding to.
      for(const row of out.querySelectorAll('tbody tr[data-verdict="verified"]')){
        if(row.querySelector('.mi-go')) await adopt(row,false);
      }
      all.disabled=false;
    };
  }
  $('#miscan').onclick=()=>scanPage($('#mipath').value,0);
};


RENDER.health=async()=>{
  const viewVersion=typeof pageVersion==='number'?pageVersion:null;
  const runId=RENDER._healthRunId=(RENDER._healthRunId||0)+1;
  const current=()=>runId===RENDER._healthRunId
    &&(typeof activePage!=='string'||activePage==='health')
    &&(viewVersion===null||pageVersion===viewVersion);
  $('#page').innerHTML='<div class="card"><h3>Health</h3><p class="help">Checking every '
    +'connected service, tool, task and folder. This can take up to half a minute '
    +'if something is not answering.</p></div>';
  const r=await j('/api/v1/health/report').catch(()=>null);
  if(!current())return;
  if(!r||!r.findings){
    $('#page').innerHTML='<div class="panel-note panel-warn">Could not read the health report.</div>';
    return;
  }
  const label={error:'Problem',warning:'Warning',info:'Note'};
  const tone={error:'failed',warning:'queued',info:'grabbed'};
  const age=s=>s==null?'never':s<3600?Math.max(1,Math.round(s/60))+' min ago'
    :s<172800?Math.round(s/3600)+' h ago':Math.round(s/86400)+' days ago';
  const item=f=>`<div class="card" data-sev="${esc(f.severity)}" data-finding="${esc(f.id)}">
    <h3><span class="pill ${tone[f.severity]||''}">${esc(label[f.severity]||f.severity)}</span>
      ${esc(f.title)}</h3>
    <p>${esc(f.explanation)}</p>
    <p><b>What to do:</b> ${esc(f.fix)}</p>
    ${f.detail?`<p class="help"><code>${esc(f.detail)}</code></p>`:''}
    <div>${(f.fixes||[]).map(x=>`<button class="btn ghost" data-fix="${esc(x.id)}"
      data-destructive="${x.destructive?1:0}" data-confirm="${esc(x.confirm||'')}">${
      esc(x.label)}${x.destructive?' (asks first)':''}</button>`).join(' ')}
      <span class="help fix-result" style="margin-left:8px"></span></div></div>`;
  const b=r.backup||{};
  $('#page').innerHTML=`<div class="card">
    <div class="row" style="justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:6px">
      <div><h3 style="margin:0">System Health</h3>
        <div style="margin-top:4px"><span class="dot ${r.status==='ok'?'up':'down'}"></span> <b>${esc(r.summary)}</b>
        <span class="dim" style="font-size:12px;margin-left:8px">Checked ${r.checks_run} areas in ${esc(r.took_seconds)} s &middot; Backup: ${b.exists?esc(age(b.age_seconds)):'none yet'}</span></div></div>
      <div class="row" style="gap:8px;flex-wrap:wrap">
        <button class="btn" id="health-recheck">Check again</button>
        <button class="btn ghost" data-fix="create-backup">Back up settings</button>
        <a class="btn ghost" href="/api/v1/health/support-bundle" download>Support bundle</a>
        <span class="help fix-result" role="status"></span>
      </div>
    </div>
    <details class="disclosure" style="margin:8px 0 0"><summary>What is in the support bundle?</summary>
      <p class="help" style="margin:0">Includes this report, status, settings, tasks, queue and recent logs. Passwords, API keys, tokens, credentials inside URLs, e-mail addresses and personal folder names are redacted automatically. Review before sharing.</p>
    </details></div>
    ${r.findings.length?r.findings.map(item).join(''):
      '<div class="card"><p>Nothing needs attention.</p></div>'}
    <div class="card"><h3>Library Doctor &amp; Revision Upgrades</h3>
      <p class="help">Read-only library health audit (0–100 score, broken .cue sets, 0-byte files, multi-disc-safe duplicates, CHD/RVZ space savings) and No-Intro/Redump retail upgrade scanner.</p>
      <div class="row" style="gap:8px;flex-wrap:wrap">
        <button class="btn" id="run-library-doctor">Run Library Doctor</button>
        <button class="btn ghost" id="run-rev-upgrades">Scan Revision Upgrades</button>
      </div>
      <div id="doctor-out" style="margin-top:12px"></div>
      <div id="upgrades-out" style="margin-top:12px"></div>
    </div>`;
  $('#health-recheck').onclick=()=>RENDER.health();
  const fmtMB=b=>b>=1073741824?(b/1073741824).toFixed(2)+' GB':(b/1048576).toFixed(1)+' MB';
  const docBtn=$('#run-library-doctor');
  if(docBtn) docBtn.onclick=async()=>{
    const out=$('#doctor-out');
    docBtn.disabled=true; out.innerHTML='<p class="help">Scanning library…</p>';
    const d=await j('/api/v1/doctor/scan').catch(()=>({ok:false,error:'Scan failed'}));
    docBtn.disabled=false;
    if(!current())return;
    if(!d.ok){out.innerHTML='<p class="help" style="color:var(--warn)">'+esc(d.error||'Scan failed')+'</p>';return;}
    const s=d.summary||{};
    out.innerHTML=`<div class="row" style="gap:10px;flex-wrap:wrap">
      <span class="pill" style="background:var(--ok);color:#08210d">Health Score: ${d.health_score}/100</span>
      <span class="pill">Files: ${d.total_files}</span>
      <span class="pill">Broken .cue: ${s.broken_cues||0}</span>
      <span class="pill">Empty files: ${s.empty_files||0}</span>
      <span class="pill">Duplicate groups: ${s.duplicate_groups||0} (${fmtMB(s.duplicate_reclaimable_bytes||0)})</span>
      <span class="pill">CHD/RVZ savings: ~${fmtMB(s.estimated_compression_savings_bytes||0)} (${s.compressible_disc_count||0} discs)</span>
    </div>`;
  };
  const upBtn=$('#run-rev-upgrades');
  if(upBtn) upBtn.onclick=async()=>{
    const out=$('#upgrades-out');
    upBtn.disabled=true; out.innerHTML='<p class="help">Scanning library revisions…</p>';
    const u=await j('/api/v1/upgrades/revisions').catch(()=>({scanned:0,upgradeable_count:0,opportunities:[]}));
    upBtn.disabled=false;
    if(!current())return;
    const rows=(u.opportunities||[]).slice(0,25).map(o=>`<li><b>${esc(o.title)}</b> (${esc(o.platform||'—')}) — <span class="pill">${esc(o.current_tier)}</span> → <span class="pill">retail</span></li>`).join('');
    out.innerHTML=`<p><b>${u.upgradeable_count||0}</b> upgrade opportunities across <b>${u.scanned||0}</b> scanned games.</p>${rows?`<ul>${rows}</ul>`:'<p class="help">All scanned games are already retail releases.</p>'}`;
  };
  document.querySelectorAll('[data-fix]').forEach(btn=>btn.onclick=async()=>{
    const out=btn.parentElement.querySelector('.fix-result');
    const destructive=btn.dataset.destructive==='1';
    if(destructive&&!window.confirm((btn.dataset.confirm||'Run this repair?')
        +'\n\nIt cannot be undone automatically and needs a settings backup '
        +'less than a day old.'))return;
    btn.disabled=true; out.textContent='Working…';
    const res=await j('/api/v1/health/fix',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify({id:btn.dataset.fix,confirm:destructive})}).catch(()=>({ok:false,message:'The request failed.'}));
    if(!current())return;
    out.textContent=res.message||(res.ok?'Done.':'It did not work.');
    btn.disabled=false;
    if(res.ok&&btn.dataset.fix!=='create-backup')setTimeout(()=>{if(current())RENDER.health();},1200);
  });
};

RENDER.tasks=async()=>{
  const d=await j('/api/v1/system/tasks').catch(()=>({items:[]}));
  const every=s=>!s?'off'
    :s%3600===0?`every ${s/3600} h`
    :s%60===0?`every ${s/60} min`:`every ${s} s`;
  const scheduled=(d.items||[]).map(t=>[t.name,t.label,t]);
  const manualOnly=[['RefreshLibrary','Re-read the library from RomM',null],
    ['Decompress','Preview batch decompression: Run lists what would happen to each '
     +'file and changes nothing. A real run is started through the API '
     +'(POST /api/v1/decompress): CHD, RVZ, NSZ and the other compressed images go '
     +'to Compressatorium, set by COMPRESSATORIUM_URL or the Compressatorium plugin '
     +'on the ROM Hub page, and RAR sets and multi-file archives are extracted by '
     +'ROMarr itself. Every output is verified against the DATs, and originals are '
     +'deleted only when they verified and the API call asked for it. Needs '
     +'<a href="#media">Decompression folder</a> set under Media Management.',null]];
  $('#page').innerHTML=`<div class="card"><h3>Tasks</h3>
    <p class="help">The service runs these on its own clock &mdash; intervals live
      under Settings &rarr; General. Run starts one now regardless.</p>
    <table><thead><tr><th>Task</th><th>Schedule</th><th>Last ran</th>
      <th>Result</th><th></th></tr></thead><tbody>
    ${scheduled.concat(manualOnly).map(([n,label,t])=>`<tr><td><b>${n}</b>
      <div style="color:var(--dim);font-size:12px">${esc(label)}</div></td>
      <td>${t?every(t.interval_seconds):'manual only'}</td>
      <td style="color:var(--dim)" title="${esc(t&&t.last_run||'')}">${t&&t.last_run?esc(fmtDateTime(t.last_run)):'—'}</td>
      <td style="color:var(--dim);font-size:12px">${
        t&&t.last_error?`<span style="color:var(--warn)">${esc(t.last_error)}</span>`
        :esc((t&&t.last_result)||'—')}</td>
      <td style="text-align:right"><button class="btn ghost" data-task="${n}">Run</button></td>
      </tr>`).join('')}</tbody></table></div>`;
  document.querySelectorAll('[data-task]').forEach(b=>b.onclick=async()=>{
    b.disabled=true; b.textContent='Running…';
    // Decompress from the Tasks page is always a dry run: extraction is
    // minutes-to-hours of service work and a mis-click must not start it on
    // the whole library. The real run is an API call with an explicit
    // directory -- and only that call can authorise deletion.
    const body={name:b.dataset.task};
    if(b.dataset.task==='Decompress') body.dry_run=true;
    const r=await j('/api/v1/command',{method:'POST',
      headers:{'content-type':'application/json'},
      body:JSON.stringify(body)});
    toast(r.message||(r.scanned!==undefined?`Scanned ${r.scanned} (dry run)`:'Done'));
    go('tasks'); refreshCounts();
  });
};

let LOG_TIMER=null;
RENDER.update=async()=>{
  const viewVersion=typeof pageVersion==='number'?pageVersion:null;
  const updateRequest=async(url,options,timeout=60000)=>{
    const controller=new AbortController();
    const deadline=timeout===null?null:globalThis.setTimeout(()=>controller.abort(),timeout);
    try{
      const response=await fetch(url,{...options,signal:controller.signal});
      if(!response.ok){
        const body=await response.json().catch(()=>null);
        const error=Error(body?.error||body?.message||(response.status===401?'Sign in to ROMarr and try again.':response.status===403?'ROMarr blocked this request. Check your access before trying again.':'Couldn’t complete the request. Please try again later.'));
        error.responseStatus=response.status;
        error.code=body?.code;
        throw error;
      }
      return await response.json();
    }catch(error){
      if(controller.signal.aborted)throw Error('The request timed out.');
      throw error;
    }finally{
      if(deadline!==null)globalThis.clearTimeout(deadline);
    }
  };
  const readUpdateStatus=timeout=>updateRequest('/api/v1/update',{cache:'no-store'},timeout).catch(()=>null);
  const currentUpdate=()=>((typeof activePage!=='string'||activePage==='update')
    &&(viewVersion===null||pageVersion===viewVersion));
  if(!currentUpdate())return;
  const view=RENDER.update.view??={expandedPlugins:new Set(),releaseDetails:new Set(),switchFailures:new Map()};
  const installStorageKey='romarr-update-install';
  const systemLogMessage='Check the system log for details.';
  const lxcOfflineMessage='ROMarr didn’t come back online. Open the ROMarr container’s console in Proxmox to check the update log.';
  const lxcStoppedMessage='The installation stopped. '+systemLogMessage;
  const lxcRestoredMessage='ROMarr has been restored to the previous build.';
  const lxcRecoveryMessage='ROMarr couldn’t recover after the update failed. '+systemLogMessage;
  const lxcFailure=status=>{
    const message=status?.lxc_update_result;
    if(message===lxcRestoredMessage)return ['Update Failed',message];
    if(message===lxcRecoveryMessage)return ['Recovery Required',message];
    if(message?.startsWith('The LXC update stopped')||message===lxcStoppedMessage)return ['Update Failed',lxcStoppedMessage];
    return null;
  };
  const installDeadline=25*60*1000, installVerificationWindow=60*1000;
  const installTimeRemaining=record=>Date.now()<(record.verificationDeadline||record.started+installDeadline);
  const installRecord=()=>{
    try{
      const record=JSON.parse(sessionStorage.getItem(installStorageKey)||'null');
      return record&&['stable','rc','beta','alpha','nightly'].includes(record.channel)
        &&(record.revision||record.version)&&installTimeRemaining(record)?record:null;
    }catch{return null;}
  };
  const saveInstallRecord=record=>{
    try{
      if(record)sessionStorage.setItem(installStorageKey,JSON.stringify(record));
      else sessionStorage.removeItem(installStorageKey);
    }catch{}
  };
  let installDialog=null, verifyingInstall=false, waitingInstall=null;
  const showInstallDialog=(heading,failed=false,detail='')=>{
    if(typeof document==='undefined'||!document.createElement)return false;
    if(!installDialog?.isConnected){
      installDialog=document.createElement('dialog');
      if(!installDialog.showModal)return false;
      installDialog.className='update-install-dialog';
      installDialog.setAttribute('aria-labelledby','up-install-progress-title');
      installDialog.innerHTML='<h2 id="up-install-progress-title" aria-live="polite"></h2>'
        +'<p class="help" data-switch-note hidden></p>'
        +'<div class="update-install-actions" hidden><button class="btn ghost" type="button">Cancel</button>'
        +'<button class="btn ghost" type="button">Switch Now</button></div>'
        +'<button class="btn ghost" type="button" data-install-close hidden>Close</button>';
      installDialog.addEventListener('cancel',event=>{if(verifyingInstall)event.preventDefault();});
      const dialog=installDialog;
      const dismissOnNavigation=()=>{
        if(!currentUpdate()&&dialog.open)dialog.close();
      };
      window.addEventListener('hashchange',dismissOnNavigation);
      dialog.addEventListener('close',()=>{
        window.removeEventListener('hashchange',dismissOnNavigation);
        dialog.remove();
      },{once:true});
      installDialog.querySelector('[data-install-close]').onclick=()=>installDialog.close();
      document.body.append(installDialog);
    }
    const spinner='<span class="update-check-icon" data-state="checking" aria-hidden="true"></span>';
    const title=installDialog.querySelector('h2');
    const progressive=!failed&&['Installing','Verifying'].includes(heading);
    const markup=progressive?spinner+'<span>'+esc(heading)
      +'<span class="update-progress-dots" aria-hidden="true"></span></span>':esc(heading);
    if(title.innerHTML!==markup)title.innerHTML=markup;
    const note=installDialog.querySelector('[data-switch-note]');
    note.textContent=detail;
    note.hidden=!detail;
    installDialog.querySelector('.update-install-actions').hidden=true;
    installDialog.querySelector('[data-install-close]').hidden=!failed;
    if(!installDialog.open)installDialog.showModal();
    return true;
  };
  const confirmLxcInstall=(target,switching)=>{
    const title=switching?'Switch to '+updateChannelName(target.channel)+'?':'Update ROMarr?';
    const version=target.tag?displayStableVersion(target.tag):target.revision.slice(0,8);
    const date=buildDate(target.date,target.build_at).label;
    const dateSuffix=date==='—'?'':' · '+date;
    const revisionSuffix=target.tag?' · '+target.revision.slice(0,8):'';
    const restart='ROMarr will restart briefly.';
    const buildLabel=target.tag?'Version ':'Build ';
    if(!showInstallDialog(title))
      return globalThis.confirm(title+'\n\n'+buildLabel+version+dateSuffix+revisionSuffix+'\n'+restart);
    const dialog=installDialog;
    dialog.querySelector('h2').textContent=title;
    const note=dialog.querySelector('[data-switch-note]');
    const build=target.tag?esc(version):'<code>'+esc(version)+'</code>';
    const pinned=target.tag?' · <code title="'+esc(target.revision)+'">'+esc(target.revision.slice(0,8))+'</code>':'';
    note.innerHTML=buildLabel+build+esc(dateSuffix)+pinned+'<br>'+restart;
    note.hidden=false;
    const actions=dialog.querySelector('.update-install-actions');
    const [cancel,confirm]=actions.querySelectorAll('button');
    confirm.textContent=switching?'Switch Now':'Update Now';
    actions.hidden=false;
    cancel.focus();
    return new Promise(resolve=>{
      const finish=accepted=>{
        dialog.removeEventListener('close',dismiss);
        cancel.onclick=confirm.onclick=null;
        resolve(accepted);
      };
      const dismiss=()=>finish(false);
      dialog.addEventListener('close',dismiss,{once:true});
      cancel.onclick=()=>dialog.close();
      confirm.onclick=()=>finish(true);
    });
  };
  const resumedInstall=installRecord();
  if(resumedInstall)verifyingInstall=showInstallDialog('Installing');
  $('#page').innerHTML='<div class="empty" role="status">Reading update status…</div>';
  let d=await readUpdateStatus(resumedInstall?3000:undefined);
  if(resumedInstall&&!d&&typeof document!=='undefined'){
    while(!d&&currentUpdate()&&installTimeRemaining(resumedInstall)){
      await new Promise(resolve=>setTimeout(resolve,2000));
      d=await readUpdateStatus(3000);
    }
  }
  if(!currentUpdate())return;
  if(!d||d.error||typeof d.running_version!=='string'){
    $('#page').innerHTML='<section class="card update-heading-group"><h2 role="status">Update Check Failed</h2> <button class="btn ghost" id="up-retry-load">Try Again</button></section>';
    $('#up-retry-load').onclick=()=>{if(currentUpdate())go('update');};
    if(resumedInstall){
      saveInstallRecord(null);
      if(resumedInstall.lxc)showInstallDialog('ROMarr Isn’t Responding',true,lxcOfflineMessage);
      else showInstallDialog('Couldn’t confirm the installed build.',true);
    }
    return;
  }
  const CHECK_MINIMUM_MS=2000;
  const finishCheckFeedback=started=>{
    const remaining=CHECK_MINIMUM_MS-(performance.now()-started);
    if(remaining>0)return new Promise(resolve=>setTimeout(resolve,remaining));
  };
  let topCheckPending=false, manualResultCurrent=false, topCheckRun=null;
  let prepareLxcUpdate=null, clearLxcUpdate=null, syncLxcSwitch=null, syncReleaseMode=null;
  let lxcOfferGeneration=0;
  let lxcInstallSnapshot=null;
  let manualCheckPending=false, lxcCheckPending=false, channelSavePending=false, applyPending=false, previewPending=false;
  let pendingInstallTarget=null, updatedTarget=null;
  let freshCheckRequired=false, freshCheckAfter='', freshCheckRequest='', checkRecovery=null;
  let pendingWorker=null, statusRetryRequired=false, channelEdited=false, submittedChannel=null;
  let unverifiedPreviewRequest=null, previewRetryVerified=false, legacyCheckReady=false, verifiedWorkerLog=null;
  const actionPending=()=>manualCheckPending||lxcCheckPending||channelSavePending||applyPending||previewPending||verifyingInstall;
  const workerStatusBlocks=data=>data.preview_request_pending===true
    ||data.worker_reserved===true||data.worker_reserved===null;
  const operationBlocked=(checkOnly=false)=>actionPending()||pendingWorker!==null||workerStatusBlocks(d)
    ||d.check_status?.in_progress===true||(statusRetryRequired&&!(checkOnly&&legacyCheckReady));
  const pluginBatchActive=data=>updatingPlugins||pluginStatusUnverified||data.plugin_update_pending===true;
  const applyBlocked=()=>operationBlocked()||pluginBatchActive(d);
  const lxcSwitchBlocked=(queued=false)=>(!queued&&lxcCheckPending)||channelSavePending||applyPending||previewPending
    ||d.lxc_update_result===lxcRecoveryMessage
    ||verifyingInstall||pendingWorker!==null||workerStatusBlocks(d)||(statusRetryRequired&&!legacyCheckReady)
    ||(d.check_status?.in_progress===true&&!manualCheckPending&&!topCheckRun)||pluginBatchActive(d);
  const pluginBlocked=()=>pluginBatchActive(d)||pluginInventoryStale
    ||applyPending||previewPending||statusRetryRequired||pendingWorker!==null||workerStatusBlocks(d);
  const validPreviewGuard=value=>typeof value==='string'&&/^[0-9a-f]{32}$/.test(value);
  const canRetryPreview=data=>!pluginBatchActive(data)&&previewRetryVerified&&validPreviewGuard(unverifiedPreviewRequest?.guard)
    &&data.preview_request_guard===unverifiedPreviewRequest.guard
    &&data.preview_request_pending===false&&data.worker_reserved===false
    &&data.check_status?.in_progress!==true;
  const inst=d.install||{};
  const installMarker=$('#page').dataset?.romarrUpdateMethod;
  const installDocs='https://github.com/BlizzHacker/romarr/blob/main/docs/';
  const packageGuides={
    homeassistant:['docker','Home Assistant','In Home Assistant, go to Settings → Apps → ROMarr and select Update when available.','INSTALL.md#home-assistant'],
    truenas:['docker','TrueNAS SCALE','In TrueNAS, go to Apps → Installed → ROMarr and select Update when available. For a custom app pinned to an image tag, edit the tag in the app configuration.','NAS.md#truenas-scale'],
    'synology-spk':['none','Synology DSM','Update ROMarr in Package Center. For a manually installed package, use Manual Install with the newer .spk.','NAS.md#synology-dsm-72'],
    'qnap-qpkg':['docker','QNAP','Update ROMarr in App Center. For a manually installed package, install the newer .qpkg there.','NAS.md#qnap-qts-and-quts-hero'],
    'asustor-apk':['docker','ASUSTOR ADM','Update ROMarr in App Central. For a manually installed package, install the newer .apk there.','NAS.md#asustor-adm'],
  };
  const packageGuide=Object.hasOwn(packageGuides,installMarker)&&packageGuides[installMarker][0]===inst.kind
    ?packageGuides[installMarker]:null;
  const guideLink=href=>'<a href="'+href+'" target="_blank" rel="noopener noreferrer">Official upgrade guide</a>';
  const channelManaged=()=>d.settings?.update_channel_managed===true;
  const isPullRequestBuild=build=>hasUpdateBuildIdentity(build)&&build.type==='development'
    &&build.source_ref.startsWith('refs/pull/');
  const browseOnly=()=>d.lxc_channel_switch||channelManaged()||isPullRequestBuild(d.build);
  const channels=updateChannels;
  const validSha=value=>typeof value==='string'&&/^[0-9a-f]{40}$/i.test(value);
  const runningBuildRevision=data=>data.build?.source_revision||data.install?.commit||'';
  const localClock=new Intl.DateTimeFormat(undefined,{timeStyle:'short'});
  const localDateTime=date=>formatDay(date)+' · '+localClock.format(date);
  const pairedBuildDates=(installed,latest,installedRevision,latestRevision)=>{
    const initial=[esc(installed.label),esc(latest?.label||'—')];
    if(!latest||installed.label!==latest.label||latest.label==='—')return initial;
    const localTime=value=>value.instant?localClock.format(value.instant):'';
    const before=localTime(installed), after=localTime(latest);
    if(before&&after&&before!==after) return initial.map((date,index)=>date
      +'<span class="update-build-separator"> ·</span> <span class="update-build-clock">'+esc([before,after][index])+'</span>');
    return initial.map((date,index)=>{
      const revision=[installedRevision,latestRevision][index];
      return validSha(revision)?date+' <code class="update-build-revision">'+esc(revision.slice(0,8))+'</code>':date;
    });
  };
  const publicationDate=value=>publicationBuildDate(value).label;
  const comparisonCell=(title,value,valueClass='')=>'<div><span>'+esc(title)+'</span><strong'
    +(valueClass?' class="'+valueClass+'"':'')+'>'+value+'</strong></div>';
  const timeLabel=value=>{
    if(typeof value!=='string')return '';
    const date=_parseUtc(value);
    if(!date)return '';
    return '<time datetime="'+date.toISOString()+'" title="'+esc(value)+'">'+esc(formatDay(date)+' '+localClock.format(date))+'</time>';
  };
  const badge=label=>'<span class="pill'+(label==='ON'?' imported':'')+'">'+esc(label)+'</span>';
  const boolLabel=value=>value===true?'ON':value===false?'OFF':'Unknown';
  const cell=(status,detail,links='')=>'<td>'+status+'</td><td>'+esc(detail)+links+'</td></tr>';
  const releasesLink='<a href="https://github.com/BlizzHacker/romarr/releases" target="_blank" rel="noopener noreferrer">ROMarr Releases</a>';
  const upgradeGuide=guideLink(installDocs+'INSTALL.md#upgrading');
  const packageDetails={
    windows:['Get the latest Windows package from',' '+releasesLink+'.'],
    android:['Join the',' <a href="https://groups.google.com/g/romarr-testers" target="_blank" rel="noopener noreferrer">Android testers group</a>, then <a href="https://play.google.com/apps/testing/org.romarr.android" target="_blank" rel="noopener noreferrer">become a tester on Google Play</a>, or get the APK from '+releasesLink+'.']
  };
  const canInstall=install=>install?.worker_tools_available??install?.can_apply;
  const displayedTarget=data=>{
    const receipt=data.check_status?.last_success_id;
    if(data.check_status?.apply_check_consumed||typeof receipt!=='string'||!receipt.trim())return null;
    const channel=data.settings?.update_channel||data.check_status?.channel||'stable';
    const candidate=channel==='nightly'?data.check_status?.latest_revision:data.latest_version;
    return candidate?{channel,candidate,check_id:receipt}:null;
  };
  const automatic=(settings,install,preview)=>{
    if(install.method==='docker')return 'N/A';
    if(preview)return 'OFF';
    if(!install.method&&(!install.kind||install.kind==='none'))return 'Unknown';
    if(install.can_apply!==true)return 'N/A';
    if(['nightly','rc','beta','alpha'].includes(settings.update_channel))return 'N/A';
    if(settings.auto_update_effective===true)return 'ON';
    if(settings.auto_update===false)return 'OFF';
    return settings.auto_update_effective===false?'Paused':'Unknown';
  };
  const automaticDetail=(label,settings,install,preview)=>{
    if(install.method==='docker')return 'Automatic installation is disabled on Docker.';
    if(label==='ON')return 'Automatic Stable updates are enabled. Installation requires an active ROMarr systemd service.';
    if(preview)return 'Automatic installation is off during a pull request preview.';
    if(label==='OFF')return 'Automatic installation is off.';
    if(install.method==='windows')return 'On Windows, install ROMarr updates manually.';
    if(install.kind==='docker')return 'Update the container image from your Docker host.';
    if(label==='Unknown')return 'ROMarr couldn’t verify automatic update support.';
    if(install.method==='android')return 'Google Play handles beta updates. Update APK installs manually.';
    if(install.method==='lxc')return 'Run the Proxmox LXC updater.';
    if(!install.can_apply)return 'Install ROMarr updates using your original installer.';
    if(label==='N/A')return 'Use Update Now when an update is available.';
    if(settings.auto_update_reason==='update_check_disabled')return 'Turn on daily checks to install updates automatically.';
    if(settings.auto_update_reason==='development_build')return 'Switch to a Stable release build to use automatic installation.';
    return autoApplyDetail(settings,install);
  };
  let pluginResults=new Map(), checkedPlugins={}, checkingPlugins=false, updatingPlugins=false;
  let pendingPluginReceipt=null, pluginUpdatePostPending=false;
  const recoverPluginReceipt=data=>{
    if(!pendingPluginReceipt||pluginUpdatePostPending||data.plugin_update_pending)return false;
    const receipt=data.plugin_update_receipts?.[pendingPluginReceipt]||data.plugin_update_result;
    if(receipt?.request_id!==pendingPluginReceipt)return false;
    pendingPluginReceipt=null;
    say('',false,'#up-plugin-msg');
    applyPluginBatchResult(receipt.result);
    return true;
  };
  const attemptedPluginObservations=view.attemptedPluginObservations??=new Map();
  const expandedPlugins=view.expandedPlugins;
  const failedPluginCheckStatus={text:'Check failed',tone:'warning',icon:'⚠'};
  const persistedPluginStatus={
    current:{text:'Up to Date',tone:'current',icon:'✓'},
    available:{text:'Update available',tone:'available',icon:'↑'},
    source_moved:{text:'Up to Date',tone:'current',icon:'✓'},
    failed:failedPluginCheckStatus,
    unavailable:failedPluginCheckStatus,
  };
  const pluginDetailsMarkup=(plugin)=>{
    const repository=/^https:\/\/github\.com\/([a-z0-9_-]+\/[a-z0-9_.-]+)\/?$/i.exec(plugin.source||'');
    const source=repository?'<a href="'+esc(plugin.source)+'" target="_blank" rel="noopener noreferrer">'
      +esc(repository[1].replace(/\.git$/i,''))+'</a>':esc(plugin.source||'Not listed');
    const ref=(plugin.ref||'').replace(/^refs\/(heads|tags)\//,'');
    const tracking=ref?(/^(?:(?:main|master)$|refs\/heads\/)/.test(plugin.ref)?'Follows ':'Ref ')+ref:'Default branch';
    const commit=plugin.commit||'';
    const last=plugin.update_check?.last_success;
    const previous=persistedPluginStatus[plugin.update_check?.last_success_status]?.text;
    return '<dl class="update-plugin-details-list"><div><dt>Source</dt><dd>'+source+'</dd></div>'
      +'<div><dt>Tracks</dt><dd>'+esc(tracking)+'</dd></div>'
      +(commit?'<div><dt>Installed revision</dt><dd><details><summary><code>'+esc(commit.slice(0,8))
        +'</code></summary><code>'+esc(commit)+'</code></details></dd></div>':'')
      +(last?'<div><dt>Last successful check</dt><dd>'+esc(localDateTime(new Date(last*1000)))
        +(previous?' · '+esc(previous):'')+'</dd></div>':'')+'</dl>';
  };
  const pluginObservation=plugin=>JSON.stringify([
    plugin?.source,plugin?.ref,plugin?.commit,plugin?.version,
    plugin?.update_check?.status,plugin?.update_check?.last_success,plugin?.update_check?.offered_revision,
  ]);
  const pluginIdentity=plugin=>JSON.stringify([plugin?.source,plugin?.ref,plugin?.commit,plugin?.version]);
  const pluginOfferIsActionable=(name,plugin)=>['available','source_moved'].includes(plugin.update_check?.status)
    &&/^[0-9a-f]{40}$/.test(plugin.update_check?.offered_revision||'')
    &&attemptedPluginObservations.get(name)!==pluginObservation(plugin);
  const retainedPluginResult=(name,plugin)=>{
    const result=pluginResults.get(name);
    if((result?.updatedFrom||result?.tone==='current')&&pluginOfferIsActionable(name,plugin)){
      pluginResults.delete(name);
      return undefined;
    }
    const moved=result?.migrated;
    if(moved&&(pluginInventoryStale||moved.source!==plugin.source
        ||moved.ref!==plugin.ref||moved.commit!==plugin.commit))return {
      text:'Result unconfirmed',tone:'warning',icon:'⚠',
    };
    if(result?.updatedFrom){
      const before=result.updatedFrom;
      if(pluginInventoryStale||pluginIdentity(before)===pluginIdentity(plugin)
          ||!moved&&(before.source!==plugin.source||before.ref!==plugin.ref))return undefined;
      const acknowledged={text:before.version&&plugin.version&&before.version!==plugin.version
        ?'Updated from '+before.version:'Updated',tone:'current',icon:'✓',
        identity:pluginIdentity(plugin),observation:pluginObservation(plugin)};
      pluginResults.set(name,acknowledged);
      return acknowledged;
    }
    if(moved){
      const acknowledged={text:result.text,tone:result.tone,icon:result.icon,
        identity:pluginIdentity(plugin),observation:pluginObservation(plugin)};
      pluginResults.set(name,acknowledged);
      return acknowledged;
    }
    if(result?.identity&&result.identity!==pluginIdentity(plugin))return undefined;
    return !plugin.update_check||result?.observation===undefined||result.observation===pluginObservation(plugin)
      ?result:undefined;
  };
  const pluginUpdatesSupported=data=>data.plugin_update_supported!==false;
  const pluginUpdateTargets=data=>pluginUpdatesSupported(data)
    ?Object.entries(data.plugins||{}).filter(([name,plugin])=>pluginOfferIsActionable(name,plugin)):[];
  const updateDetailsButton=(label,attributes)=>'<button type="button" class="btn ghost" aria-label="'+esc(label)+'" '+attributes+'>Details</button>';
  const pluginMarkup=data=>{
    if(!pluginUpdatesSupported(data))return '';
    const plugins=Object.entries(data.plugins||{});
    if(!plugins.length&&!data.plugin_catalogue_check_available)return '';
    const canUpdate=!checkingPlugins&&pluginUpdateTargets(data).length>0;
    return '<section class="card update-plugins" aria-labelledby="up-plugin-heading">'
      +'<div class="update-plugin-header"><h3 id="up-plugin-heading">ROM Hub Plugins</h3>'
      +'<div class="update-check-row"><div id="up-plugin-status-slot"></div>'
      +'<span id="up-plugin-progress" role="status"></span>'
      +'<button class="btn'+(canUpdate?'':' ghost')+'" id="up-plugins">'+(canUpdate?'Update Plugins':'Check Now')
      +'</button></div></div>'
      +(plugins.length?'<div class="update-plugin-table" role="region" tabindex="0" aria-label="Installed plugin details"><table role="table"><thead><tr>'
      +'<th scope="col">Plugin</th><th scope="col">Installed version</th><th scope="col" class="update-plugin-status-heading"><span>Status</span></th><th scope="col">Details</th></tr></thead><tbody>'
      +plugins.map(([name,plugin],index)=>{
        const busy=updatingPlugins||data.plugin_update_pending===true;
        const result=busy?{text:'Updating',tone:'checking',icon:''}:checkingPlugins?null:
          retainedPluginResult(name,plugin)||persistedPluginStatus[plugin.update_check?.status];
        const icon=result&&(result.icon||busy)?'<span class="update-check-icon" aria-hidden="true" data-state="'+result.tone+'">'+result.icon+'</span>':'';
        const expanded=expandedPlugins.has(name), id='up-plugin-details-'+index;
        const versionDate=publicationDate(plugin.published_at);
        return '<tr><td>'+esc(name)+'</td><td data-label="Installed version"><span class="update-plugin-version-label">'
          +esc(plugin.version||'Version not listed')
          +(versionDate!=='—'?' <span>· '+esc(versionDate)+'</span>':'')
          +'</span></td><td class="update-plugin-status" data-label="Status" role="status"><span class="update-plugin-status-label">'
          +icon+esc(result?.text||'—')+'</span>'
          +'</td><td class="update-plugin-details-cell">'
          +updateDetailsButton('Details for '+name,'data-plugin-details="'+esc(name)+'" aria-expanded="'+expanded+'" aria-controls="'+id+'"')
          +'<div class="update-plugin-details-box" id="'+id+'"'+(expanded?'':' hidden')+'>'
          +pluginDetailsMarkup(plugin)+'</div></td></tr>';
      }).join('')
      +'</tbody></table></div>':'')+'</section>';
  };
  let settingsMarkup='';
  const checkIndicatorMarkup=state=>{
    const glyph={checking:'',warning:'✕'}[state];
    return glyph===undefined?''
      :'<span class="update-check-icon" data-state="'+state+'" aria-hidden="true">'+glyph+'</span>';
  };
  const paintCheckIndicator=state=>{$('#up-check-indicator').innerHTML=checkIndicatorMarkup(state);};
  const renderSummary=data=>{
    const settings=data.settings||{}, install=data.install||{}, check=data.check_status||{};
    const lxcSection=$('#up-lxc-section'), lxcResult=$('#up-lxc-result');
    if(lxcSection)lxcSection.hidden=!data.lxc_channel_switch;
    const workerMessage=data.lxc_update_result;
    const lxcPending=workerMessage==='An LXC update was requested. Check worker status before retrying.';
    if(lxcInstallSnapshot&&data!==lxcInstallSnapshot&&data.worker_reserved===false)lxcInstallSnapshot=null;
    const installing=!!lxcInstallSnapshot||(lxcPending&&data.worker_reserved===true);
    const installIndicator=$('#up-lxc-installing');
    if(installIndicator)installIndicator.hidden=!installing||verifyingInstall;
    const warning=lxcPending?(data.worker_reserved===true?'':'Couldn’t confirm the installation.'):
      workerMessage==='The checked LXC build started successfully.'?'':workerMessage;
    if(lxcResult)lxcResult.innerHTML=!topCheckPending&&data.lxc_channel_switch&&warning
      ?'<h2>'+esc(warning)+'</h2>':'';
    const channel=settings.update_channel||check.channel||'stable';
    const nightly=channel==='nightly', hasPlugins=Object.keys(data.plugins||{}).length>0;
    const stale=(check.channel&&check.channel!==channel)
      ||['build_or_channel_changed','nightly_build_changed'].includes(check.reason);
    const positive=['available','current'].includes(check.state);
    const nightlyMatch=validSha(check.running_revision)&&validSha(check.latest_revision)
      &&(check.running_revision===check.latest_revision)===(check.state==='current');
    const verdict=updateVerdict({...check,channel,
      state:stale||(positive&&(freshCheckRequired||(nightly&&!nightlyMatch)))?'unknown':check.state});
    const state=check.in_progress?'checking':verdict.state;
    const labels={available:'New Update Available',current:'ROMarr is up to date',error:'Update Check Failed',
      unknown:'Updates',never_checked:'Updates',checking:'Checking for Updates'};
    const build=data.build||{};
    const previewBuild=isPullRequestBuild(build);
    const receipt=successId(data);
    const confirmedCurrent=state==='current'&&receipt&&receipt!==loadedCheckId&&check.last_success_channel===channel;
    if(!previewBuild&&!confirmedCurrent&&manualResultCurrent){
      manualResultCurrent=false;
      paintCheckIndicator('');
    }
    if(updatedTarget&&(updatedTarget.channel!==channel||updatedTarget.runningVersion!==data.running_version
        ||updatedTarget.runningRevision!==runningBuildRevision(data)))updatedTarget=null;
    const completedTarget=state==='unknown'&&stale&&!previewBuild&&!data.preview?updatedTarget:null;
    const updateTarget=pendingInstallTarget||pendingWorker?.target;
    const updateRunning=!!updateTarget;
    const verifiedInstallTarget=updateTarget||completedTarget;
    const verifiedStableRelease=channel==='stable'&&verifiedInstallTarget?.channel==='stable'?verifiedInstallTarget.candidate:'';

    const nightlyRevision=!stale&&nightly&&validSha(check.running_revision)?check.running_revision:'';
    const {known,type:buildType,revision:installedVersion}=installedBuildIdentity(build,data.running_version,nightlyRevision);
    const verified=['available','current'].includes(verdict.state);
    const stableReleaseFound=channel==='stable'&&check.channel===channel&&check.state==='unknown'
      &&['development_build','running_version_unknown'].includes(check.reason);
    const comparable=verified||stableReleaseFound||check.last_success_channel===channel;
    const release=verified||stableReleaseFound?data.latest_version:check.last_success_version;
    const latestDateMatches=nightly&&check.last_success_channel===channel;
    const installedDate=installedBuildDate(build,check);
    const previewCheck=previewBuild?data.preview_check:null;
    const installedPreviewDate=publicationBuildDate(previewCheck?.installed_at||build.source_committed_at);
    const newerPreview=previewCheck?.state==='available'&&validSha(previewCheck.latest_revision)
      &&previewCheck.latest_revision!==build.source_revision;
    const previewTargetDate=newerPreview?buildDate(previewCheck.latest_date,previewCheck.latest_at)
      :previewCheck?.state==='current'?installedPreviewDate:null;
    const previewDates=newerPreview
      ?pairedBuildDates(installedPreviewDate,previewTargetDate,build.source_revision,previewCheck.latest_revision)
      :[esc(installedPreviewDate.label),esc(previewTargetDate?.label||'—')];
    const latestDate=buildDate(latestDateMatches?check.last_success_build_date:'',check.last_success_build_at);
    const installed=nightly?installedDate.label:displayStableVersion(installedVersion)||'—';
    const latest=nightly?latestDate.label:verifiedStableRelease?displayStableVersion(verifiedStableRelease)
      :!stale&&comparable&&release?displayStableVersion(release):'—';
    let installedDetail=esc(installed);
    let latestDetail=esc(latest);
    if(nightly&&state==='available'){
      [installedDetail,latestDetail]=pairedBuildDates(installedDate,latestDate,nightlyRevision,check.latest_revision);
      if(latest==='—')latestDetail='<code class="update-build-revision" title="'+esc(check.latest_revision)+'">'
        +esc(check.latest_revision.slice(0,8))+'</code>';
    }
    if(nightly&&state==='current'&&installed=== '—'&&latest!=='—')installedDetail=latestDetail;
    if(nightly&&state==='current'&&latest==='—'&&installed!=='—')latestDetail=installedDetail;
    const marker=$('#page').dataset?.romarrUpdateMethod;
    const packaged=install.kind==='none'||(install.kind==='git'&&marker==='lxc')?marker:'';
    const method=install.method||(install.detail?.startsWith('Android app bundle;')?'android':packaged||install.kind);
    const kind=packageGuide?.[1]||{git:'Git checkout',docker:'Docker / Docker Compose',windows:'Windows',
      android:'Android',lxc:'Proxmox LXC'}[method]||'Unknown installation';
    const installLabel={windows:install.windows_version,android:install.android_version}[method]||kind;
    const releaseTag=hasUpdateBuildIdentity(build)&&build.type==='release'
      ?/^refs\/tags\/v?\d+\.\d+\.\d+(?:-(alpha|beta|rc)(?:\.\d+)?)?$/.exec(build.source_ref):null;
    const releaseChannel=releaseTag?(releaseTag[1]||'stable'):'';
    const updateBuildType=releaseChannel==='stable'?'Stable':buildType;
    const installedChannel=previewBuild?'Development'
      :releaseChannel?updateChannelName(releaseChannel)
      :buildType==='Nightly'?'Nightly'
      :settings.update_channel_managed===true?updateChannelName(settings.update_channel):'Unverified';
    const installedChannelDetail=installedChannel==='Unverified'?'Couldn’t identify the installed channel.':'This is what you’re running now.';
    const lastChecked=previewBuild?timeLabel(previewCheck?.checked_at)||'—'
      :!stale&&comparable&&timeLabel(check.last_success_at);
    const canApply=canInstall(install);
    const detected={...install,can_apply:canApply,method:method==='none'?'':method};
    const activePreview=previewBuild||!!data.preview;
    const auto=packageGuide?'N/A':automatic({...settings,update_channel:channel},detected,activePreview);
    const autoDetail=packageGuide?'Install updates through '+packageGuide[1]+'.':automaticDetail(auto,settings,detected,activePreview);
    const mobilePause=auto==='Paused'?'<span class="update-pause-mobile">'+esc(autoDetail)+'</span>':'';
    const packageDetail=packageDetails[method];
    const methodDetail=packageGuide?.[2]||packageDetail?.[0]||(method==='lxc'?(data.lxc_channel_switch
      ?'Use Check Now for updates or Switch LXC Channel to change channels.':'Run the Proxmox LXC updater.')
      :canApply?'Select Update Now when an update is available. The ROMarr systemd service must be active.'
      :method==='git'?'Install updates using your original setup. In-app updates require Git and systemd tools.'
      :method==='docker'?'Update the container image from your Docker host.'
      :install.detail)||'ROMarr couldn’t identify the update method.';
    const methodLinks=packageDetail?.[1]||(kind==='Unknown installation'?' '+upgradeGuide:'');
    const showMobileMethod=!(method==='lxc'&&data.lxc_channel_switch)
      &&(packageGuide||packageDetail||methodLinks||method==='git'||method==='lxc');
    const mobileMethod=showMobileMethod
      ?'<span class="update-package-mobile">'+esc(methodDetail)+methodLinks+'</span>':'';
    const offeredTarget=!data.lxc_channel_switch&&!updateRunning&&!previewBuild&&canApply&&!freshCheckRequired&&verdict.state==='available'
      &&!check.in_progress&&!data.preview?displayedTarget(data):null;
    const installReady=offeredTarget&&!applyBlocked();
    const heading=topCheckPending?'Checking for Updates…':updateRunning?'Updating ROMarr':
      previewBuild&&previewCheck?.state==='unavailable'?'Preview Check Unavailable':
      previewBuild||state==='current'&&!confirmedCurrent?'Updates':labels[state];
    $('#up-update-heading').innerHTML='<h2 id="update-heading"'+(updateRunning?' data-installing':'')+'>'
      +esc(heading)+'</h2>'
      +(updateRunning?'<span class="update-check-icon update-install-spinner" data-state="checking" aria-hidden="true"></span>':'')
      +(installReady?'<span class="update-restart-note">ROMarr will restart briefly.</span>':'');
    const focusedAction=typeof document==='undefined'?null:
      ['#up-check','#up-apply','#up-preview-retry','#up-preview-dismiss'].find(selector=>{
        const action=$(selector);
        return action&&action===document.activeElement;
      });
    $('#up-check-button').innerHTML='<button class="btn ghost" id="up-check"'+(check.in_progress||operationBlocked(true)?' disabled':'')+'>Check Now</button>';
    $('#up-update-actions').innerHTML=(offeredTarget
      ?'<button class="btn" id="up-apply"'+(installReady?'':' disabled')+'>Update Now</button>':'')
      +(canRetryPreview(data)&&!actionPending()
        ?'<button class="btn ghost" id="up-preview-retry"'+(canInstall(data.install)?'':' disabled')+'>Retry Preview Action</button>'
          +'<button class="btn ghost" id="up-preview-dismiss">Dismiss Preview Retry</button>':'');
    const focusTarget=focusedAction&&[focusedAction,'#up-apply','#up-check']
      .map(selector=>$(selector)).find(action=>action&&!action.disabled);
    if(focusTarget)focusTarget.focus({preventScroll:true});
    $('#up-version-comparison').innerHTML='<div class="update-comparison'+(!previewBuild&&nightly?' has-build-dates':'')+'">'
      +(previewBuild?comparisonCell('Installed build','Development')
          +comparisonCell('Installed Build Date',previewDates[0])
          +comparisonCell('Latest Preview Build',previewDates[1],newerPreview?'update-newer':'')
        :nightly?comparisonCell('Installed build date',installedDetail)
          +comparisonCell(!verified&&latest!=='—'?'Last known build date':'Latest build date',latestDetail,
            state==='available'?'update-newer':'')
          +comparisonCell('Build type',esc(buildType))
        :comparisonCell('Installed build',installedDetail)
          +comparisonCell(verified||verifiedStableRelease?'Latest release':'Last known release',latestDetail,
            (state==='available'||updateTarget?.channel===channel)&&latest!=='—'?'update-newer':'')
          +comparisonCell('Build type',esc(updateBuildType)))
      +comparisonCell('Source revision',known?'<code title="'+esc(build.source_revision)+'">'+esc(build.source_revision.slice(0,8))+'</code>':'—')
      +'</div>'
      +'<p class="help update-install">'+esc(installLabel)
      +(lastChecked?' · Last checked '+lastChecked:'')+'</p>';
    const installationMarkup='<section class="card update-installation-card"><h3>About this Installation</h3>'
      +'<p class="help">Manage automatic updates in <a href="#general">Settings → General</a>.</p>'
      +'<table class="update-settings"><thead><tr><th scope="col">Setting</th>'
      +'<th scope="col">Status</th><th scope="col">Details</th></tr></thead><tbody>'
      +'<tr><th scope="row">Update method'+mobileMethod+'</th>'
      +cell(canApply||data.lxc_channel_switch?'In-app':method==='lxc'||kind!=='Unknown installation'?'Manual':'Unknown',methodDetail,methodLinks)
      +'<tr><th scope="row">Daily update check</th>'+cell(badge(boolLabel(settings.update_check)),settings.update_check===true?'Checks in the background while ROMarr is running.'
        :settings.update_check===false?'Use Check Now to check manually.':'Schedule could not be verified.')
      +'<tr><th scope="row">Install ROMarr updates automatically</th>'+cell(badge(auto)+mobilePause,autoDetail)
      +'<tr><th scope="row">Installed channel</th>'+cell(esc(installedChannel),installedChannelDetail)
      +'<tr><th scope="row">Update ROM Hub plugins automatically</th>'+cell(badge(hasPlugins&&pluginUpdatesSupported(data)?boolLabel(settings.auto_update_plugins):'N/A'),
        !pluginUpdatesSupported(data)?'Plugin updates are unavailable on this installation.'
        :hasPlugins?(settings.auto_update_plugins===true?'Updates installed plugins while ROMarr is running.'
        :settings.auto_update_plugins===false?'Use Update Plugins to update manually.':'Schedule could not be verified.'):data.plugin_catalogue_check_available?'Use Check Now to verify catalogue sources.':'No ROM Hub plugins have a supported update source.')
      +'</tbody></table></section>';
    if(installationMarkup!==settingsMarkup){
      $('#up-settings-card').innerHTML=installationMarkup;
      settingsMarkup=installationMarkup;
    }
    $('#up-update-log').innerHTML=data.update_log
      ?'<div class="card"><h3>Last Self-Update Log</h3>'
       +'<pre style="font:12px/1.6 ui-monospace,Menlo,monospace;color:var(--dim);white-space:pre-wrap;max-height:40vh;overflow:auto">'
       +esc(data.update_log)+'</pre></div>'
      :'';
  };
  const channelPickerMarkup=(id,label)=>'<div class="update-channel-picker" id="'+id+'-picker" hidden>'
    +'<button class="btn ghost update-channel-trigger" type="button" id="'+id+'-trigger" aria-expanded="false"'
    +' aria-controls="'+id+'-options"></button><div class="update-channel-options" id="'+id+'-options"'
    +' role="group" aria-label="'+label+'" hidden></div></div>';
  const releaseModeControls=browsing=>({
    heading:browsing?'Browse Releases by Channel':'Choose a Release Channel',
    help:browsing?'Choose a channel to see its published releases.'
      :'Choose which channel ROMarr checks for updates. Stable is the default. Nightly tracks the latest development build. Install prerelease and Nightly builds manually.',
    label:browsing?'Release Channel':'Channel',
    options:(browsing?'<option value="" selected hidden>Choose a channel</option>':'')
      +channels.filter(([value])=>!browsing||value!=='nightly').map(([value,label])=>
        '<option value="'+value+'"'+(!browsing&&value===(d.settings?.update_channel||'stable')?' selected':'')+'>'+label+'</option>').join(''),
  });
  let browsingReleases=browseOnly();
  const releaseMode=releaseModeControls(browsingReleases);
  const shell='<section class="card update-overview" aria-label="Updates"><div class="update-head">'
    +'<div class="update-heading-group"><div id="up-update-heading" aria-live="polite"></div><div id="up-msg" role="status" aria-live="polite"></div><div id="up-poll-msg" role="status" aria-live="polite"></div><div id="up-lxc-status" role="status"></div><div id="up-lxc-result" role="status"></div></div>'
    +'<div class="update-check-row"><span id="up-check-indicator" aria-hidden="true"></span><div id="up-check-button"></div>'
    +(d.lxc_channel_switch?'<button class="btn" id="up-lxc-update" hidden>Update Now</button>':'')+'</div>'
    +advancedToggleMarkup('up')
    +'<div id="up-update-actions" class="row"></div>'
    +'</div>'
    +'<div id="up-version-comparison"></div></section><div id="up-settings-card"></div>';
  $('#page').innerHTML=shell
    +(d.lxc_channel_switch?'<section class="card" id="up-lxc-section" aria-labelledby="up-lxc-heading">'
      +'<h3 id="up-lxc-heading">How to Update ROMarr in Proxmox LXC</h3>'
      +'<p class="help">Choose a different channel and click Switch Now. ROMarr will ask you to confirm the build before installing it.</p>'
      +'<p class="help">If no build is available, use the '+upgradeGuide+'.</p>'
      +'<h4>Switch LXC Channel</h4><div class="update-lxc-controls">'
      +'<select id="up-lxc-channel" aria-label="LXC channel"><option value="" selected hidden>Choose a channel</option>'
      +channels.map(([value,label])=>{
        const installed=d.settings?.update_channel_managed===true&&value===d.settings.update_channel;
        return '<option value="'+value+'"'+(installed?' disabled':'')
          +'>'+label+(installed?' — Installed':'')+'</option>';
      }).join('')
      +'</select>'+channelPickerMarkup('up-lxc','LXC channels')
      +'<div class="update-lxc-action"><button class="btn ghost" id="up-lxc-check" disabled>Switch Now</button>'
      +'<span id="up-lxc-installing" class="update-status-inline" role="status" hidden>'
      +checkIndicatorMarkup('checking')+'<span>Installing<span class="update-progress-dots" aria-hidden="true"></span></span></span></div></div>'
      +'<p class="help update-status-inline update-action-error" id="up-lxc-retry-message" role="status" hidden>'
      +'<span class="update-check-icon" data-state="warning" aria-hidden="true">⚠</span>'
      +'<span id="up-lxc-retry-detail"></span></p></section>':'')
    +'<section class="card update-advanced" id="up-advanced-card" aria-labelledby="up-advanced-heading" hidden><h3 id="up-advanced-heading">Release Channels &amp; PR Previews</h3>'
    +'<div class="update-advanced-section"><h3 id="up-release-mode-heading">'+releaseMode.heading+'</h3>'
    +'<p class="help" id="up-release-mode-help">'+releaseMode.help+'</p>'
    +'<p class="help" id="up-release-installed"'+(channelManaged()?'':' hidden')+'>Update checks follow the installed build: <strong id="up-release-installed-channel">'
      +esc(updateChannelName(d.settings?.update_channel||'stable'))+'</strong>.</p>'
    +'<div class="update-advanced-controls"><label for="up-channel" id="up-release-mode-label"'+(browsingReleases?'':' hidden')+'>Release Channel</label>'
    +'<select id="up-channel" aria-label="'+releaseMode.label+'">'+releaseMode.options+'</select>'+channelPickerMarkup('up-release','Release channels')+'<button class="btn ghost" id="up-channel-save"'+(browseOnly()?' hidden disabled':'')+'>Save and Check</button><span id="up-channel-saved" role="status"></span><button class="btn ghost" id="up-releases"'+(browseOnly()?' disabled':'')+'>Browse Releases</button></div>'
    +'<div class="update-advanced-feedback"><div id="up-advanced-message" role="status" aria-live="polite"></div>'
    +'<div id="up-release-message" role="status" aria-live="polite"></div></div>'
    +'<p class="help" id="up-nightly-guidance" hidden></p>'
    +'<div id="up-release-box" hidden><div id="up-release-list"></div>'
    +'<div id="up-release-pages" class="update-release-pages" role="group" aria-label="Release pages" hidden><button type="button" class="btn ghost" id="up-releases-newer" aria-label="Previous releases">‹ Previous</button><span id="up-releases-range" role="status"></span><button type="button" class="btn ghost" id="up-releases-older" aria-label="Next releases">Next ›</button></div></div></div>'
    +'<div class="update-advanced-section"><h3>Pull Request Previews</h3><p class="help">Inspect an open PR targeting official ROMarr main. Review its changes and checks before applying a preview.</p>'
    +'<div class="update-advanced-controls"><button class="btn ghost" id="up-pr-list" aria-controls="up-pr-browser" aria-expanded="false">Browse Pull Requests</button><div class="update-action-status" id="up-pr-catalogue-message" role="status" aria-live="polite"></div></div>'
    +'<div id="up-pr-browser" hidden>'
    +'<div id="up-pr-choices" aria-label="Open pull requests" hidden></div>'
    +'<div id="up-pr-pages" class="update-release-pages" role="group" aria-label="Pull request pages" hidden>'
    +'<button type="button" class="btn ghost" id="up-pr-newer" aria-label="Previous pull requests">‹ Previous</button>'
    +'<span id="up-pr-range" role="status"></span><button type="button" class="btn ghost" id="up-pr-older" aria-label="Next pull requests">Next ›</button></div>'
    +'<div class="update-action-status" id="up-pr-inspection-message" role="status" aria-live="polite"></div>'
    +'<div id="up-pr-home"><div id="up-pr-result" class="update-advanced-result"></div></div></div>'
    +'<div id="up-active-preview"></div><div id="up-preview-message" role="status" aria-live="polite"></div></div></section>'
    +(packageGuide||(inst.method||inst.kind)==='docker'
      ?'<section class="card update-container-guide"><h3>How to Update ROMarr in '+esc(packageGuide?.[1]||'Docker')+'</h3>'
       +'<p class="help">'+esc(packageGuide?.[2]||'Back up ROMarr’s settings and update the container using the tool you used to install it. If your setup pins an image tag, change the tag before redeploying.')+'</p>'
       +(packageGuide?guideLink(installDocs+packageGuide[3]):upgradeGuide)
       +'</section>'
      :'')
    +'<div id="up-plugin-section"'+(pluginUpdatesSupported(d)?'':' hidden')+'>'
    +'<div id="up-plugin-panel">'+pluginMarkup(d)+'</div><div id="up-plugin-msg" role="status" aria-live="polite"></div>'
    +'<div id="up-plugin-detached-result" role="status" aria-live="polite"></div>'
    +'<p id="up-plugin-inventory-note" class="help" role="status" hidden></p></div>'
    +'<div id="up-update-log"></div>';
  const gitHubFailure='Update check failed';
  let gitHubFailureTarget='', gitHubAction=0, showingPluginCheckFailure=false;
  const clearGitHubFailure=()=>{
    if(!gitHubFailureTarget)return;
    const previous=$(gitHubFailureTarget);
    if(previous){previous.innerHTML='';previous.removeAttribute?.('data-primary-error');}
    if(gitHubFailureTarget==='#up-msg')paintCheckIndicator('');
    gitHubFailureTarget='';
  };
  const beginGitHubAction=()=>{
    clearGitHubFailure();
    return ++gitHubAction;
  };
  const say=(text,bad=false,selector='#up-msg',state='',showDetail=false,action=gitHubAction,screenReaderOnly=false)=>{
    if(!currentUpdate())return;
    const message=$(selector);
    if(!message)return;
    if(selector==='#up-plugin-msg')showingPluginCheckFailure=false;
    const overviewMessages=['#up-msg','#up-poll-msg','#up-lxc-status'];
    const overview=overviewMessages.includes(selector);
    if(overview){
      if(bad&&text&&action!==gitHubAction)return;
      if(text&&!screenReaderOnly&&selector!=='#up-poll-msg'){
        for(const slot of overviewMessages){
          if(slot===selector)continue;
          const previous=$(slot);
          if(previous){
            previous.innerHTML='';
            previous.removeAttribute?.('data-primary-error');
          }
        }
      }
      message.toggleAttribute?.('data-primary-error',!!(bad&&text));
    }
    if(typeof text==='string'&&text.includes(gitHubFailure)){
      if(action!==gitHubAction)return;
      if(gitHubFailureTarget!==selector)clearGitHubFailure();
      gitHubFailureTarget=selector;
    }else if(gitHubFailureTarget===selector)gitHubFailureTarget='';
    message.removeAttribute?.('title');
    if(selector==='#up-msg'){
      const tone=bad?'warning':state==='checking'?'checking':state==='current'?'current':'';
      paintCheckIndicator(tone);
      const messageClass=bad?'update-action-error':screenReaderOnly?'update-check-status-text':'';
      const tag=screenReaderOnly?'p':'h2';
      message.innerHTML=text?'<'+tag+' data-state="'+tone+'"'+(messageClass?' class="'+messageClass+'"':'')+'>'
        +esc(text===gitHubFailure?'Update Check Failed':text)+'</'+tag+'>':'';
    }else if(overview){
      const label=bad&&selector==='#up-poll-msg'&&text==='Unable to load update information.'
        ?'Update Status Unavailable':text===gitHubFailure?'Update Check Failed':text;
      message.innerHTML=label?'<h2'+(bad?' class="update-action-error"':'')+'>'+esc(label)+'</h2>':'';
    }else if(bad&&['#up-lxc-check-status','#up-plugin-msg','#up-pr-catalogue-message','#up-pr-inspection-message'].includes(selector)){
      message.innerHTML='<p class="update-status-inline update-action-error"><span class="update-check-icon" data-state="warning" aria-hidden="true">⚠</span>'+esc(text)+'</p>';
    }else if(state==='info'&&selector==='#up-pr-catalogue-message'){
      message.innerHTML='<p class="update-status-inline"><span class="update-check-icon" aria-hidden="true">ⓘ</span>'+esc(text)+'</p>';
    }else if(state&&['#up-lxc-check-status','#up-plugin-msg'].includes(selector)){
      const icons={checking:'',current:'✓',available:'↑',warning:'⚠',unavailable:'ⓘ',info:'ⓘ'};
      const tone=bad?'warning':Object.hasOwn(icons,state)?state:'info';
      message.title=text;
      const icon=Object.hasOwn(icons,tone)
        ?'<span class="update-check-icon" aria-hidden="true" data-state="'+tone+'">'+icons[tone]+'</span>':'';
      const shortLabel={checking:'Checking…',current:'ROMarr is up to date',available:'Available',warning:'Failed',
        unavailable:'No build'}[tone];
      const label=showDetail?'<span class="update-check-label detail">'+esc(text)+'</span>'
        :(shortLabel?'<span class="update-check-label" aria-hidden="true">'+shortLabel+'</span>':'')
          +'<span class="update-check-status-text">'+esc(text)+'</span>';
      message.innerHTML=text?'<p class="update-check-status'+(bad?' update-action-error':'')+'">'+icon+label+'</p>':'';
    }else message.innerHTML=text?'<p class="'+(bad?'update-action-error':'')+'">'+esc(text)+'</p>':'';
  };
  const cmd=(name,target,timeout,requestId)=>updateRequest('/api/v1/command',
    {method:'POST',headers:{'content-type':'application/json'},
      body:JSON.stringify({name,...(requestId?{request_id:requestId}:{}),...(target?{target}:{})})},timeout);
  const newRequestId=()=>Array.from(globalThis.crypto.getRandomValues(new Uint8Array(16)),
    byte=>byte.toString(16).padStart(2,'0')).join('');
  const workerStatusUnverified=()=>workerStatusBlocks(d)&&(verifiedWorkerLog===null||d.update_log!==verifiedWorkerLog);
  const startWorker=(result,selector,target=null)=>{
    // A status request started before acknowledgement cannot describe this worker.
    request++;
    pendingWorker={id:result.run_id,selector,target};
    verifiedWorkerLog=null;
    if(target)say('',false,selector);
    else say(result.message||'Updater launched. This page will check its status while ROMarr restarts.',false,selector);
  };
  const workerLogOutcome=(log,id)=>{
    if(typeof id!=='string'||!id)return {};
    const lines=String(log||'').trimEnd().split('\n');
    const start=lines.filter(line=>line.startsWith('START: ')).pop()||'';
    if(!start.startsWith('START: '+id+';'))return {};
    const terminal=lines.at(-1)||'';
    const succeeded=terminal==='STATUS: APPLIED; two health passes succeeded';
    const recovery=/^(ERROR:.*RECOVERY REQUIRED|STATUS: CODE ROLLED BACK.*RECOVERY REQUIRED|STATUS: ROLLBACK BLOCKED)/.test(terminal);
    return {terminal,succeeded,recovery};
  };
  const observeWorker=()=>{
    if(!pendingWorker)return;
    const {id,selector,target}=pendingWorker;
    const {terminal,succeeded,recovery}=workerLogOutcome(d.update_log,id);
    if(succeeded||recovery){
      pendingWorker=null;
      verifiedWorkerLog=d.update_log;
      if(succeeded&&target)updatedTarget={...target,runningVersion:d.running_version,runningRevision:runningBuildRevision(d)};
      say(succeeded&&target?'':terminal,recovery,selector);
    }else if(d.worker_reserved===false){
      pendingWorker=null;
      say('The updater stopped. Check the running build and self-update log to verify the result.',false,selector);
    }
  };
  let request=0, pollGeneration=0, polling=false, pollRequestInFlight=false;
  let pluginRefreshPending=false;
  let pluginStatusUnverified=false, pluginInventoryStale=false, pluginInventoryGeneration=0, pluginPollWarning=false;
  let pendingPluginCheck=false;
  const successId=data=>data.check_status?.last_success_id||'';
  const loadedCheckId=successId(d);
  const requireFreshCheck=(requestId='')=>{
    freshCheckAfter=successId(d);
    freshCheckRequest=requestId;
    if(checkRecovery?.id!==requestId)checkRecovery=null;
    freshCheckRequired=true;
    clearLxcUpdate?.();
    legacyCheckReady=false;
    request++;
  };
  const checkResultVerified=(result,refreshed,channel)=>refreshed&&(result.state==='unknown'
    ?d.check_status?.state==='unknown'&&!d.check_status.in_progress&&d.check_status.channel===channel
    :!freshCheckRequired);
  const prepareAvailableLxcUpdate=async selector=>{
    const generation=lxcOfferGeneration;
    try{
      if(prepareLxcUpdate&&!await prepareLxcUpdate(displayedTarget(d)))
        throw Error('Couldn’t prepare the update.');
      return currentUpdate()&&generation===lxcOfferGeneration;
    }catch{
      if(currentUpdate()&&generation===lxcOfferGeneration)
        say('Couldn’t prepare the update. Try Check Now again.',true,selector);
      return false;
    }
  };
  const refresh=async(background=false,timeout,readOnly=false)=>{
    const generation=++request, inventoryGeneration=pluginInventoryGeneration;
    const data=await readUpdateStatus(timeout);
    if(!currentUpdate()||generation!==request||(background&&actionPending())
        ||!data||data.error||typeof data.running_version!=='string')return false;
    const savedChannel=data.settings?.update_channel||'stable';
    if(submittedChannel===savedChannel){
      submittedChannel=null;
      if(channelSelect.value===savedChannel)channelEdited=false;
    }
    if(background&&!updatingPlugins&&!pendingPluginReceipt&&data.plugin_update_pending!==true){
      for(const [name,plugin] of Object.entries(data.plugins||{})){
        const before=d.plugins?.[name];
        if(!plugin.update_check&&before?.commit&&plugin.commit&&before.commit!==plugin.commit
            &&before.source===plugin.source&&before.ref===plugin.ref){
          pluginResults.set(name,{updatedFrom:before});
        }
      }
    }
    d=data;
    if(!browseOnly()&&!channelSavePending&&!channelEdited&&channelSelect.value!==savedChannel){
      channelSelect.value=savedChannel;
      resetReleaseList();
    }
    const check=d.check_status;
    let recoveredLxcSelector=null;
    if(freshCheckRequired&&check?.channel===savedChannel&&check.last_success_channel===savedChannel
        &&!check.in_progress&&['available','current'].includes(check.state)&&successId(d)&&successId(d)!==freshCheckAfter
        &&(!freshCheckRequest||check.last_success_request_id===freshCheckRequest)){
      if(checkRecovery?.id===freshCheckRequest){
        if(checkRecovery.lxc&&check.state==='available')recoveredLxcSelector=checkRecovery.selector;
        else say(checkRecovery.text,false,checkRecovery.selector);
        checkRecovery=null;
      }
      freshCheckRequired=false;
      freshCheckRequest='';
    }
    if(unverifiedPreviewRequest){
      previewRetryVerified=true;
      if(unverifiedPreviewRequest.id===d.last_preview_request_id){
        unverifiedPreviewRequest=null;
        say('ROMarr received the previous preview request. Check the running build and self-update log to verify the result.',false,'#up-preview-message');
      }else if(validPreviewGuard(d.preview_request_guard)&&d.preview_request_guard!==unverifiedPreviewRequest.guard
          &&d.preview_request_pending===false&&d.worker_reserved===false){
        if(unverifiedPreviewRequest.inspection===inspection)clearInspection();
        unverifiedPreviewRequest=null;
        say('The preview changed. Check the running build before trying again.',true,'#up-preview-message');
      }
    }
    if(inventoryGeneration===pluginInventoryGeneration&&!d.plugin_update_pending){
      if(d.plugin_update_pending===false)pluginStatusUnverified=false;
      pluginInventoryStale=false;
      if(pendingPluginCheck&&!checkingPlugins)recordPluginCheck();
      recoverPluginReceipt(d);
    }
    if(!pluginStatusUnverified&&!pluginInventoryStale&&d.plugin_update_pending!==true)pluginPollWarning=false;
    legacyCheckReady=d.worker_reserved===undefined;
    if(!unverifiedPreviewRequest&&typeof d.worker_reserved==='boolean')statusRetryRequired=false;
    observeWorker();
    if(!pendingWorker&&!statusRetryRequired&&!workerStatusUnverified()&&!check?.in_progress){
      $('#up-poll-msg').replaceChildren();
    }
    renderSummary(d);
    bindCheck();
    renderPreview();
    renderPlugins(d);
    if(recoveredLxcSelector&&await prepareAvailableLxcUpdate(recoveredLxcSelector))
      say('Update available.',false,recoveredLxcSelector,'available',false,undefined,true);
    if(readOnly)return true;
    const deferred=RENDER.update.deferredChannelCheck;
    if(deferred?.channel===savedChannel){
      if(!operationBlocked(true))void run($('#up-check'),'UpdateCheck',null,'#up-advanced-message',deferred);
    }else{
      if(deferred)delete RENDER.update.deferredChannelCheck;
      scheduleInvalidatedCheck();
    }
    return true;
  };
  const refreshPlugins=async()=>{
    pluginRefreshPending=actionPending();
    if(!pluginRefreshPending)await refresh();
  };
  const flushPluginRefresh=()=>{
    if(pluginRefreshPending)void refreshPlugins();
  };
  const verifyWorkerStatus=async timeout=>{
    statusRetryRequired=true;
    await refresh(false,timeout);
  };
  const invalidateCheck=(inProgress=false)=>{
    if(!currentUpdate())return;
    requireFreshCheck(freshCheckRequest);
    d={...d,check_status:{...d.check_status,state:'error',reason:'request_failed',in_progress:inProgress,latest_revision:''}};
    renderSummary(d);
    bindCheck();
  };
  const waitingForCheck=()=>{
    const check=d.check_status||{};
    return pendingWorker!==null||(statusRetryRequired&&!legacyCheckReady)||workerStatusBlocks(d)||d.plugin_update_pending===true||pluginStatusUnverified||pluginInventoryStale
      ||check.in_progress||checkRecovery!==null||!!RENDER.update.deferredChannelCheck||(d.settings?.update_check===true&&(
      check.state==='never_checked'||['build_or_channel_changed','nightly_build_changed'].includes(check.reason)));
  };
  const poll=async(force=false)=>{
    if(polling&&(!force||pollRequestInFlight))return;
    const generation=++pollGeneration;
    if(force)request++;
    const expires=Date.now()+45000;
    polling=true;
    try{
      for(let attempt=0;attempt<45&&currentUpdate()&&(force||waitingForCheck());attempt++){
        if(!force||attempt>0)await new Promise(resolve=>setTimeout(resolve,1000));
        const remaining=expires-Date.now();
        if(!currentUpdate()||generation!==pollGeneration||remaining<=0)return;
        if(!actionPending()){
          pollRequestInFlight=true;
          try{
            if(await refresh(true,remaining))force=false;
          }finally{
            pollRequestInFlight=false;
          }
        }
      }
    }finally{
      if(generation===pollGeneration){
        polling=false;
        if(currentUpdate()&&pendingWorker){
          say('The updater has not reported a result yet.',false,'#up-poll-msg');
        }else if(currentUpdate()){
          if(statusRetryRequired||workerStatusUnverified()||d.check_status?.in_progress){
            say('Unable to load update information.',true,'#up-poll-msg');
          }else if(pluginStatusUnverified||pluginInventoryStale||d.plugin_update_pending===true){
            pluginPollWarning=true;
            renderPlugins(d);
            setTimeout(()=>{
              if(currentUpdate()&&(pluginStatusUnverified||pluginInventoryStale||d.plugin_update_pending===true))void poll(true);
            },5000);
          }
        }
      }
    }
  };
  const sameInstalledBuild=(status,record)=>{
    if(record.revision){
      const revision=status?.build?.source_revision||status?.check_status?.running_revision;
      if(record.lxc&&record.ref)return revision===record.revision&&status?.build?.source_ref===record.ref;
      return revision===record.revision;
    }
    const clean=value=>String(value||'').replace(/^v/i,'');
    return clean(status.running_version)===clean(record.version);
  };
  const verifiedInstallStatus=(status,record,requestId)=>{
    const check=status.check_status||{};
    const installedChannel=(!record.revision&&status.settings?.update_channel_managed===true
      &&channels.some(([value])=>value===status.settings.update_channel))?status.settings.update_channel:record.channel;
    return sameInstalledBuild(status,record)&&status.worker_reserved===false&&!check.in_progress
      &&check.channel===installedChannel&&check.last_success_request_id===requestId
      &&['current','available'].includes(check.state);
  };
  const startInstallVerification=(record,heading='Installing')=>{
    if(!showInstallDialog(heading))return false;
    verifyingInstall=true;
    saveInstallRecord(record);
    return true;
  };
  const finishInstallVerification=record=>{
    if(waitingInstall)return waitingInstall;
    waitingInstall=(async()=>{
      let requestId=record.requestId||'';
      let requestStartedAt=record.requestStartedAt||0, retries=record.retries||0;
      const verificationTimeout=20000;
      let verified=false, runningLxc=false, failure='', failedLxc=null, reachable=false;
      try{
        while(currentUpdate()&&installTimeRemaining(record)){
          const status=await readUpdateStatus(4000);
          if(!currentUpdate())return;
          if(record.attempt&&!record.lxc){
            const stored=installRecord();
            if(stored?.attempt===record.attempt&&stored.runId)
              record={...record,runId:stored.runId,unacknowledged:stored.unacknowledged};
          }
          reachable=!!status;
          if(workerLogOutcome(status?.update_log,record.runId).recovery){
            failure='The update stopped. Check the self-update log.';
            break;
          }
          const outcome=lxcFailure(status);
          if(outcome&&(record.attempt?status.lxc_update_attempt===record.attempt
            :!record.unacknowledged||!sameInstalledBuild(status,record))){
            failedLxc=outcome;
            break;
          }
          runningLxc=Boolean(record.lxc&&record.ref&&sameInstalledBuild(status,record)
            &&(status.worker_reserved===false||status.worker_reserved===undefined));
          if(runningLxc&&(status.check_status?.last_success_request_id===undefined||status.worker_reserved===undefined))break;
          if(status?.worker_reserved===false){
            if(record.unacknowledged&&Date.now()-record.unacknowledged>=15000&&!sameInstalledBuild(status,record)){
              failure='Couldn’t confirm the installation.';
              break;
            }
            if(sameInstalledBuild(status,record)){
              if(!record.verificationDeadline){
                record={...record,verificationDeadline:Date.now()+installVerificationWindow};
                saveInstallRecord(record);
              }
              showInstallDialog('Verifying');
              if(requestId&&verifiedInstallStatus(status,record,requestId)){verified=true;break;}
              const idle=status.check_status?.in_progress===false;
              if(requestId&&idle&&status.check_status.last_success_request_id!==requestId
                  &&Date.now()-requestStartedAt>=verificationTimeout){
                if(retries>=1){failure='Couldn’t confirm the installed build.';break;}
                retries++;
                requestId='';
              }
              if(!requestId&&!status.check_status?.in_progress){
                if(!installTimeRemaining(record))break;
                requestId=newRequestId();
                requestStartedAt=Date.now();
                saveInstallRecord({...record,requestId,requestStartedAt,retries});
                const reply=await cmd('UpdateCheck',null,verificationTimeout,requestId).catch(()=>null);
                if(!currentUpdate())return;
                if(reply?.busy){
                  requestId='';
                  saveInstallRecord({...record,requestId,requestStartedAt:0,retries});
                }else if(reply?.ok===false||reply?.state==='unknown'){
                  failure='Couldn’t confirm the installed build.';
                  break;
                }
              }else if(requestId&&!status.check_status?.in_progress&&
                  status.check_status?.last_success_request_id===requestId){
                failure='Couldn’t confirm the installed build.';
                break;
              }
            }
          }
          await new Promise(resolve=>setTimeout(resolve,2000));
        }
        if(!currentUpdate())return;
        saveInstallRecord(null);
        if(verified){location.reload();return;}
        if(failedLxc){
          const [heading,detail]=failedLxc;
          showInstallDialog(heading,true,detail);
        }
        else if(runningLxc&&reachable)showInstallDialog('ROMarr Is Running',true,
          'The selected build is running. The follow-up check couldn’t be confirmed. Use Check Now to try again.');
        else if(record.lxc&&!failure&&!reachable)showInstallDialog('ROMarr Isn’t Responding',true,lxcOfflineMessage);
        else if(record.lxc)showInstallDialog('Something Went Wrong',true,systemLogMessage);
        else showInstallDialog(failure||'Couldn’t confirm the installed build.',true);
      }finally{
        waitingInstall=null;
        if(currentUpdate()&&!verified){
          verifyingInstall=false;
          void refresh(false,5000);
        }
      }
    })();
    return waitingInstall;
  };
  const checkCommand=async timeout=>{
    const id=newRequestId();
    freshCheckRequest=id;
    const result=await cmd('UpdateCheck',null,timeout,id);
    if(result.busy||result.ok===false||result.error)freshCheckRequest='';
    return result;
  };
  const showTopCheck=()=>{
    topCheckPending=true;
    manualResultCurrent=false;
    $('#up-update-heading').innerHTML='<h2 id="update-heading">Checking for Updates…</h2>';
    say('',false,'#up-poll-msg');
    say('',false,'#up-lxc-status');
    $('#up-lxc-result').replaceChildren();
    say('',false,'#up-msg','checking');
  };
  const run=async(button,name,target=null,selector='#up-msg',deferred=null,action=gitHubAction,topCheck=false)=>{
    const manualCheck=name==='UpdateCheck';
    if(!currentUpdate()||operationBlocked(manualCheck))return;
    const checkChannel=d.settings?.update_channel||d.check_status?.channel||'stable';
    if(!manualCheck){
      updatedTarget=null;
      applyPending=true;
      $('#up-check').disabled=true;
      $('#up-channel-save').disabled=true;
    }
    const restoreFocus=typeof document!=='undefined'&&document.activeElement===button;
    if(manualCheck){
      updatedTarget=null;
      if(RENDER.update.deferredChannelCheck?.channel===checkChannel)delete RENDER.update.deferredChannelCheck;
      manualCheckPending=true;
      requireFreshCheck();
      const apply=$('#up-apply');
      if(apply)apply.disabled=true;
    }
    syncAdvancedActions();
    button.disabled=true;
    const started=topCheck?performance.now():null;
    if(topCheck)showTopCheck();
    else say(manualCheck?'Checking for updates…':'',false,selector,manualCheck?'checking':'');
    let gitInstall=null;
    if(target){
      const startedAt=Date.now();
      gitInstall={channel:target.channel,started:startedAt,unacknowledged:startedAt,attempt:newRequestId(),
        ...(target.channel==='nightly'?{revision:target.candidate}:{version:target.candidate})};
      saveInstallRecord(gitInstall);
      pendingInstallTarget=target;
      renderSummary(d);
      bindCheck();
    }
    try{
      const result=await (manualCheck?checkCommand():cmd(name,target));
      if(gitInstall){
        const saved=installRecord();
        const sameAttempt=saved?.attempt===gitInstall.attempt;
        if(result.ok&&result.state==='launched'){
          gitInstall={...(sameAttempt?saved:gitInstall),unacknowledged:0,runId:result.run_id};
          if(sameAttempt)saveInstallRecord(gitInstall);
        }else if(sameAttempt)saveInstallRecord(null);
      }
      if(result.busy&&deferred&&RENDER.update.channelSave===deferred&&!RENDER.update.deferredChannelCheck){
        RENDER.update.deferredChannelCheck=deferred;
      }
      if(!currentUpdate())return;
      if(name==='UpdateCheck'){
        if(result.error&&!result.busy)throw Error(result.error);
        const refreshed=await refresh();
        if(topCheck&&currentUpdate())await finishCheckFeedback(started);
        if(!currentUpdate())return;
        if(result.busy){
          if(!refreshed){
            statusRetryRequired=true;
            invalidateCheck();
          }
          void poll(true);
        }else if(!refreshed||(result.ok===false&&freshCheckRequired))invalidateCheck(refreshed&&d.check_status?.in_progress===true);
        if(result.ok!==false&&!result.busy&&!checkResultVerified(result,refreshed,checkChannel)){
          if(!refreshed&&['available','current'].includes(result.state)&&freshCheckRequest){
            checkRecovery={id:freshCheckRequest,selector,text:'Update check complete.',
              lxc:topCheck&&d.settings?.update_channel_managed===true};
          }
          say('Couldn’t confirm the update check.'+(checkRecovery?'':' Try Check Now again.'),true,selector);
          return;
        }
      }else if(result.stale){
        invalidateCheck();
        say(result.error,true,selector);
        return;
      }else if(result.ok&&result.state==='launched'){
        requireFreshCheck();
        startWorker(result,selector,target);
        if(gitInstall&&startInstallVerification(gitInstall))void finishInstallVerification(gitInstall);
        return;
      }else if(!result.ok){
        if(result.check_required)requireFreshCheck();
        await verifyWorkerStatus();
      }
      const completed=name==='UpdateCheck'&&result.ok!==false&&['available','current'].includes(result.state);
      const inlineResult=completed&&topCheck&&selector==='#up-msg';
      if(topCheck){
        manualResultCurrent=inlineResult&&result.state==='current';
        if(inlineResult&&result.state==='available'&&d.settings?.update_channel_managed===true){
          if(!await prepareAvailableLxcUpdate(selector))return;
        }
      }
      const text=inlineResult?(result.state==='available'?'Update available.':'')
        :completed?'Update check complete.':result.error||result.message||'Done.';
      say(text,result.ok===false&&!result.busy,selector,inlineResult?result.state:'',false,action,inlineResult);
    }catch(error){
      const rejected=[400,401,403].includes(error.responseStatus);
      if(rejected&&gitInstall&&installRecord()?.attempt===gitInstall.attempt)saveInstallRecord(null);
      if(!currentUpdate())return;
      if(manualCheck){
        const recoveringRequest=freshCheckRequest;
        const refreshed=await refresh(false,5000);
        if(topCheck&&currentUpdate())await finishCheckFeedback(started);
        if(!currentUpdate())return;
        if(!refreshed){
          statusRetryRequired=true;
          invalidateCheck();
        }
        const recovered=refreshed&&recoveringRequest&&!freshCheckRequired
          &&d.check_status?.last_success_request_id===recoveringRequest;
        const recoverLxc=topCheck&&d.settings?.update_channel_managed===true;
        if(recovered){
          if(recoverLxc&&d.check_status?.state==='available'){
            if(await prepareAvailableLxcUpdate(selector))
              say('Update available.',false,selector,'available',false,action,true);
          }else say('Update check complete.',false,selector);
        }else{
          if(recoveringRequest)checkRecovery={id:recoveringRequest,selector,text:'Update check complete.',lxc:recoverLxc};
          say(error.message,true,selector,'',false,action);
        }
      }else{
        if(!rejected){
          requireFreshCheck();
          if(gitInstall&&startInstallVerification(gitInstall))void finishInstallVerification(gitInstall);
        }
        await verifyWorkerStatus();
        say(error.message+(freshCheckRequired?' Check status and run Check Now before trying again.':''),true,selector,'',false,action);
      }
    }
    finally{
      if(manualCheck){
        topCheckPending=false;
        manualCheckPending=false;
        if(currentUpdate()){
          const focused=document.activeElement;
          renderSummary(d);
          bindCheck();
          if(restoreFocus)restoreCheckFocus(button,focused);
          if(d.check_status?.in_progress||checkRecovery)void poll();
        }
      }else{
        pendingInstallTarget=null;
        applyPending=false;
        if(currentUpdate()){
          const focused=restoreFocus?document.activeElement:null;
          $('#up-channel-save').disabled=false;
          renderSummary(d);
          bindCheck();
          if(restoreFocus&&(focused===document.body||focused===button)){
            const focusTarget=['#up-apply','#up-check']
              .map(selector=>$(selector)).find(action=>action&&!action.disabled);
            if(focusTarget&&focusTarget!==document.activeElement)focusTarget.focus({preventScroll:true});
          }
          if(pendingWorker||statusRetryRequired||workerStatusBlocks(d))void poll();
        }
      }
      if(currentUpdate())flushPluginRefresh();
    }
  };
  function pluginCheckInventory(data=d){
    return JSON.stringify(Object.entries(data.plugins||{})
      .map(([name,plugin])=>[name,pluginObservation(plugin)]).sort());
  }
  const syncPluginCheckFailure=()=>{
    const failure=view.pluginCheckFailure;
    if(!failure)return;
    if(failure.inventory!==pluginCheckInventory()){
      view.pluginCheckFailure=null;
      if(showingPluginCheckFailure)say('',false,'#up-plugin-msg');
    }else if(!checkingPlugins&&!updatingPlugins&&!$('#up-plugin-msg').innerHTML){
      say('Last check failed · '+localDateTime(new Date(failure.time)),true,'#up-plugin-msg');
      showingPluginCheckFailure=true;
    }
  };
  const recordPluginCheckFailure=()=>{
    view.pluginCheckFailure={inventory:pluginCheckInventory(),time:Date.now()};
  };
  function recordPluginCheck(){
    pendingPluginCheck=false;
    attemptedPluginObservations.clear();
    const statuses=Object.values(d.plugins||{}).map(plugin=>plugin.update_check?.status);
    if(statuses.includes('failed'))recordPluginCheckFailure();
    else{
      view.pluginCheckFailure=null;
      if(statuses.some(status=>!['current','available','source_moved'].includes(status)))
        say('Check failed',true,'#up-plugin-msg');
    }
  }
  function syncAdvancedActions(){
    syncReleaseMode?.();
    $('#up-channel-save').disabled=browseOnly()||operationBlocked()
      ||!!$('#up-channel').selectedOptions?.[0]?.disabled;
    const restore=$('#up-pr-restore'), preview=$('#up-pr-apply');
    const previewBlocked=applyBlocked()||!validPreviewGuard(d.preview_request_guard);
    if(restore){
      const toolsAvailable=!!canInstall(d.install);
      restore.disabled=previewBlocked||!toolsAvailable;
      const help=$('#up-pr-restore-help');
      if(help)help.hidden=toolsAvailable;
    }
    if(preview)preview.disabled=previewBlocked||!canInstall(d.install)||!!d.preview;
    const lxcApply=$('#up-lxc-update');
    if(lxcApply&&!lxcApply.hidden)lxcApply.disabled=applyBlocked();
    syncLxcSwitch?.();
    syncPluginActions();
  }
  function restoreCheckFocus(button,focused){
    if(focused!==document.body&&focused!==button)return;
    const lxcApply=d.lxc_channel_switch?$('#up-lxc-update'):null;
    const target=[lxcApply,$('#up-apply'),$('#up-check')]
      .find(action=>action&&!action.hidden&&!action.disabled);
    if(target&&!target.disabled&&target!==document.activeElement)target.focus({preventScroll:true});
  }
  function bindCheck(){
    syncAdvancedActions();
    const topCheck=$('#up-check');
    const build=d.build||{};
    const preview=hasUpdateBuildIdentity(build)&&build.type==='development'&&build.source_ref.startsWith('refs/pull/');
    if(preview)topCheck.disabled=operationBlocked(true);
    topCheck.onclick=async event=>{
      const button=event.currentTarget||event.target;
      if(!currentUpdate()||operationBlocked(true))return;
      const action=beginGitHubAction();
      if(!preview){
        const pending=run(button,'UpdateCheck',null,'#up-msg',null,action,true);
        topCheckRun=pending;
        try{return await pending;}finally{if(topCheckRun===pending)topCheckRun=null;}
      }
      const restoreFocus=typeof document!=='undefined'&&document.activeElement===button;
      manualCheckPending=true;
      bindCheck();
      const started=performance.now();
      showTopCheck();
      try{
        const result=await updateRequest('/api/v1/update/pr-preview/check',{cache:'no-store'},12000);
        if(!currentUpdate())return;
        await finishCheckFeedback(started);
        if(!currentUpdate())return;
        if(['current','unavailable'].includes(result.state)||(result.state==='available'&&validSha(result.latest_revision)))
          d={...d,preview_check:result};
        const label={available:'New Update Available',current:'Updates'}[result.state]||result.message;
        say(label,false,'#up-msg',result.state,false,action);
      }catch(error){
        if(!currentUpdate())return;
        await finishCheckFeedback(started);
        if(!currentUpdate())return;
        if(error.responseStatus===409)say(error.message,false,'#up-msg','unavailable',true);
        else say(error.message===gitHubFailure?gitHubFailure:'Couldn’t check for updates.',true,'#up-msg','',false,action);
      }finally{
        topCheckPending=false;
        manualCheckPending=false;
        if(currentUpdate()){
          const focused=restoreFocus?document.activeElement:null;
          renderSummary(d);
          bindCheck();
          if(restoreFocus)restoreCheckFocus(button,focused);
          flushPluginRefresh();
        }
      }
    };
    const previewRetry=$('#up-preview-retry');
    if(previewRetry)previewRetry.onclick=()=>{
      if(!currentUpdate()||actionPending()||!canInstall(d.install)||!canRetryPreview(d))return;
      const retry=unverifiedPreviewRequest;
      const target=retry.path==='/apply'
        ?'applying PR #'+retry.payload.number+' at '+retry.payload.head.slice(0,12)
        :'restoring the previous code for PR #'+retry.previewNumber;
      if(confirm('Retry '+target+'?'))return runPreview(previewRetry,retry);
    };
    const dismiss=$('#up-preview-dismiss');
    if(dismiss)dismiss.onclick=()=>{
      if(!currentUpdate()||actionPending()||!canRetryPreview(d))return;
      if(unverifiedPreviewRequest.inspection===inspection)clearInspection();
      unverifiedPreviewRequest=null;
      previewRetryVerified=false;
      statusRetryRequired=false;
      previewSay('Preview retry dismissed. No new request was sent.');
      renderSummary(d);
      bindCheck();
    };
    const apply=$('#up-apply'), target=displayedTarget(d);
    if(apply)apply.onclick=async event=>{
      if(!currentUpdate()||applyBlocked()||freshCheckRequired||!target)return;
      await run(event.currentTarget||event.target,'ApplyUpdate',target,'#up-msg',null,beginGitHubAction());
    };
  }
  let pluginPanelMarkup=pluginMarkup(d);
  const positionPluginStatus=()=>$('#up-plugin-status-slot')?.append?.($('#up-plugin-msg'));
  const alignPluginStatuses=()=>{
    const table=$('#up-plugin-panel').querySelector?.('table');
    if(!table?.tHead||!window.matchMedia('(min-width:621px)').matches)return;
    const heading=table.querySelector('.update-plugin-status-heading').getBoundingClientRect();
    let left=-Infinity, right=Infinity;
    for(const row of table.tBodies[0].rows){
      const version=row.querySelector('.update-plugin-version-label').getBoundingClientRect();
      const anchor=row.querySelector('.update-plugin-details-box:not([hidden])')
        ||row.querySelector('[data-plugin-details]');
      const details=anchor.getBoundingClientRect();
      const leftToRight=version.left<details.left;
      left=Math.max(left,leftToRight?version.right:details.right);
      right=Math.min(right,leftToRight?details.left:version.left);
    }
    const gap=right-left;
    const offset=Number.isFinite(gap)&&gap>0?(left+right-heading.left-heading.right)/2:0;
    table.style.setProperty('--update-plugin-status-offset',offset+'px');
    table.style.setProperty('--update-plugin-status-width',Number.isFinite(gap)&&gap>0?gap+'px':'100%');
  };
  if(typeof ResizeObserver==='function'){
    const stopPluginLayout=()=>{
      if(currentUpdate())return;
      pluginLayout.disconnect();
      window.removeEventListener('hashchange',stopPluginLayout);
    };
    const pluginLayout=new ResizeObserver(()=>{
      if(currentUpdate())alignPluginStatuses();
      else stopPluginLayout();
    });
    pluginLayout.observe($('#up-plugin-panel'));
    window.addEventListener('hashchange',stopPluginLayout);
  }
  function renderPlugins(data){
    $('#up-plugin-section').hidden=!pluginUpdatesSupported(data);
    const panel=$('#up-plugin-panel'), markup=pluginMarkup(data);
    const detachedResults=Array.from(pluginResults).filter(([name,result])=>
      result.tone==='warning'&&!Object.hasOwn(data.plugins||{},name));
    const detachedMarkup=detachedResults.map(([name,result])=>'<p class="update-action-error">'
      +esc(name)+': '+esc(result.text)+'</p>').join('');
    const detached=$('#up-plugin-detached-result');
    if(detached.innerHTML!==detachedMarkup)detached.innerHTML=detachedMarkup;
    const inventoryNote=$('#up-plugin-inventory-note');
    inventoryNote.hidden=!pluginInventoryStale&&!pluginPollWarning;
    inventoryNote.textContent=pluginPollWarning?'Plugin status is still unverified.':pluginInventoryStale?
      'Installed plugin revisions could not be refreshed.':'';
    if(markup!==pluginPanelMarkup){
      const focused=typeof document==='undefined'?null:document.activeElement;
      const restoreFocus=focused&&focused===$('#up-plugins');
      panel.after?.($('#up-plugin-msg'));
      panel.innerHTML=pluginPanelMarkup=markup;
      positionPluginStatus();
      if(restoreFocus)$('#up-plugins')?.focus?.({preventScroll:true});
    }
    syncPluginCheckFailure();
    alignPluginStatuses();
    bindPlugins();
  }
  function syncPluginActions(){
    const button=$('#up-plugins');
    const progress=$('#up-plugin-progress');
    const busy=updatingPlugins||checkingPlugins||d.plugin_update_pending===true
      ||applyPending||pendingWorker!==null||d.worker_reserved===true;
    const indicator=busy?checkIndicatorMarkup('checking')
      +'<span class="update-check-status-text">'+(checkingPlugins?'Checking plugin updates':'Update in progress')+'</span>':'';
    if(progress&&progress.innerHTML!==indicator)progress.innerHTML=indicator;
    if(button)button.disabled=pluginBlocked()||checkingPlugins;
  }
  function restorePluginFocus(button,focused){
    if(focused!==document.body&&focused!==button)return;
    const target=['#up-plugins','#up-check']
      .map(selector=>$(selector)).find(action=>action&&!action.disabled);
    if(target&&target!==document.activeElement)target.focus({preventScroll:true});
  }
  const applyPluginBatchResult=result=>{
    if(result.ok===true)view.pluginCheckFailure=null;
    const failed=result.failed||{};
    const offerRejected=result.offer_rejected===true;
    const batchBlocked=offerRejected||result.busy||result.ok===false&&!Object.keys(failed).length
      &&!Array.isArray(result.updated)&&!Array.isArray(result.unchanged);
    for(const name of Object.keys(checkedPlugins)){
      if(batchBlocked){
        pluginResults.delete(name);
        continue;
      }
      pluginResults.set(name,pluginBatchResult(name));
    }
    function pluginBatchResult(name){
      if(Object.hasOwn(failed,name))return {
        text:checkedPlugins[name]?.source?'Update failed':'No update source',tone:'warning',icon:'⚠',
        identity:pluginIdentity(checkedPlugins[name]),observation:pluginObservation(checkedPlugins[name])};
      const migrated=Object.hasOwn(result.migrated||{},name)?result.migrated[name]:undefined;
      const observation=pluginObservation(d.plugins?.[name]);
      if(result.updated?.includes(name)){
        return {updatedFrom:checkedPlugins[name],migrated};
      }
      if(result.unchanged?.includes(name))return {text:'Up to Date',tone:'current',icon:'✓',migrated,observation,
        identity:pluginIdentity(checkedPlugins[name])};
      return {text:'Result unconfirmed',tone:'warning',icon:'⚠'};
    }
    if(offerRejected)say('No plugins were installed. '+result.message,true,'#up-plugin-msg');
    else if(batchBlocked&&!result.busy)say('Couldn’t start plugin updates.',true,'#up-plugin-msg');
  };
  function bindPlugins(){
    const button=$('#up-plugins');
    if(!button)return;
    syncPluginActions();
    $('#up-plugin-panel').onclick=event=>{
      const control=event.target.closest?.('button[data-plugin-details]');
      if(!control)return;
      const name=control.dataset.pluginDetails;
      const details=$('#'+control.getAttribute('aria-controls'));
      const expanded=!expandedPlugins.has(name);
      if(expanded)expandedPlugins.add(name);
      else expandedPlugins.delete(name);
      control.setAttribute('aria-expanded',String(expanded));
      if(details)details.hidden=!expanded;
      alignPluginStatuses();
      pluginPanelMarkup=pluginMarkup(d);
    };
    button.onclick=async()=>{
      if(!currentUpdate()||!pluginUpdatesSupported(d)||pluginBlocked()||checkingPlugins)return;
      const restoreFocus=typeof document!=='undefined'&&document.activeElement===button;
      const targets=pluginUpdateTargets(d);
      if(!targets.length){
        const started=performance.now();
        checkingPlugins=true;
        renderPlugins(d);
        say('',false,'#up-plugin-msg');
        try{
          const result=await cmd('PluginUpdateCheck',null,65000);
          if(!currentUpdate())return;
          await finishCheckFeedback(started);
          if(!currentUpdate())return;
          if(result.ok){
            pluginResults=new Map();
            pendingPluginCheck=true;
            pluginInventoryStale=true;
            pluginInventoryGeneration++;
            await refreshPlugins();
          }
          if(!currentUpdate())return;
          if(!result.ok&&!result.busy)recordPluginCheckFailure();
        }catch(error){
          if(!currentUpdate())return;
          await finishCheckFeedback(started);
          if(currentUpdate())recordPluginCheckFailure();
        }finally{
          checkingPlugins=false;
          if(currentUpdate()){
            if(pendingPluginCheck&&!pluginInventoryStale)recordPluginCheck();
            const focused=restoreFocus?document.activeElement:null;
            renderSummary(d);
            bindCheck();
            renderPlugins(d);
            if(restoreFocus)restorePluginFocus(button,focused);
            if(pluginInventoryStale)void poll();
          }
        }
        return;
      }
      checkedPlugins=Object.fromEntries(targets);
      for(const [name,plugin] of targets)attemptedPluginObservations.set(name,pluginObservation(plugin));
      updatingPlugins=true;
      button.disabled=true;
      renderSummary(d);
      bindCheck();
      say('',false,'#up-plugin-msg');
      renderPlugins(d);
      try{
        // The server updates plugins sequentially. Bound client wait while leaving time for a batch.
        pendingPluginReceipt=newRequestId();
        pluginUpdatePostPending=true;
        const offers=Object.fromEntries(targets.map(([name,plugin])=>[name,plugin.update_check.offered_revision]));
        const result=await cmd('ApplyPluginUpdates',offers,300000,pendingPluginReceipt);
        pluginUpdatePostPending=false;
        if(!currentUpdate())return;
        pendingPluginReceipt=null;
        pluginInventoryStale=true;
        pluginInventoryGeneration++;
        await refreshPlugins();
        if(!currentUpdate())return;
        applyPluginBatchResult(result);
      }catch(error){
        pluginUpdatePostPending=false;
        if(currentUpdate()&&!recoverPluginReceipt(d)){
          pluginStatusUnverified=true;
          pluginInventoryStale=true;
          pluginInventoryGeneration++;
          for(const name of Object.keys(checkedPlugins))
            pluginResults.set(name,{text:'Result unconfirmed',tone:'warning',icon:'⚠'});
          say('Couldn’t confirm the plugin update.',true,'#up-plugin-msg');
          if(actionPending())pluginRefreshPending=true;
          else await refresh(false,5000);
        }
      }finally{
        updatingPlugins=false;
        if(currentUpdate()){
          const focused=restoreFocus?document.activeElement:null;
          renderSummary(d);
          bindCheck();
          renderPlugins(d);
          if(restoreFocus)restorePluginFocus(button,focused);
          if(pluginStatusUnverified||pluginInventoryStale||d.plugin_update_pending===true)void poll();
        }
      }
    };
  }
  renderSummary(d);
  bindCheck();
  positionPluginStatus();
  syncPluginCheckFailure();
  bindPlugins();
  let invalidatedCheckScheduled=false;
  const canRecheck=()=>currentUpdate()&&d.settings?.update_check===true&&!operationBlocked(true)
    &&['build_or_channel_changed','nightly_build_changed'].includes(d.check_status?.reason);
  function scheduleInvalidatedCheck(){
    if(invalidatedCheckScheduled||!canRecheck())return;
    invalidatedCheckScheduled=true;
    setTimeout(()=>{
      if(!canRecheck()){
        invalidatedCheckScheduled=false;
        return;
      }
      const deferred=RENDER.update.deferredChannelCheck;
      const channel=d.settings?.update_channel||d.check_status?.channel||'stable';
      if(deferred?.channel===channel){
        void run($('#up-check'),'UpdateCheck',null,'#up-advanced-message',deferred);
      }else{
        void run($('#up-check'),'UpdateCheck');
      }
    },0);
  }
  if(waitingForCheck())void poll(!!RENDER.update.deferredChannelCheck);
  scheduleInvalidatedCheck();
  const advancedSay=(text,bad,action)=>say(text,bad,bad?'#up-msg':'#up-advanced-message','',false,action);
  const previewSay=(text,bad,action)=>say(text,bad,'#up-preview-message','',false,action);
  $('#up-channel-save').onclick=async e=>{
    if(!currentUpdate()||browseOnly()||operationBlocked())return;
    if($('#up-channel').selectedOptions?.[0]?.disabled)return;
    const action=beginGitHubAction();
    say('');
    advancedSay('');
    $('#up-channel-saved').innerHTML='';
    channelSavePending=true;
    e.target.disabled=true;
    const select=$('#up-channel'),channel=select.value;
    const save={channel};
    RENDER.update.channelSave=save;
    submittedChannel=channel;
    select.disabled=true;
    syncReleasePicker();
    requireFreshCheck();
    renderSummary(d);
    bindCheck();
    let confirmed=false, busyDeadline=null, saveStatus=null;
    try{
      let saved;
      try{
        saved=await updateRequest('/api/v1/config',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({update_channel:channel})});
      }catch(error){
        if(!currentUpdate()||error.responseStatus)throw error;
        saveStatus=await refresh(false,5000);
        if(!currentUpdate()||!saveStatus||d.settings?.update_channel!==channel)throw error;
      }
      submittedChannel=null;
      if(saved?.error)throw Error(saved.error);
      confirmed=true;
      if(RENDER.update.channelSave!==save)return;
      delete RENDER.update.deferredChannelCheck;
      if(currentUpdate()){
        channelEdited=false;
        $('#up-channel-saved').innerHTML='<span aria-hidden="true">✓</span> Channel saved';
        say('');
        requireFreshCheck();
        d={...d,settings:{...d.settings,update_channel:channel},
          check_status:{...d.check_status,channel,state:'unknown',reason:'channel_saved',latest_revision:''}};
        renderSummary(d);
        bindCheck();
      }
      let result=await checkCommand();
      if(result.busy){
        if(currentUpdate())advancedSay('Waiting for the current check to finish…');
        busyDeadline=Date.now()+15000;
        for(let attempt=0;attempt<10&&Date.now()<busyDeadline;attempt++){
          await new Promise(resolve=>setTimeout(resolve,Math.min(1000,busyDeadline-Date.now())));
          const remaining=busyDeadline-Date.now();
          if(remaining<=0)break;
          const status=currentUpdate()?(await refresh(false,remaining)?d:null):await readUpdateStatus(remaining);
          if(RENDER.update.channelSave!==save)return;
          if(!status||status.error||typeof status.running_version!=='string')continue;
          if(status.settings?.update_channel!==channel){
            if(currentUpdate()){
              select.value=status.settings?.update_channel||'stable';
              resetReleaseList();
              advancedSay('The saved channel changed before this check could start.',true);
            }
            return;
          }
          if(!status.check_status?.in_progress){
            const timeLeft=busyDeadline-Date.now();
            if(timeLeft>0){
              if(currentUpdate())requireFreshCheck();
              result=await checkCommand(timeLeft);
              if(!result.busy)break;
            }
          }
        }
        if(result.busy){
          if(RENDER.update.channelSave===save)RENDER.update.deferredChannelCheck=save;
          if(!currentUpdate())return;
          statusRetryRequired=true;
          invalidateCheck(d.check_status?.in_progress===true);
          advancedSay('The check will start when the current check finishes.',true);
          return;
        }
      }
      if(!currentUpdate())return;
      if(result.error&&!result.busy)throw Error(result.error);
      const remaining=busyDeadline===null?60000:busyDeadline-Date.now();
      const refreshed=remaining>0&&await refresh(false,remaining);
      if(!currentUpdate())return;
      if(!refreshed&&busyDeadline!==null)statusRetryRequired=true;
      const savedChannel=d.settings?.update_channel||'stable';
      if(refreshed&&savedChannel!==channel){
        select.value=savedChannel;
        resetReleaseList();
        const label=channels.find(([value])=>value===savedChannel)?.[1]||savedChannel;
        advancedSay('The saved channel changed to '+label+' before this check finished.',true);
        return;
      }
      if(!refreshed||(result.ok===false&&freshCheckRequired))invalidateCheck(refreshed&&d.check_status?.in_progress===true);
      const verified=checkResultVerified(result,refreshed,channel);
      if(!refreshed&&result.ok!==false&&['available','current'].includes(result.state)&&freshCheckRequest){
        checkRecovery={id:freshCheckRequest,selector:'#up-msg',text:'Update check complete.'};
      }
      const unverified='Couldn’t verify the update status.';
      const previewLookup=result.reason==='pull_request_preview'&&result.ok!==false;
      const noBuild=previewLookup&&/^No .+ build is available\.$/.test(result.message||'');
      const message=noBuild||verified&&result.ok!==false&&result.state==='current'?''
        :result.error||result.message||'';
      if(noBuild){advancedSay('');return;}
      advancedSay(!verified&&result.ok!==false?unverified:message,!verified||result.ok===false,action);
    }catch(error){
      if(currentUpdate()){
        const remaining=busyDeadline===null?5000:Math.min(5000,busyDeadline-Date.now());
        const refreshed=saveStatus??(remaining>0&&await refresh(false,remaining));
        if(!currentUpdate())return;
        if(!refreshed)statusRetryRequired=true;
        if(!confirmed&&saveStatus===false&&RENDER.update.channelSave===save&&!RENDER.update.deferredChannelCheck){
          RENDER.update.deferredChannelCheck=save;
        }
        const persisted=d.settings?.update_channel||'stable';
        if(refreshed&&select.value!==persisted){
          select.value=persisted;
          channelEdited=false;
          submittedChannel=null;
          resetReleaseList();
        }
        const verified=confirmed&&refreshed&&!freshCheckRequired
          &&(d.settings?.update_channel||'stable')===channel;
        if(verified){
          advancedSay('Update check complete.');
        }else{
          invalidateCheck(refreshed&&d.check_status?.in_progress===true);
          if(confirmed&&freshCheckRequest){
            checkRecovery={id:freshCheckRequest,selector:'#up-msg',text:'Update check complete.'};
          }
          advancedSay(error.message,true,action);
        }
      }
    }finally{
      channelSavePending=false;
      if(currentUpdate()){
        e.target.disabled=false;
        select.disabled=false;
        syncReleasePicker();
        renderSummary(d);
        bindCheck();
        if(statusRetryRequired||d.check_status?.in_progress||checkRecovery)void poll();
        flushPluginRefresh();
      }
    }
  };
  const savedReleaseMessage='Showing saved releases. Couldn’t refresh from GitHub.';
  let releaseCatalogue, releaseCatalogueExpires=0;
  const readReleaseCatalogue=()=>{
    if(releaseCatalogueExpires&&Date.now()>=releaseCatalogueExpires){
      releaseCatalogue=null;
      releaseCatalogueExpires=0;
    }
    return releaseCatalogue??=updateRequest('/api/v1/update/releases?channel=alpha')
      .then(catalogue=>{
        if(!Array.isArray(catalogue.items))throw Error(gitHubFailure);
        if(catalogue.stale===true)throw Error("Couldn’t verify release availability.");
        releaseCatalogueExpires=Date.now()+300000;
        return catalogue.items;
      }).catch(error=>{releaseCatalogue=null;releaseCatalogueExpires=0;throw error;});
  };
  const enhanceChannelPicker=(channel,id,beforeOpen)=>{
    if(typeof HTMLElement==='undefined'||!(channel instanceof HTMLElement)){
      if(beforeOpen)channel.addEventListener?.('pointerdown',beforeOpen);
      return ()=>{};
    }
    const picker=$('#'+id+'-picker'), trigger=$('#'+id+'-trigger'), options=$('#'+id+'-options');
    const labelElement=$('#page').querySelector('label[for="'+channel.id+'"]');
    if(labelElement)labelElement.htmlFor=trigger.id;
    let opening=null;
    const close=()=>{
      opening=null;
      options.hidden=true;
      trigger.removeAttribute('aria-busy');
      trigger.setAttribute('aria-expanded','false');
      document.removeEventListener('pointerdown',dismissOutside);
      window.removeEventListener('hashchange',close);
    };
    const dismissOutside=event=>{if(!picker.contains(event.target))close();};
    let markup='';
    const syncPicker=()=>{
      const label=channel.selectedOptions[0]?.textContent||'Choose a channel';
      trigger.textContent=label;
      trigger.setAttribute('aria-label',channel.getAttribute('aria-label')+': '+label);
      trigger.disabled=channel.disabled;
      if(trigger.disabled)close();
      if(options.hidden)return;
      const next=Array.from(channel.options).filter(option=>!option.hidden).map(option=>
        '<button class="update-channel-option" type="button" data-channel="'+esc(option.value)
        +'" aria-pressed="'+option.selected+'"'+(option.disabled?' disabled':'')+'>'
        +esc(option.textContent)+'</button>').join('');
      if(next!==markup){
        const focused=options.contains(document.activeElement)?document.activeElement.dataset.channel:'';
        options.innerHTML=next;
        markup=next;
        if(focused){
          const replacement=Array.from(options.children).find(choice=>choice.dataset.channel===focused&&!choice.disabled);
          (replacement||trigger).focus({preventScroll:true});
        }
      }
    };
    trigger.onclick=async()=>{
      if(opening||!options.hidden){close();return;}
      const request={};
      opening=request;
      document.addEventListener('pointerdown',dismissOutside);
      window.addEventListener('hashchange',close,{once:true});
      if(beforeOpen){
        trigger.setAttribute('aria-busy','true');
        await beforeOpen();
      }
      if(opening!==request)return;
      if(!currentUpdate()||trigger.disabled||picker.closest('[hidden]')){close();return;}
      opening=null;
      trigger.removeAttribute('aria-busy');
      options.hidden=false;
      trigger.setAttribute('aria-expanded','true');
      syncPicker();
    };
    options.onclick=event=>{
      const button=event.target.closest('button[data-channel]');
      const option=button&&Array.from(channel.options).find(item=>item.value===button.dataset.channel);
      if(channel.disabled||!option||option.disabled||option.hidden)return;
      channel.value=option.value;
      channel.onchange();
      close();
      trigger.focus();
    };
    picker.onkeydown=event=>{
      if(event.key==='Escape'&&(opening||!options.hidden)){
        event.preventDefault();
        close();
        trigger.focus();
      }
    };
    picker.onfocusout=event=>{if(event.relatedTarget&&!picker.contains(event.relatedTarget))close();};
    channel.hidden=true;
    picker.hidden=false;
    return syncPicker;
  };
  if(d.lxc_channel_switch){
    const channel=$('#up-lxc-channel'), check=$('#up-lxc-check');
    const topApply=$('#up-lxc-update');
    const installedChannel=()=>d.settings?.update_channel_managed===true?d.settings.update_channel:'';
    const sameChannel=()=>channel.value===installedChannel();
    const selectedOption=Array.from(channel.options||[]).find(option=>option.value===view.lxcChannel&&!option.disabled);
    if(selectedOption)channel.value=selectedOption.value;
    const retryMessage=$('#up-lxc-retry-message'), retryDetail=$('#up-lxc-retry-detail');
    const retryLimit=3, retryCooldown=30000;
    let switchUnavailable='', retryTimer;
    const retryCount=()=>{
      const failure=view.switchFailures.get(channel.value);
      return failure&&failure.until>Date.now()?failure.count:0;
    };
    const showSwitchFailure=()=>{
      clearTimeout(retryTimer);
      const count=retryCount();
      const message=switchUnavailable||(count>=retryLimit
        ?'Couldn’t switch channels. Try again in a moment.'
        :count?'Couldn’t switch channels. Click Switch Now to try again.':'');
      retryMessage.hidden=!message;
      retryDetail.textContent=message;
      if(!switchUnavailable&&count>=retryLimit){
        retryTimer=setTimeout(()=>{
          if(currentUpdate()){showSwitchFailure();syncLxcSwitch();}
        },view.switchFailures.get(channel.value).until-Date.now());
      }
    };
    const failedSwitch=selected=>{
      if(channel.value!==selected)return;
      view.switchFailures.set(selected,{count:retryCount()+1,until:Date.now()+retryCooldown});
      lxcStatus('');
      showSwitchFailure();
      syncLxcSwitch();
    };
    let availableLxcStages=null, renderedInstalledChannel=installedChannel();
    const syncPicker=enhanceChannelPicker(channel,'up-lxc',loadLxcChannels);
    syncLxcSwitch=()=>{
      if(topOffer&&!matchesDisplayedLxcTarget(topOffer.checkedTarget))clearLxcUpdate();
      if(renderedInstalledChannel!==installedChannel())renderChannelAvailability(true);
      const blocked=lxcSwitchBlocked();
      channel.disabled=blocked;
      check.disabled=blocked||!!switchUnavailable||sameChannel()||!channel.value||retryCount()>=retryLimit;
      syncPicker();
    };
    const lxcStatus=(text,bad=false,action=gitHubAction)=>say(text,bad,'#up-lxc-status','',false,action);
    const renderChannelAvailability=(installedChanged=false)=>{
      renderedInstalledChannel=installedChannel();
      const options=Array.from(channel.options||[]);
      for(const option of options){
        if(!option.value)continue;
        const installed=option.value===renderedInstalledChannel;
        option.hidden=!installed&&option.value!=='nightly'&&!!availableLxcStages&&!availableLxcStages.has(option.value);
        option.disabled=installed||!!option.hidden;
        option.textContent=updateChannelName(option.value)+(installed?' — Installed':'');
      }
      if(installedChanged||channel.selectedOptions?.[0]?.disabled){
        channel.value='';
        view.lxcChannel=channel.value;
        lxcStatus('');
        showSwitchFailure();
      }
    };
    async function loadLxcChannels(){
      try{
        const stages=(await readReleaseCatalogue()).map(item=>item.stage);
        if(!currentUpdate())return;
        availableLxcStages=new Set(stages);
      }catch{
        // Keep the last verified options. Switch Now still verifies the build.
      }
      if(!currentUpdate())return;
      renderChannelAvailability();
      syncLxcSwitch();
    }
    const lxcRequest=(path,body)=>updateRequest('/api/v1/update/lxc/'+path,
      {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    let topOffer=null, topOfferTimer=null;
    clearLxcUpdate=()=>{
      lxcOfferGeneration++;
      clearTimeout(topOfferTimer);
      topOffer=null;
      topApply.hidden=true;
    };
    const matchesDisplayedLxcTarget=target=>{
      const shown=displayedTarget(d);
      return !freshCheckRequired&&d.check_status?.state==='available'&&!!shown
        &&shown.channel===target.channel&&shown.candidate===target.candidate
        &&shown.check_id===target.check_id&&d.settings?.update_channel===target.channel;
    };
    prepareLxcUpdate=async target=>{
      if(!target||!matchesDisplayedLxcTarget(target))return;
      const nightly=target.channel==='nightly';
      const release=nightly?null:/^v?\d+\.\d+\.\d+(?:-(alpha|beta|rc)\.\d+)?$/.exec(target.candidate);
      if(!nightly&&!release)return;
      const offerChannel=nightly?'nightly':release[1]||'stable';
      const generation=lxcOfferGeneration, started=Date.now();
      const result=await lxcRequest('check',nightly?{channel:offerChannel}:{channel:offerChannel,check_id:target.check_id});
      if(!currentUpdate()||generation!==lxcOfferGeneration||!matchesDisplayedLxcTarget(target))return;
      const matchesCandidate=nightly?result.revision===target.candidate:
        typeof result.tag==='string'&&result.tag.replace(/^v/,'')===String(target.candidate).replace(/^v/,'');
      if(!result.ok||result.channel!==offerChannel||!matchesCandidate||
          !validSha(result.revision)||!validPreviewGuard(result.receipt))return;
      const ttl=Number.isFinite(result.expires_in)&&result.expires_in>0?result.expires_in:300;
      const expiresAt=started+ttl*1000;
      if(expiresAt<=Date.now())return;
      topOffer={...result,expiresAt,checkedTarget:target};
      topApply.hidden=false;
      topOfferTimer=setTimeout(()=>{
        if(!currentUpdate())return;
        const focused=typeof document!=='undefined'&&document.activeElement===topApply;
        clearLxcUpdate();
        if(focused)$('#up-check').focus({preventScroll:true});
      },expiresAt-Date.now());
      return true;
    };
    channel.onchange=()=>{
      view.lxcChannel=channel.value;
      lxcStatus('');
      showSwitchFailure();
      syncLxcSwitch();
    };
    showSwitchFailure();
    syncLxcSwitch();
    check.onclick=async()=>{
      if(!currentUpdate()||!d.lxc_channel_switch||lxcSwitchBlocked()||sameChannel()||!channel.value||retryCount()>=retryLimit)return;
      const selected=channel.value;
      let checked, action;
      lxcCheckPending=true;
      check.disabled=channel.disabled=true;
      bindCheck();
      try{
        if(topCheckRun){
          lxcStatus('Waiting for Check Now to finish…');
          await topCheckRun;
          if(!currentUpdate())return;
          if(lxcSwitchBlocked(true)||channel.value!==selected){
            lxcStatus('The switch couldn’t start. Try Switch Now again.',true);
            return;
          }
        }
        clearLxcUpdate();
        action=beginGitHubAction();
        lxcStatus('Checking '+updateChannelName(selected)+'…');
        const started=Date.now();
        const result=await lxcRequest('check',{channel:selected});
        if(!currentUpdate()||channel.value!==selected)return;
        if(!result.ok||result.channel!==selected||!validSha(result.revision)
            ||!validPreviewGuard(result.receipt))throw Error(result.error||'Could not verify the checked build.');
        const ttl=Number.isFinite(result.expires_in)&&result.expires_in>0?result.expires_in:300;
        checked={...result,expiresAt:started+ttl*1000};
        lxcStatus('');
      }catch(error){
        if(currentUpdate()){
          if(error.code==='no_channel_build'){
            lxcStatus('');
            const unavailable=Array.from(channel.options||[]).find(option=>option.value===selected);
            if(unavailable){
              const wasVerified=availableLxcStages?.has(selected);
              unavailable.hidden=unavailable.disabled=true;
              if(wasVerified)lxcStatus(updateChannelName(selected)+' is no longer available. Choose another channel.');
              channel.value='';
              view.lxcChannel=channel.value;
              showSwitchFailure();
            }
          }else{
            failedSwitch(selected);
          }
        }
      }
      finally{
        lxcCheckPending=false;
        if(currentUpdate())bindCheck();
      }
      if(checked)await installLxc(checked,true);
    };
    const installLxc=async(target,switching)=>{
      if(!currentUpdate()||!d.lxc_channel_switch||!target||(switching?lxcSwitchBlocked():applyBlocked()))return;
      if(switching&&(channel.value!==target.channel||sameChannel()||channel.selectedOptions?.[0]?.disabled))return;
      if(!switching&&!matchesDisplayedLxcTarget(target.checkedTarget)){clearLxcUpdate();return;}
      if(Date.now()>=target.expiresAt){
        if(switching)failedSwitch(target.channel);
        else clearLxcUpdate();
        return;
      }
      const confirmed=await confirmLxcInstall(target,switching);
      if(!confirmed)return;
      const selectionChanged=switching?(sameChannel()||channel.value!==target.channel)
        :(target!==topOffer||!matchesDisplayedLxcTarget(target.checkedTarget));
      if(!currentUpdate()||(switching?lxcSwitchBlocked():applyBlocked())||selectionChanged){
        if(installDialog?.open)installDialog.close();
        return;
      }
      if(Date.now()>=target.expiresAt){
        if(installDialog?.open)installDialog.close();
        if(switching)failedSwitch(target.channel);
        else clearLxcUpdate();
        return;
      }
      applyPending=true;
      const ref=target.channel==='nightly'?'refs/heads/main':'refs/tags/'+target.tag;
      const record={channel:target.channel,revision:target.revision,ref,started:Date.now(),lxc:true,attempt:target.receipt};
      const showsProgress=startInstallVerification({...record,unacknowledged:record.started});
      clearLxcUpdate();
      lxcInstallSnapshot=d;
      lxcStatus('');
      renderSummary(d);
      check.disabled=channel.disabled=true;
      bindCheck();
      try{
        const result=await lxcRequest('apply',{receipt:target.receipt,channel:target.channel,
          tag:target.tag,revision:target.revision,confirm:true});
        if(!currentUpdate())return;
        if(!result.ok){
          const error=Error(result.error||'Could not start the LXC installer.');
          error.responseStatus=200;
          throw error;
        }
        if(switching){
          view.switchFailures.delete(target.channel);
          showSwitchFailure();
        }
        lxcStatus('');
        statusRetryRequired=true;
        if(showsProgress){
          saveInstallRecord(record);
          void finishInstallVerification(record);
        }else void poll();
      }catch(error){
        if(currentUpdate()){
          statusRetryRequired=true;
          if(showsProgress&&(!error.responseStatus||error.code==='launch_unconfirmed')){
            const uncertain={...record,unacknowledged:Date.now()};
            saveInstallRecord(uncertain);
            void finishInstallVerification(uncertain);
          }
          else if(switching&&error.responseStatus){
            saveInstallRecord(null);
            verifyingInstall=false;
            if(installDialog?.open)installDialog.close();
            if(error.code==='lxc_service_mismatch'){
              switchUnavailable=error.message;
              showSwitchFailure();
            }else failedSwitch(target.channel);
            void poll();
          }
          else if(showsProgress){
            saveInstallRecord(null);
            verifyingInstall=false;
            if(error.code==='lxc_service_mismatch')showInstallDialog('Update Failed',true,error.message);
            else showInstallDialog(error.message,true);
            void poll();
          }else{
            lxcStatus(error.responseStatus?error.message:'ROMarr stopped responding. Please wait a moment, then reload this page.',true);
            void poll();
          }
        }
      }finally{
        applyPending=false;
        if(currentUpdate()){
          check.disabled=channel.disabled=false;
          if(statusRetryRequired)renderSummary(d);
          bindCheck();
        }
      }
    };
    topApply.onclick=()=>installLxc(topOffer,false);
  }
  const channelSelect=$('#up-channel'), releaseButton=$('#up-releases'), releaseList=$('#up-release-list');
  const releaseBox=$('#up-release-box'), nightlyGuidance=$('#up-nightly-guidance');
  const releasePages=$('#up-release-pages'), releaseRange=$('#up-releases-range');
  const newerReleases=$('#up-releases-newer'), olderReleases=$('#up-releases-older');
  const releasesPerPage=5;
  const savedReleaseChannel=Array.from(channelSelect.options||[]).find(option=>option.value===view.releaseChannel);
  if(savedReleaseChannel){
    channelSelect.value=savedReleaseChannel.value;
    channelEdited=channelSelect.value!==(d.settings?.update_channel||'stable');
  }
  const restoreReleaseList=view.releaseChannel===channelSelect.value;
  let releaseRequest=0, pendingReleaseRequest=null;
  let releaseRows=(restoreReleaseList&&view.releaseRows)||[], releaseOffset=(restoreReleaseList&&view.releaseOffset)||0;
  const renderReleasePage=()=>{
    const visible=releaseRows.slice(releaseOffset,releaseOffset+releasesPerPage);
    const dates=releaseRows.map(release=>publicationBuildDate(release.published));
    const releasesByDate=new Map();
    for(const {label} of dates)releasesByDate.set(label,(releasesByDate.get(label)||0)+1);
    releaseBox.hidden=!visible.length;
    releaseList.innerHTML=visible.length?'<div class="update-plugin-table"><table role="table"><thead><tr>'
      +'<th scope="col">Version</th><th scope="col">Release Date</th><th scope="col">Channel</th>'
      +'<th scope="col">Details</th></tr></thead><tbody>'+visible.map((r,index)=>{
        const id='up-release-details-'+index;
        const date=dates[releaseOffset+index];
        const expanded=view.releaseDetails.has(r.tag);
        const clock=date.instant&&releasesByDate.get(date.label)>1
          ?' <span class="update-release-clock">'+esc(localClock.format(date.instant))+'</span>':'';
        return '<tr><td>'+esc(r.tag)+'</td><td data-label="Release Date">'+esc(date.label)+clock
          +'</td><td class="update-release-channel" data-label="Channel">'+esc(updateChannelName(r.stage))+'</td><td class="update-plugin-details-cell">'
          +updateDetailsButton('Details for '+r.tag,'aria-expanded="'+expanded+'" aria-controls="'+id+'"')
          +'</td></tr><tr id="'+id+'" class="update-expanded-row"'+(expanded?'':' hidden')+'><td colspan="4"><div class="update-plugin-details-box">'
          +'<dl class="update-plugin-details-list"><div><dt>Release notes</dt><dd>'
          +(r.highlights?.length?'<ul class="update-release-items">'+r.highlights.map(line=>'<li>'+esc(line)+'</li>').join('')+'</ul>'
            :'<p class="help">No release notes were published.</p>')
          +'<a href="'+esc(r.url)+'" target="_blank" rel="noopener noreferrer">View Full Release Notes</a>'
          +'</dd></div></dl></div></td></tr>';
      }).join('')+'</tbody></table></div>':'';
    Array.from(releaseList.querySelectorAll?.('button[aria-controls]')||[]).forEach((button,index)=>{
      button.onclick=()=>{
        const details=$('#'+button.getAttribute('aria-controls'));
        const tag=visible[index].tag;
        const expanded=details.hidden;
        if(expanded)view.releaseDetails.add(tag);
        else view.releaseDetails.delete(tag);
        details.hidden=!expanded;
        button.setAttribute('aria-expanded',String(expanded));
      };
    });
    releasePages.hidden=releaseRows.length<=releasesPerPage;
    releaseRange.textContent=releasePages.hidden?'':(releaseOffset+1)+'–'+(releaseOffset+visible.length)+' of '+releaseRows.length;
    newerReleases.disabled=releaseOffset===0;
    olderReleases.disabled=releaseOffset+releasesPerPage>=releaseRows.length;
  };
  const turnReleasePage=(button,other,step)=>{
    if(!currentUpdate()||button.disabled)return;
    releaseOffset+=step*releasesPerPage;
    view.releaseOffset=releaseOffset;
    renderReleasePage();
    if(button.disabled)other.focus();
  };
  newerReleases.onclick=()=>turnReleasePage(newerReleases,olderReleases,-1);
  olderReleases.onclick=()=>turnReleasePage(olderReleases,newerReleases,1);
  const releaseSay=(message,bad,action)=>say(message,bad,'#up-release-message','',false,action);
  const resetReleaseList=()=>{
    releaseRequest++;
    view.releaseChannel=channelSelect.value;
    view.releaseDetails.clear();
    view.releaseRows=releaseRows=[];
    view.releaseRowsStale=false;
    view.releaseOffset=releaseOffset=0;
    renderReleasePage();
    releaseSay('');
    syncReleaseControl();
    syncAdvancedActions();
  };
  let availableReleaseChannels=null;
  const syncReleasePicker=enhanceChannelPicker(channelSelect,'up-release',loadReleaseChannels);
  const syncReleaseControl=()=>{
    syncReleasePicker();
    const nightly=channelSelect.value==='nightly';
    releaseButton.hidden=nightly;
    releaseButton.disabled=nightly||!channelSelect.value||!!channelSelect.selectedOptions?.[0]?.disabled
      ||(availableReleaseChannels!==null&&!availableReleaseChannels.has(channelSelect.value))
      ||pendingReleaseRequest===releaseRequest;
    nightlyGuidance.hidden=!nightly;
    nightlyGuidance.textContent=d.lxc_channel_switch?'Select Nightly under Switch LXC Channel, then click Switch Now.'
      :(d.settings?.update_channel==='nightly'?'Click Check Now to look for a Nightly build.'
        :channelManaged()?'Install a Nightly build to follow that channel.':'Click Save and Check to look for a Nightly build.');
  };
  syncReleaseMode=()=>{
    const browsing=browseOnly();
    const managed=channelManaged();
    $('#up-release-installed').hidden=!managed;
    if(managed)$('#up-release-installed-channel').textContent=updateChannelName(d.settings.update_channel);
    if(browsing===browsingReleases)return;
    browsingReleases=browsing;
    const mode=releaseModeControls(browsing);
    $('#up-release-mode-heading').textContent=mode.heading;
    $('#up-release-mode-help').textContent=mode.help;
    $('#up-release-mode-label').hidden=!browsing;
    $('#up-channel-save').hidden=browsing;
    channelSelect.setAttribute('aria-label',mode.label);
    channelSelect.innerHTML=mode.options;
    channelSelect.value=browsing?'':(d.settings?.update_channel||'stable');
    availableReleaseChannels=null;
    channelEdited=false;
    submittedChannel=null;
    resetReleaseList();
  };
  syncReleaseControl();
  if(releaseRows.length)renderReleasePage();
  if(restoreReleaseList&&view.releaseRowsStale)releaseSay(savedReleaseMessage);
  const advanced=$('#up-advanced-card');
  async function loadReleaseChannels(){
    if(!currentUpdate())return;
    try{
      const items=await readReleaseCatalogue();
      if(!currentUpdate())return;
      if(browseOnly()){
        availableReleaseChannels=new Set(items.map(item=>item.stage));
      }else{
        const stages=['alpha','beta','rc','stable'];
        const mostStable=Math.max(-1,...items.map(item=>stages.indexOf(item.stage)));
        availableReleaseChannels=new Set(stages.slice(0,mostStable+1));
      }
    }catch{
      if(!currentUpdate()||!browseOnly())return;
      // A failed lookup stays quiet until Browse Releases is clicked.
      availableReleaseChannels??=new Set(['stable']);
    }
    if(browseOnly()){
      for(const option of channelSelect.options){
        if(!option.value)continue;
        option.hidden=option.disabled=!availableReleaseChannels.has(option.value);
      }
      if(channelSelect.selectedOptions?.[0]?.disabled){
        channelSelect.value='';
        resetReleaseList();
      }
    }
    syncReleaseControl();
    syncAdvancedActions();
  }
  bindAdvancedToggle('up',currentUpdate);
  channelSelect.onchange=()=>{
    submittedChannel=null;
    channelEdited=channelSelect.value!==(d.settings?.update_channel||'stable');
    $('#up-channel-saved').innerHTML='';
    advancedSay('');
    resetReleaseList();
  };
  releaseButton.onclick=async()=>{
    const channel=channelSelect.value;
    if(!currentUpdate()||!channel||channel==='nightly'||channelSelect.selectedOptions?.[0]?.disabled
        ||(availableReleaseChannels!==null&&!availableReleaseChannels.has(channel))
        ||pendingReleaseRequest===releaseRequest)return;
    const action=beginGitHubAction();
    const generation=++releaseRequest;
    releaseSay('');
    const isCurrent=()=>currentUpdate()&&generation===releaseRequest&&channel===channelSelect.value;
    pendingReleaseRequest=generation;
    syncReleaseControl();
    try{
      const result=await updateRequest('/api/v1/update/releases?channel='+encodeURIComponent(channel));
      if(!isCurrent())return;
      if(result.error)throw Error(result.error);
      view.releaseChannel=channel;
      view.releaseDetails.clear();
      view.releaseOffset=releaseOffset=0;
      view.releaseRows=releaseRows=result.items||[];
      view.releaseRowsStale=result.stale===true;
      renderReleasePage();
      if(view.releaseRowsStale){
        releaseSay(savedReleaseMessage);
      }else if(!releaseRows.length){
        releaseCatalogue=null;
        releaseCatalogueExpires=0;
        releaseSay(updateChannelName(channel)+' is no longer available.');
      }
    }catch(error){if(isCurrent())releaseSay(error.message,true,action);}
    finally{
      if(pendingReleaseRequest===generation)pendingReleaseRequest=null;
      if(isCurrent())syncReleaseControl();
    }
  };
  const prChoices=$('#up-pr-choices'), prBrowser=$('#up-pr-browser'),prHome=$('#up-pr-home');
  const prResult=$('#up-pr-result');
  const prPages=$('#up-pr-pages'),prNewer=$('#up-pr-newer'),prOlder=$('#up-pr-older'),prList=$('#up-pr-list');
  let inspection=0, pendingInspection=null, prRows=view.prRows||[], prOffset=view.prOffset||0, expandedPr=null;
  let prBrowseOpen=prRows.length>0, prBrowseRequest=0, prPagePending=false;
  let prNextPage=view.prNextPage??null;
  const inspectionSay=(message,bad,action)=>say(message,bad,'#up-pr-inspection-message','',false,action);
  const clearInspection=()=>{
    view.inspectedPr=null;
    inspection++;
    pendingInspection=null;
    prResult.replaceChildren();
    prHome.append?.(prResult);
    if(expandedPr){
      expandedPr.disabled=false;
      expandedPr.setAttribute('aria-expanded','false');
      const details=$('#'+expandedPr.getAttribute('aria-controls'));
      if(details)details.hidden=true;
    }
    expandedPr=null;
    inspectionSay('');
  };
  const renderPrPage=()=>{
    const visible=prRows.slice(prOffset,prOffset+releasesPerPage);
    prChoices.hidden=!visible.length;
    prChoices.innerHTML=visible.length?'<div class="update-plugin-table update-pr-table"><table role="table"><thead><tr>'
      +'<th scope="col">Pull Request</th><th scope="col">Details</th></tr></thead><tbody>'+visible.map(pr=>{
        const number=esc(String(pr.number)), id='up-pr-details-'+number;
        return '<tr><td>#'+number+' · '+esc(pr.title)+'</td><td class="update-plugin-details-cell">'
          +updateDetailsButton('Details for PR #'+String(pr.number),'data-pr-number="'+number+'" aria-expanded="false" aria-controls="'+id+'"')
          +'</td></tr><tr class="update-expanded-row" id="'+id+'" hidden><td colspan="2"><div class="update-plugin-details-box"></div></td></tr>';
      }).join('')+'</tbody></table></div>':'';
    syncPrPager();
  };
  const syncPrPager=()=>{
    prPages.hidden=prRows.length<=releasesPerPage&&!prNextPage;
    const range=(prOffset+1)+'–'+Math.min(prOffset+releasesPerPage,prRows.length);
    $('#up-pr-range').textContent=prPages.hidden?'':range+(prNextPage?'':' of '+prRows.length);
    prNewer.disabled=prPagePending||prOffset===0;
    prOlder.disabled=prPagePending||(!prNextPage&&prOffset+releasesPerPage>=prRows.length);
  };
  const prBrowseCurrent=generation=>currentUpdate()&&prBrowseOpen&&generation===prBrowseRequest;
  const loadPrRows=async(target,generation)=>{
    while(prNextPage&&prRows.length<target){
      const page=prNextPage;
      const result=await updateRequest('/api/v1/update/prs'+(page===1?'':'?page='+page));
      if(!prBrowseCurrent(generation))return false;
      if(result.error)throw Error(result.error);
      const seen=new Set(prRows.map(row=>row.number));
      for(const row of result.items||[]){
        if(seen.has(row.number))continue;
        seen.add(row.number);
        prRows.push(row);
      }
      view.prNextPage=prNextPage=result.next_page===page+1?result.next_page:null;
    }
    return true;
  };
  const turnPrPage=async(button,other,step)=>{
    if(!currentUpdate()||button.disabled)return;
    const hadFocus=typeof document!=='undefined'&&document.activeElement===button;
    const canRestoreFocus=()=>hadFocus&&(document.activeElement===button||document.activeElement===document.body);
    const restoreFocus=()=>(button.disabled?(other.disabled?prList:other):button).focus();
    const target=prOffset+step*releasesPerPage;
    if(step>0&&prNextPage&&target+releasesPerPage>prRows.length){
      const generation=prBrowseRequest, action=beginGitHubAction();
      prPagePending=true;
      syncPrPager();
      say('Loading pull requests…',false,'#up-pr-catalogue-message','info',false,action);
      try{
        if(!await loadPrRows(target+releasesPerPage,generation))return;
        say('',false,'#up-pr-catalogue-message','',false,action);
      }catch(error){
        if(prBrowseCurrent(generation))say(error.message,true,'#up-pr-catalogue-message','',false,action);
        return;
      }finally{
        if(prBrowseCurrent(generation)){
          prPagePending=false;
          syncPrPager();
          if(canRestoreFocus())restoreFocus();
        }
      }
    }
    if(target>=prRows.length)return;
    // Replacing the rows can move focus from a Details button to the body.
    const restoreAfterRender=canRestoreFocus();
    clearInspection();
    view.prOffset=prOffset=target;
    renderPrPage();
    if(restoreAfterRender&&canRestoreFocus())restoreFocus();
  };
  prNewer.onclick=()=>turnPrPage(prNewer,prOlder,-1);
  prOlder.onclick=()=>turnPrPage(prOlder,prNewer,1);
  if(prBrowseOpen){
    renderPrPage();
    prBrowser.hidden=false;
    prList.setAttribute?.('aria-expanded','true');
  }
  prList.onclick=async()=>{
    const action=beginGitHubAction(), generation=++prBrowseRequest;
    const catalogueSay=(message,bad)=>say(message,bad,'#up-pr-catalogue-message','',false,action);
    prBrowseOpen=!prBrowseOpen;
    prBrowser.hidden=true;
    prList.setAttribute?.('aria-expanded','false');
    view.prRows=prRows=[];
    view.prOffset=prOffset=0;
    view.prNextPage=prNextPage=prBrowseOpen?1:null;
    prPagePending=false;
    clearInspection();
    catalogueSay('');
    if(!prBrowseOpen)return;
    try{
      if(!await loadPrRows(releasesPerPage,generation))return;
      if(!prRows.length){
        prBrowseOpen=false;
        say('No open pull requests are available to review right now.',false,'#up-pr-catalogue-message','info');
        return;
      }
      renderPrPage();
      prBrowser.hidden=false;
      prList.setAttribute?.('aria-expanded','true');
    }catch(error){
      if(currentUpdate()&&generation===prBrowseRequest){
        prBrowseOpen=false;
        catalogueSay(error.message,true);
      }
    }
  };
  prChoices.onclick=e=>{
    const option=e.target.closest?.('button[data-pr-number]');
    if(!option||!prChoices.contains(option))return;
    if(expandedPr===option){clearInspection();return;}
    return inspectPr(Number(option.dataset.prNumber),option);
  };
  const previewPost=(path,payload,request)=>{
    const headers={'Content-Type':'application/json'};
    if(request?.id)headers['X-ROMarr-Preview-Request']=request.id;
    if(request?.guard)headers['X-ROMarr-Preview-Guard']=request.guard;
    return updateRequest('/api/v1/update/pr'+path,{method:'POST',headers,body:JSON.stringify(payload)});
  };
  const runPreview=async(button,request)=>{
    if(!currentUpdate()||actionPending()||!canInstall(d.install)||!validPreviewGuard(d.preview_request_guard))return false;
    if(request.id ? request!==unverifiedPreviewRequest||!canRetryPreview(d) : applyBlocked())return false;
    const action=beginGitHubAction();
    const restoreFocus=typeof document!=='undefined'&&document.activeElement===button;
    previewPending=true;
    previewRetryVerified=false;
    button.disabled=true;
    $('#up-channel-save').disabled=true;
    renderSummary(d);
    bindCheck();
    try{
      if(!request.id){
        const id=Array.from(globalThis.crypto.getRandomValues(new Uint8Array(16)),
          byte=>byte.toString(16).padStart(2,'0')).join('');
        request={...request,id,guard:d.preview_request_guard};
      }
      const result=await previewPost(request.path,request.payload,request);
      if(!currentUpdate())return false;
      if(result.ok===true){
        unverifiedPreviewRequest=null;
        startWorker(result,'#up-preview-message');
        return true;
      }
      await verifyWorkerStatus(5000);
      previewSay(result.message||result.error||'Preview action failed.',true,action);
      return false;
    }catch(error){
      if(currentUpdate()){
        const uncertain=request.id&&![400,401,403].includes(error.responseStatus);
        if(uncertain){
          unverifiedPreviewRequest=request;
          previewSay('Couldn’t confirm the preview action.',true);
        }else{
          previewSay(error.message,true,action);
        }
        await verifyWorkerStatus(5000);
      }
      return false;
    }
    finally{
      previewPending=false;
      if(currentUpdate()){
        const focused=restoreFocus?document.activeElement:null;
        renderSummary(d);
        bindCheck();
        if(restoreFocus&&(focused===document.body||focused===button)){
          const focusTarget=['#up-preview-retry','#up-check','#up-advanced-toggle']
            .map(selector=>$(selector)).find(action=>action&&!action.disabled);
          if(focusTarget&&focusTarget!==document.activeElement)focusTarget.focus({preventScroll:true});
        }
        if(pendingWorker||statusRetryRequired||workerStatusBlocks(d))void poll();
        flushPluginRefresh();
      }
    }
  };
  const inspectPr=async(number,button)=>{
    const action=beginGitHubAction();
    clearInspection();
    const inspected=inspection;
    if(!Number.isInteger(number)||number<1||number>999999){inspectionSay('Enter a valid PR number.',true);return;}
    const details=$('#'+button.getAttribute('aria-controls'));
    if(!details)return;
    expandedPr=button;
    button.disabled=true;
    pendingInspection=inspected;
    try{
      const pr=await previewPost('',{number});
      if(!currentUpdate()||inspected!==inspection)return;
      if(pr.error)throw Error(pr.error);
      view.inspectedPr={number};
      const checks=pr.checks||[];
      const checkLabel=pr.checks_passed?'All checks passed':pr.checks_state==='running'?'Checks are still running'
        :pr.checks_state==='failed'?'Some checks failed':'Couldn’t verify all checks';
      $('#up-pr-result').innerHTML='<div class="update-result-box update-pr-card"><div><h4><a href="'+esc(pr.url)+'" target="_blank" rel="noopener">'+esc(pr.title)+'</a></h4>'
        +'<p class="help">PR #'+esc(String(pr.number))+' · '+esc(pr.author)+(pr.draft?' · Draft':'')+'</p>'
        +(pr.highlights?.length?'<ul class="update-release-items">'+pr.highlights.map(line=>'<li>'+esc(line)+'</li>').join('')+'</ul>':'')
        +'<details class="update-pr-details"><summary>'+esc(checkLabel)+(checks.length?' ('+checks.length+')':'')+'</summary>'
        +'<p>Exact head: <code>'+esc(pr.head)+'</code><br>Base: <code>'+esc(pr.base)+'</code></p>'
        +(checks.length?'<ul class="update-pr-checks">'+checks.map(c=>'<li>'+esc(c.name)+': '+esc(c.conclusion||c.status)+'</li>').join('')+'</ul>':'<p class="help">No check runs reported.</p>')
        +'</details></div>'
        +(canInstall(d.install)&&pr.checks_passed&&!pr.draft&&!d.preview?'<div class="update-pr-install"><details><summary class="btn ghost">Preview PR</summary>'
          +'<div class="update-pr-confirmation"><p class="help">Revision <code>'+esc(pr.head)+'</code></p>'
          +'<label for="up-pr-ack">Type <code>APPLY PR #'+esc(String(pr.number))+'</code> to confirm.</label>'
          +'<div class="update-advanced-controls"><input id="up-pr-ack" autocomplete="off" style="width:12rem">'
          +'<button class="btn" id="up-pr-apply">Apply Preview</button></div></div></details></div>'
          :d.preview&&pr.checks_passed&&!pr.draft?'<p class="help">Restore the active preview before applying another PR.</p>':'')+'</div>';
      details.querySelector('.update-plugin-details-box').append(prResult);
      if($('#up-pr-apply'))$('#up-pr-apply').onclick=async event=>{
        if(!currentUpdate()||inspected!==inspection||event.target.disabled||applyBlocked()||!canInstall(d.install)||d.preview)return;
        const launched=await runPreview(event.target,{path:'/apply',inspection:inspected,
          payload:{number:pr.number,head:pr.head,base:pr.base,confirm:true,acknowledgement:$('#up-pr-ack').value}});
        if(launched&&currentUpdate()&&inspected===inspection)clearInspection();
      };
      syncAdvancedActions();
      button.setAttribute('aria-expanded','true');
      details.hidden=false;
    }catch(error){
      if(currentUpdate()&&inspected===inspection){
        expandedPr=null;
        inspectionSay(error.message==='PR #'+number+' is closed.'?error.message+' Choose another PR.':error.message,
          error.message!=='PR #'+number+' is closed.',action);
      }
    }
    finally{
      if(pendingInspection===inspected){
        pendingInspection=null;
        if(currentUpdate())button.disabled=false;
      }else if(currentUpdate()&&expandedPr!==button)button.disabled=false;
    }
  };
  let shownPreview;
  function renderPreview(){
    const preview=d.preview||null;
    if(shownPreview!==undefined&&preview?.backup_id===shownPreview?.backup_id&&preview?.head===shownPreview?.head)return;
    const identity=preview?[preview.backup_id,preview.head].join(':'):'';
    if(view.previewIdentity!==undefined&&view.previewIdentity!==identity){
      const reinspectionNeeded=pendingInspection===inspection||!!prResult.innerHTML;
      clearInspection();
      if(reinspectionNeeded)inspectionSay('The active preview changed. Inspect the PR again before continuing.');
    }
    view.previewIdentity=identity;
    shownPreview=preview;
    $('#up-active-preview').innerHTML=preview
      ?'<div class="panel-note"><b>Active preview: PR #'+esc(String(preview.number))+'</b> · '+esc(preview.head.slice(0,12))
       +'<p>Automatic ROMarr installation was turned off for this preview. After restoring, you can turn it back on in Settings → General. Restoring keeps your current settings.</p>'
       +'<button class="btn ghost" id="up-pr-restore"'+(applyBlocked()||!canInstall(d.install)||!validPreviewGuard(d.preview_request_guard)?' disabled':'')+'>Restore Previous Code</button>'
       +'<p class="help" id="up-pr-restore-help"'+(canInstall(d.install)?' hidden':'')+'>Restore the updater tools before trying again. '+upgradeGuide+'</p></div>'
      :'';
    const restore=$('#up-pr-restore');
    if(restore)restore.onclick=async e=>{
      if(!currentUpdate()||e.target.disabled||applyBlocked()||!canInstall(d.install)||!validPreviewGuard(d.preview_request_guard)
          ||d.preview?.backup_id!==preview.backup_id
          ||!confirm('Restore the previous code for PR #'+preview.number+'? Current settings are kept.'))return;
      await runPreview(e.currentTarget||e.target,{path:'/restore',previewNumber:preview.number,payload:{confirm:true,backup_id:preview.backup_id}});
    };
  }
  renderPreview();
  const savedPr=view.inspectedPr;
  const restoreInspection=()=>{
    if(!savedPr||!prBrowseOpen||inspection!==0)return;
    const button=prChoices.querySelector?.('button[data-pr-number="'+savedPr.number+'"]');
    if(button)void inspectPr(savedPr.number,button);
  };
  if(!advanced?.hidden)restoreInspection();
  else advanced?.addEventListener?.('updateadvancedshown',restoreInspection,{once:true});
  if(resumedInstall&&startInstallVerification(resumedInstall,resumedInstall.requestId?'Verifying':'Installing'))
    void finishInstallVerification(resumedInstall);
  if(typeof window!=='undefined'&&typeof window.setInterval==='function'){
    const timer=window.setInterval(()=>{
      if(!currentUpdate()){window.clearInterval(timer);return;}
      if(document.hidden||actionPending()||polling)return;
      const hasPluginStatus=pluginUpdatesSupported(d)
        &&(Object.keys(d.plugins||{}).length>0||d.plugin_catalogue_check_available);
      if(d.settings?.update_check===true||hasPluginStatus||waitingForCheck())
        void refresh(true,5000,!RENDER.update.deferredChannelCheck);
    },60000);
  }

};

RENDER.logs=async()=>{
  clearInterval(LOG_TIMER);
  $('#page').innerHTML=`<div class="card"><h3>Live log</h3>
    <p class="help">The process log, tailed live — the same lines journalctl
      or docker logs would show. Events (grabs, imports) stay under
      Activity &rarr; History.</p>
    <div class="row" style="margin-bottom:10px">
      <select id="lg-level">
        <option value="">Everything</option>
        <option value="INFO" selected>Info and up</option>
        <option value="WARNING">Warnings and up</option>
        <option value="ERROR">Errors only</option>
      </select>
      <label class="check" style="margin:0"><input type="checkbox" id="lg-follow"
        checked><span>Follow</span></label>
      <label class="check" style="margin:0"><input type="checkbox" id="lg-utc"
        ${window._logUtc?'checked':''}><span>UTC</span></label>
    </div>
    <pre id="lg-out" style="font:12px/1.6 ui-monospace,Menlo,monospace;
      color:var(--dim);white-space:pre-wrap;max-height:70vh;overflow:auto"></pre></div>`;
  let since=0;
  const paint=rows=>{
    if(!rows.length) return;
    const out=$('#lg-out'); if(!out) return;
    const useUtc=!!$('#lg-utc')?.checked;
    out.textContent+=rows.map(r=>
      `${fmtDateTime(r.at,true,useUtc)}  ${r.level.padEnd(7)} ${r.name}  ${r.message}`)
      .join('\n')+'\n';
    if($('#lg-follow')?.checked) out.scrollTop=out.scrollHeight;
  };
  const pull=async()=>{
    if(!$('#lg-out')){clearInterval(LOG_TIMER);return;}
    const level=$('#lg-level').value;
    const d=await j(`/api/v1/log/tail?since=${since}&level=${level}`).catch(()=>null);
    if(!d) return;
    paint(d.items||[]); since=d.latest||since;
  };
  $('#lg-level').onchange=()=>{since=0;$('#lg-out').textContent='';pull();};
  $('#lg-utc').onchange=()=>{window._logUtc=!!$('#lg-utc').checked;since=0;$('#lg-out').textContent='';pull();};
  await pull();
  LOG_TIMER=setInterval(pull,2000);
};

// --- Themes ----------------------------------------------------------------
/* The gallery, the importer, the editor and sharing. Every theme on this page
   came through the server's checker (romarr/ui_themes.py), and the head script
   checks each value again before painting it, so the page itself only has to
   escape what it prints. Sharing never depends on a file download, because
   the Android app cannot save one: the theme's text can always be copied, and
   the submission form opens with that text already filled in. */
const THEMES_GUIDE='https://github.com/BlizzHacker/romarr/blob/main/docs/THEMES.md';
const THEMES_SUBMIT='https://github.com/BlizzHacker/romarr/issues/new?template=theme_submission.yml';
const THEME_ED={draft:null,meta:null,timer:null,seq:0,filter:'all',ok:false};
const themeHex=v=>/^#[0-9a-f]{6}$/i.test(String(v||''))?String(v).toLowerCase():'#888888';
const THEME_FIELDS=['font','style','texture'];
// The first word of each list is the default a theme gets by leaving it out.
function themeChoice(field){
  const list=THEME_ED.meta?.choices?.[field]||[];
  return list;
}
function themeDefault(field){return (themeChoice(field)[0]||{}).id||'';}
function themeWord(t,field){
  const v=t[field];
  return themeChoice(field).some(c=>c.id===v)?v:themeDefault(field);
}
function themePreviewHtml(t){
  const c=t.colors||{};
  const vars=['bg','surface','surface-2','rail','rail-2','line','fg','fg-2','dim','accent','ok','bad','info']
    .map(k=>'--tp-'+k+':'+themeHex(c[k])).join(';');
  const words=THEME_FIELDS.map(f=>' data-'+f+'="'+esc(themeWord(t,f))+'"').join('');
  return '<div class="theme-prev" style="'+vars+'"'+words+' aria-hidden="true">'
    +'<div class="tp-rail"><i></i><i class="on"></i><i></i><i></i></div>'
    +'<div class="tp-main"><div class="tp-card"><span class="tp-aa">Aa</span><span></span><span class="short"></span>'
    +'<div class="tp-row"><em></em><u class="ok"></u><u class="bad"></u></div></div></div></div>';
}
function themeTags(t){
  const base={dark:'Dark',light:'Light',sepia:'Warm'}[t.base]||t.base;
  const tags=[base];
  THEME_FIELDS.forEach(f=>{
    const v=themeWord(t,f);
    if(v!==themeDefault(f)){
      const label=(themeChoice(f).find(c=>c.id===v)||{}).label||v;
      tags.push(label);
    }
  });
  return '<div class="theme-tags">'+tags.map(x=>'<span>'+esc(x)+'</span>').join('')+'</div>';
}
// The canonical file: the same key order the server writes, and the three
// optional words only when they are not the default, so a colours-only theme
// still opens in ROMarr releases older than those words.
function themeFile(t){
  const out={romarr_theme:1,id:t.id,name:t.name};
  if(t.author) out.author=t.author;
  if(t.description) out.description=t.description;
  out.base=t.base; out.radius=t.radius||'default';
  THEME_FIELDS.forEach(f=>{
    const v=themeWord(t,f);
    if(v&&v!==themeDefault(f)) out[f]=v;
  });
  out.colors={};
  (THEME_ED.meta?.tokens||[]).forEach(x=>{out.colors[x.id]=themeHex((t.colors||{})[x.id]);});
  return out;
}
function themeText(t){return JSON.stringify(themeFile(t),null,2)+'\n';}
function themeDownload(t){
  const blob=new Blob([themeText(t)],{type:'application/json'});
  const a=document.createElement('a');
  a.href=URL.createObjectURL(blob); a.download=(t.id||'theme')+'.json';
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(()=>URL.revokeObjectURL(a.href),2000);
}
// The submission form, opened with the theme already pasted in. GitHub fills
// an issue form's field from the query parameter named after its id.
function themeSubmitUrl(t){
  const url=THEMES_SUBMIT+'&title='+encodeURIComponent('Theme: '+t.name)
    +'&theme='+encodeURIComponent(themeText(t));
  return url.length<=7500?url:THEMES_SUBMIT;
}
// Clipboard first; on plain-http installs and in webviews without it, select
// the text and fall back to the older copy command; failing both, the text is
// selected and the person is told to copy it.
async function themeCopy(text,box){
  try{
    if(navigator.clipboard&&window.isSecureContext){await navigator.clipboard.writeText(text);toast('Copied');return true;}
  }catch(e){}
  if(box){box.focus();box.select();}
  try{if(document.execCommand&&document.execCommand('copy')){toast('Copied');return true;}}catch(e){}
  toast('Select the text and copy it');
  return false;
}
async function themePost(body){
  const r=await fetch('/api/v1/themes',{method:'POST',
    headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const data=await r.json().catch(()=>({}));
  return {ok:r.ok,data};
}
function themeReadability(data){
  return (Array.isArray(data.problems)?data.problems:[]).some(p=>/ to stay readable/.test(String(p)));
}
function themeProblems(data){
  const list=Array.isArray(data.problems)&&data.problems.length?data.problems:[data.error||'That theme did not validate'];
  return '<ul class="theme-problems">'+list.map(p=>'<li>'+esc(p)+'</li>').join('')+'</ul>';
}
function themeApply(t){
  if(t.plain) ROMTHEME.set(t.base,t.colors.accent);
  else if(!ROMTHEME.setPack(t)){ toast('That theme could not be applied'); return; }
  toast('Theme: '+t.name);
  RENDER.themes();
}
function themeSlug(name){
  const s=String(name||'').toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-+|-+$/g,'').slice(0,40);
  return s.length>=2?s:'my-theme';
}
function themeShare(t){
  const box=$('#t-share'); if(!box) return;
  box.hidden=false;
  box.innerHTML='<h3>Share '+esc(t.name)+'</h3>'
    +'<ol class="theme-steps"><li>Press <b>Submit to the gallery</b>. A form on GitHub opens with this theme already filled in.</li>'
    +'<li>Add a screenshot if you like, tick the two boxes and send it. A check replies on the form within a minute or two.</li>'
    +'<li>Or copy the text below and send it to a friend: they paste it under <b>Import a theme</b>.</li></ol>'
    +'<textarea id="t-share-text" rows="8" readonly aria-label="Theme text">'+esc(themeText(t))+'</textarea>'
    +'<div class="row" style="margin-top:8px">'
    +'<a class="btn" id="t-share-submit" href="'+esc(themeSubmitUrl(t))+'" target="_blank" rel="noopener noreferrer">Submit to the gallery</a>'
    +'<button class="btn ghost" id="t-share-copy">Copy</button>'
    +'<button class="btn ghost" id="t-share-down">Download</button>'
    +'<button class="btn ghost" id="t-share-close">Close</button></div>';
  $('#t-share-copy').onclick=()=>themeCopy(themeText(t),$('#t-share-text'));
  $('#t-share-down').onclick=()=>themeDownload(t);
  $('#t-share-close').onclick=()=>{box.hidden=true;box.innerHTML='';};
  box.scrollIntoView({behavior:'smooth'});
}
function themeMatches(t,filter){
  if(filter==='dark') return t.base==='dark';
  if(filter==='light') return t.base!=='dark';
  if(filter==='yours') return t.source==='custom';
  return true;
}
RENDER.themes=async()=>{
  const version=pageVersion;
  if(typeof ROMTHEME!=='undefined'&&ROMTHEME.endPreview) ROMTHEME.endPreview();
  const d=await j('/api/v1/themes').catch(()=>null);
  if(activePage!=='themes'||pageVersion!==version) return;
  if(!d||!Array.isArray(d.builtin)){
    $('#page').innerHTML='<div class="card"><h3>Themes</h3><p class="help">Could not load the themes. Try again in a moment.</p></div>';
    return;
  }
  THEME_ED.meta=d;
  const active=ROMTHEME.pack();
  const activeId=active?active.id:ROMTHEME.mode();
  const all=[...d.builtin,...d.custom];
  if(THEME_ED.filter==='yours'&&!d.custom.length) THEME_ED.filter='all';
  const filter=THEME_ED.filter;
  const card=(t,i)=>{
    if(!themeMatches(t,filter)) return '';
    const on=t.id===activeId&&(!!active===!t.plain);
    return '<div class="pcard theme-card'+(on?' on':'')+'">'
      +themePreviewHtml(t)
      +'<h4>'+esc(t.name)+(on?' <span class="pill imported">Active</span>':'')
      +(t.source==='custom'?' <span class="pill">Yours</span>':'')+'</h4>'
      +(t.author?'<div class="by">by '+esc(t.author)+'</div>':'')
      +(t.description?'<div class="desc">'+esc(t.description)+'</div>':'')
      +themeTags(t)
      +'<div class="meta">'
      +'<button class="mini accent" data-tapply="'+i+'"'+(on?' disabled':'')+'>'+(on?'Applied':'Apply')+'</button>'
      +'<button class="mini" data-tedit="'+i+'">'+(t.source==='custom'?'Edit':'Edit a copy')+'</button>'
      +'<button class="mini" data-tshare="'+i+'">Share</button>'
      +(t.source==='custom'?'<button class="mini" data-tdel="'+i+'">Delete</button>':'')
      +'</div></div>';
  };
  const chip=(id,label)=>'<button class="mini" data-tfilter="'+id+'" aria-pressed="'+(filter===id)+'">'+label+'</button>';
  $('#page').innerHTML='<div class="card"><h3>Themes</h3>'
    +'<p class="help">Pick how ROMarr looks in this browser. A theme changes colours, and can add a font, '
    +'a look (bevelled, glass or neon) and a background texture, so it can never break a page or run code. '
    +'Dark, Light and Warm in the sidebar are themes too, and an accent you pick there sits on top of any theme.</p>'
    +'<div class="row" style="margin:0 0 12px"><button class="btn" id="t-new">New theme</button>'
    +'<button class="btn ghost" id="t-import-open">Import a theme</button></div>'
    +'<div class="theme-filter" role="group" aria-label="Show">'+chip('all','All')+chip('dark','Dark')+chip('light','Light')
    +(d.custom.length?chip('yours','Yours'):'')+'</div>'
    +'<div class="pgrid theme-grid">'+all.map(card).join('')+'</div></div>'
    +'<div class="card" id="t-import" hidden><h3>Import a theme</h3>'
    +'<p class="help">Choose a theme file someone shared, or paste its text. ROMarr checks it before '
    +'saving: colours and a few fixed words only, and text that stays readable.</p>'
    +'<div class="row"><input type="file" id="t-file" accept=".json,application/json,text/plain" aria-label="Theme file"></div>'
    +'<textarea id="t-paste" rows="6" placeholder="{ &quot;romarr_theme&quot;: 1, … }" aria-label="Theme text" style="width:100%;margin-top:8px;font-family:monospace"></textarea>'
    +'<div id="t-import-msg"></div>'
    +'<div class="row" style="margin-top:8px"><button class="btn" id="t-import-save">Add to my themes</button>'
    +'<button class="btn ghost" id="t-import-fix" hidden>Fix readability and add</button></div></div>'
    +'<div class="card" id="t-editor" hidden></div>'
    +'<div class="card theme-share" id="t-share" hidden></div>'
    +'<div class="card"><h3>Share a theme</h3>'
    +'<p class="help">Made something good? Press <b>Share</b> on it, then <b>Submit to the gallery</b>: the form opens '
    +'with your theme already filled in, and a check replies to say whether it is ready. You can also paste a theme file into the '
    +'<a href="'+THEMES_SUBMIT+'" target="_blank" rel="noopener noreferrer">empty submission form</a>, or add the file to '
    +'<code>romarr/themes</code> in a pull request. The '
    +'<a href="'+THEMES_GUIDE+'" target="_blank" rel="noopener noreferrer">theme guide</a> '
    +'explains every field. Accepted themes ship to every ROMarr install.</p></div>';
  const page=$('#page');
  page.querySelectorAll('[data-tfilter]').forEach(b=>b.onclick=()=>{THEME_ED.filter=b.dataset.tfilter;RENDER.themes();});
  page.querySelectorAll('[data-tapply]').forEach(b=>b.onclick=()=>themeApply(all[+b.dataset.tapply]));
  page.querySelectorAll('[data-tshare]').forEach(b=>b.onclick=()=>themeShare(all[+b.dataset.tshare]));
  page.querySelectorAll('[data-tedit]').forEach(b=>b.onclick=()=>{
    const t=all[+b.dataset.tedit];
    if(t.source==='custom') themeEditor(JSON.parse(JSON.stringify(t)),true);
    else themeEditor(Object.assign(JSON.parse(JSON.stringify(t)),{
      id:themeSlug('my-'+t.id),name:('My '+t.name).slice(0,40),author:'',description:''}),false);
  });
  page.querySelectorAll('[data-tdel]').forEach(b=>b.onclick=async()=>{
    const t=all[+b.dataset.tdel];
    if(!confirm('Delete the theme "'+t.name+'"?')) return;
    const r=await themePost({id:t.id,delete:true});
    if(!r.ok){toast(r.data.error||'Could not delete the theme');return;}
    if(active&&active.id===t.id) ROMTHEME.setPack(null);
    toast('Deleted '+t.name);
    RENDER.themes();
  });
  $('#t-new').onclick=()=>{
    const base=active||all.find(t=>t.id===ROMTHEME.mode())||d.builtin[0];
    const draft={id:'my-theme',name:'My theme',author:'',description:'',
      base:base.base,radius:base.radius||'default',
      colors:Object.assign({},base.colors,{accent:ROMTHEME.accent()})};
    THEME_FIELDS.forEach(f=>{draft[f]=themeWord(base,f);});
    themeEditor(draft,false);
  };
  $('#t-import-open').onclick=()=>{const box=$('#t-import');box.hidden=false;box.scrollIntoView({behavior:'smooth'});};
  $('#t-file').onchange=async()=>{
    const f=$('#t-file').files[0]; if(!f) return;
    if(f.size>8192){$('#t-import-msg').innerHTML=themeProblems({error:'A theme file is at most 8 KB'});return;}
    $('#t-paste').value=await f.text();
  };
  const importTheme=async fix=>{
    let theme;
    try{theme=JSON.parse($('#t-paste').value);}catch(e){
      $('#t-import-msg').innerHTML=themeProblems({error:'That is not valid theme text (JSON). Paste the whole theme, from { to }.'});return;}
    if(fix){
      const f=await themePost({theme,fix:true});
      if(!f.ok){$('#t-import-msg').innerHTML=themeProblems(f.data);return;}
      theme=f.data.theme;
    }
    const r=await themePost({theme});
    if(!r.ok){
      $('#t-import-msg').innerHTML=themeProblems(r.data);
      $('#t-import-fix').hidden=!themeReadability(r.data);
      return;
    }
    toast('Added '+r.data.saved.name);
    RENDER.themes();
  };
  $('#t-import-save').onclick=()=>importTheme(false);
  $('#t-import-fix').onclick=()=>importTheme(true);
};
function themeEditor(draft,existing){
  const meta=THEME_ED.meta; if(!meta) return;
  THEME_ED.draft=draft; THEME_ED.ok=false;
  const box=$('#t-editor'); if(!box) return;
  box.hidden=false;
  const opt=(list,sel,label)=>list.map(v=>'<option value="'+esc(v)+'"'+(v===sel?' selected':'')+'>'+esc(label?label(v):v)+'</option>').join('');
  const words=f=>themeChoice(f).map(c=>'<option value="'+esc(c.id)+'"'+(c.id===themeWord(draft,f)?' selected':'')+'>'+esc(c.label)+'</option>').join('');
  const baseLabel=v=>({dark:'Dark',light:'Light',sepia:'Warm'}[v]||v);
  box.innerHTML='<h3>'+(existing?'Edit theme':'New theme')+'</h3>'
    +'<p class="help">The whole page previews your changes as you make them. Nothing is kept until you save. '
    +'If some text gets hard to read, ROMarr says which colour and offers to fix it.</p>'
    +'<div class="theme-ed-meta">'
    +'<label>Name<input id="te-name" maxlength="40" value="'+esc(draft.name)+'"></label>'
    +'<label>ID<input id="te-id" maxlength="40" value="'+esc(draft.id)+'"'+(existing?' readonly':'')+'></label>'
    +'<label>Author<input id="te-author" maxlength="40" value="'+esc(draft.author||'')+'"></label>'
    +'<label>Base<select id="te-base">'+opt(meta.bases,draft.base,baseLabel)+'</select></label>'
    +'<label>Corners<select id="te-radius">'+opt(meta.radii,draft.radius||'default',v=>v[0].toUpperCase()+v.slice(1))+'</select></label>'
    +'<label>Font<select id="te-font" data-word="font">'+words('font')+'</select></label>'
    +'<label>Look<select id="te-style" data-word="style">'+words('style')+'</select></label>'
    +'<label>Texture<select id="te-texture" data-word="texture">'+words('texture')+'</select></label>'
    +'<label class="wide">Description<input id="te-desc" maxlength="160" value="'+esc(draft.description||'')+'"></label>'
    +'</div><div class="theme-ed-colours">'
    +meta.tokens.map(t=>'<label class="theme-ed-col"><input type="color" data-tok="'+esc(t.id)+'" value="'+themeHex(draft.colors[t.id])+'">'
      +'<span>'+esc(t.label)+'<small>'+esc(t.id)+'</small></span></label>').join('')
    +'</div><div id="te-msg"></div>'
    +'<div class="row" style="margin-top:10px"><button class="btn" id="te-save">Save theme</button>'
    +'<button class="btn ghost" id="te-fix" hidden>Fix readability</button>'
    +'<button class="btn ghost" id="te-share" disabled title="Share is ready once the theme passes the check">Share</button>'
    +'<button class="btn ghost" id="te-cancel">Cancel</button></div>';
  const read=()=>{
    const out={romarr_theme:1,id:$('#te-id').value.trim(),name:$('#te-name').value.trim(),
      author:$('#te-author').value.trim(),description:$('#te-desc').value.trim(),
      base:$('#te-base').value,radius:$('#te-radius').value,colors:{}};
    box.querySelectorAll('[data-word]').forEach(s=>{
      if(s.value!==themeDefault(s.dataset.word)) out[s.dataset.word]=s.value;});
    box.querySelectorAll('[data-tok]').forEach(i=>{out.colors[i.dataset.tok]=i.value.toLowerCase();});
    if(!out.author) delete out.author;
    if(!out.description) delete out.description;
    return out;
  };
  const check=()=>{
    const t=read(); THEME_ED.draft=t; THEME_ED.ok=false;
    $('#te-share').disabled=true;
    ROMTHEME.preview(t);
    clearTimeout(THEME_ED.timer);
    const seq=++THEME_ED.seq;
    THEME_ED.timer=setTimeout(async()=>{
      const r=await themePost({theme:t,check:true}).catch(()=>null);
      if(!r||seq!==THEME_ED.seq||activePage!=='themes') return;
      const msg=$('#te-msg'); if(!msg) return;
      THEME_ED.ok=r.ok;
      msg.innerHTML=r.ok?'<p class="okt">Readable everywhere it needs to be.</p>':themeProblems(r.data);
      const fix=$('#te-fix'); if(fix) fix.hidden=r.ok||!themeReadability(r.data);
      const share=$('#te-share'); if(share) share.disabled=!r.ok;
    },350);
  };
  if(!existing) $('#te-name').oninput=()=>{$('#te-id').value=themeSlug($('#te-name').value);check();};
  box.querySelectorAll('input,select').forEach(el=>{
    if(el.id==='te-name'&&!existing) return;
    el.addEventListener(el.type==='color'?'input':'change',check);
  });
  $('#te-cancel').onclick=()=>{ROMTHEME.endPreview();box.hidden=true;box.innerHTML='';};
  $('#te-share').onclick=()=>{if(THEME_ED.ok) themeShare(read());};
  $('#te-fix').onclick=async()=>{
    const r=await themePost({theme:read(),fix:true});
    if(!r.ok){$('#te-msg').innerHTML=themeProblems(r.data);return;}
    const fixed=r.data.theme.colors||{};
    box.querySelectorAll('[data-tok]').forEach(i=>{if(fixed[i.dataset.tok]) i.value=fixed[i.dataset.tok];});
    const names=(r.data.changed||[]).map(k=>(meta.tokens.find(x=>x.id===k)||{}).label||k);
    toast(names.length?'Adjusted '+names.join(', '):'Nothing needed fixing');
    check();
  };
  $('#te-save').onclick=async()=>{
    const t=read();
    const r=await themePost({theme:t});
    if(!r.ok){$('#te-msg').innerHTML=themeProblems(r.data);return;}
    ROMTHEME.setPack(r.data.saved);
    toast('Saved and applied '+r.data.saved.name);
    RENDER.themes();
  };
  check();
  box.scrollIntoView({behavior:'smooth'});
}

/* ---------------- theme control ---------------- */
/* The mode and the accent are already applied by the head script -- all that
   is left here is wiring the buttons and keeping them showing the truth. */
function paintTheme(){
  const mode=ROMTHEME.mode(), accent=ROMTHEME.accent().toLowerCase();
  // With a theme on, the mode buttons show nothing pressed and the rail names
  // the theme instead: pressing a mode is how you leave it.
  const pack=typeof ROMTHEME.pack==='function'?ROMTHEME.pack():null;
  const named=$('#theme-pack-name');
  if(named){named.textContent=pack?pack.name:'';named.hidden=!pack;}
  document.querySelectorAll('[data-theme-set]').forEach(b=>{
    const active=!pack&&b.dataset.themeSet===mode;
    b.classList.toggle('on',active);
    b.setAttribute('aria-pressed',String(active));
  });
  let preset=false;
  document.querySelectorAll('[data-accent]').forEach(b=>{
    const active=b.dataset.accent.toLowerCase()===accent;
    preset=preset||active;
    b.classList.toggle('on',active);
    b.setAttribute('aria-pressed',String(active));
  });
  const custom=$('.sw.pick'); if(custom) custom.classList.toggle('on',!preset);
  const pick=$('#accent-pick'); if(pick) pick.value=accent;
  const fav=document.querySelector('link[rel="icon"]');
  if(fav&&accent){
    const svg=document.querySelector('#brand .brand-icon');
    if(svg){
      const raw=svg.outerHTML.replace(/var\\(--accent[^)]*\\)/g,accent);
      fav.href='data:image/svg+xml;utf8,'+encodeURIComponent(raw);
    }
  }
}
function bindTheme(){
  document.documentElement.addEventListener('themechange',paintTheme);
  document.querySelectorAll('[data-theme-set]').forEach(b=>b.onclick=()=>
    ROMTHEME.set(b.dataset.themeSet,null));
  document.querySelectorAll('[data-accent]').forEach(b=>b.onclick=()=>
    ROMTHEME.set(null,b.dataset.accent));
  const pick=$('#accent-pick');
  // `input` rather than `change`: the OS colour picker is a live preview, and
  // waiting for it to be dismissed makes the whole control feel broken.
  if(pick) pick.oninput=()=>ROMTHEME.set(null,pick.value);
  paintTheme();
}

/* ---------------- boot ---------------- */
async function refreshCounts(){
  const s=await j('/api/v1/system/counts').catch(()=>({}));
  document.querySelectorAll('[data-ct]').forEach(b=>{
    const v=s[b.dataset.ct];
    // null means "not counted yet" -- a dash is honest where 0 would claim
    // the library is empty.
    b.textContent = v == null ? (b.dataset.ct === 'games' ? '—' : '') : (v || '');
    b.style.display = (v == null && b.dataset.ct !== 'games') ? 'none' : '';
    // The games badge is a sum of two unlike things on any library that
    // catalogues entries it does not hold. It stays a sum -- a badge that
    // renumbered itself would read as data loss -- but it no longer keeps
    // that to itself.
    if(b.dataset.ct === 'games' && s.games_catalogued)
      b.title = `${s.games_on_disk} on disk here · `
              + `${s.games_catalogued} catalogued elsewhere`;
  });
}
(async()=>{
  sidebarBindNav();
  bindTheme();
  let searchTimer=null;
  $('#search').oninput=()=>{const p=location.hash.slice(1)||'library';
    if(p!=='library') return;
    // Debounced: the search is server-side now, and a request per
    // keystroke over 166k rows is rude to everyone involved.
    LIB.offset=0; LIB.limit=120;
    clearTimeout(searchTimer);
    searchTimer=setTimeout(()=>RENDER.library(),250);};
  let setupState;
  [PLATFORMS,SETTINGS,setupState]=await Promise.all([
    j('/api/platforms').catch(()=>[]), j('/api/v1/config').catch(()=>({})),
    j('/api/v1/setup/status').catch(()=>({}))]);
  PLATFORMS.sort((a,b)=>a.name.localeCompare(b.name,undefined,{sensitivity:'base',numeric:true}));
  await loadI18n();
  go(location.hash.slice(1)||(setupState.suggested?'setup':'library'));
  refreshCounts(); setInterval(refreshCounts,15000);
})();
"""


BRAND_ICON_PATHS = (
    '<path d="M40 12C40 6.5 44.5 2 50 2H102C108.6 2 114 7.4 114 14V58.5'
    'C119.8 64.2 123 72.1 123 80.5C123 97.9 108.9 112 91.5 112C84.8 112 '
    '78.5 109.9 73.4 106.3L63.8 114.2C60.1 117.2 54.6 116.8 51.3 113.3'
    'C48.1 109.8 48.2 104.3 51.6 101L56.2 96.6H29V102C29 105.3 26.3 108 '
    '23 108H19C15.7 108 13 105.3 13 102V89.2L4.2 83.2C1.6 81.4 0 78.4 0 '
    '75.2V36C0 29.9 4.5 24.8 10.4 24C12.2 18.8 17.1 15 23 15H26.4C29.1 '
    '10.3 34.1 7 40 7V12Z" fill="#0E141D" stroke="#2B3D54" stroke-width="2.5"/>'
    '<rect x="8" y="31" width="14" height="44" rx="5" fill="#E5E9F0"/>'
    '<rect x="13" y="37" width="8" height="38" rx="3" fill="#3B5270"/>'
    '<rect x="19" y="22" width="15" height="53" rx="6" fill="#E5E9F0"/>'
    '<rect x="25" y="29" width="9" height="46" rx="3" fill="#3B5270"/>'
    '<rect x="31" y="15" width="16" height="60" rx="6" fill="#E5E9F0"/>'
    '<rect x="37" y="23" width="10" height="52" rx="3" fill="#3B5270"/>'
    '<rect x="44" y="8" width="62" height="68" rx="9" fill="var(--accent, #75adff)"/>'
    '<rect x="42" y="25" width="8" height="4.5" rx="2.2" fill="#0E141D"/>'
    '<rect x="42" y="34" width="8" height="4.5" rx="2.2" fill="#0E141D"/>'
    '<rect x="42" y="43" width="8" height="4.5" rx="2.2" fill="#0E141D"/>'
    '<rect x="100" y="25" width="8" height="4.5" rx="2.2" fill="#0E141D"/>'
    '<rect x="100" y="34" width="8" height="4.5" rx="2.2" fill="#0E141D"/>'
    '<rect x="100" y="43" width="8" height="4.5" rx="2.2" fill="#0E141D"/>'
    '<path d="M53 75V62C53 59.8 54.8 58 57 58H78" stroke="#0E141D" '
    'stroke-width="3.2" stroke-linecap="round"/>'
    '<rect x="54" y="17" width="42" height="36" rx="6" fill="#0E141D"/>'
    '<path d="M66 23H69V26H66V23ZM81 23H84V26H81V23ZM69 26H72V29H69V26Z'
    'M78 26H81V29H78V26ZM66 29H84V32H66V29ZM63 32H69V35H63V32ZM72 32H78'
    'V35H72V32ZM81 32H87V35H81V32ZM60 35H90V41H60V35ZM60 41H63V47H60V41Z'
    'M66 41H84V44H66V41ZM87 41H90V47H87V41ZM66 44H69V47H66V44ZM81 44H84'
    'V47H81V44ZM69 47H74V50H69V47ZM76 47H81V50H76V47Z" fill="#F8FAFC"/>'
    '<path d="M8 71L23 81H68L64 89H25V101H18V85L8 78V71Z" fill="#E5E9F0"/>'
    '<circle cx="91" cy="79" r="24" fill="#0E141D" stroke="#2B3D54" stroke-width="2"/>'
    '<path d="M74 94L57 109" stroke="#0E141D" stroke-width="15" stroke-linecap="round"/>'
    '<path d="M74 94L58 108" stroke="#E5E9F0" stroke-width="9" stroke-linecap="round"/>'
    '<circle cx="91" cy="79" r="19.5" fill="#0E141D" stroke="#E5E9F0" stroke-width="5.5"/>'
    '<path d="M81.5 79.5L88 86L101 72" stroke="var(--accent, #75adff)" '
    'stroke-width="5.5" stroke-linecap="round" stroke-linejoin="round"/>'
)

BRAND_ICON_SVG = (
    '<svg class="brand-icon" xmlns="http://www.w3.org/2000/svg" '
    f'viewBox="0 0 128 116" fill="none" aria-hidden="true">{BRAND_ICON_PATHS}</svg>'
)

FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 116" '
    'fill="none" data-legacy-accent="#f0a92c">'
    + BRAND_ICON_PATHS.replace("var(--accent, #75adff)", "#75adff")
    + '</svg>'
)

FAVICON_LINK = '<link rel="icon" type="image/svg+xml" href="/favicon.svg">'


def favicon_svg() -> str:
    """Retro cartridge SVG favicon served at /favicon.svg and /favicon.ico (#112)."""
    return FAVICON_SVG



def web_manifest() -> str:
    """Return constant install metadata; no user or server settings are exposed."""
    return json.dumps({"id": "/", "name": "ROMarr", "short_name": "ROMarr",
                       "description": "Manage your ROMarr server. Requires a connection to your server.",
                       "start_url": "/", "scope": "/", "display": "standalone",
                       "background_color": "#12141a", "theme_color": "#12141a",
                       "icons": [{"src": f"/app-icon-{size}.png", "sizes": f"{size}x{size}",
                                  "type": "image/png", "purpose": "any"} for size in (192, 512)]})


def service_worker() -> str:
    """Install support only: never intercept requests or persist authenticated data."""
    return "self.addEventListener('install', () => self.skipWaiting());\nself.addEventListener('activate', event => event.waitUntil(self.clients.claim()));\n"


@lru_cache(maxsize=2)
def app_icon(size: int) -> bytes:
    """Draw the cartridge brand as a PNG using the standard library."""
    if size not in (192, 512):
        raise ValueError("Unsupported app icon size")
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            px, py = x * 64 // size, y * 64 // size
            cartridge = 12 <= px < 52 and 8 <= py < 56
            label = 18 <= px < 46 and 28 <= py < 44
            contact = 50 <= py < 56 and any(a <= px < a + 4 for a in (20, 28, 36, 44))
            color = (242, 163, 60) if label or contact else ((43, 50, 64) if cartridge else (18, 20, 26))
            rows.extend(color)
    def chunk(kind, data):
        """Encode one checksummed PNG chunk."""
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(bytes(rows))) + chunk(b'IEND', b''))


CSS += """
/* ---- readability pass ------------------------------------------------------
   Larger type and controls, steady gaps between a button and its text, and a
   close button on every notice. Overrides only: the rules above stay the
   source of colour and layout. */
body{font-size:15px;line-height:1.6}
.help,#page .help,#page p.help{font-size:13.5px;line-height:1.65}
#navwrap a.nav{font-size:14px}
#page .chip{font-size:13px;padding:5px 12px}
th{font-size:12px;letter-spacing:.03em}
td{font-size:14px}
#top h1{font-size:19px}
.btn{padding:10px 18px;font-size:14px;min-height:38px;line-height:1.3}
.mini{padding:6px 14px;font-size:13px;min-height:32px;line-height:1.3}
.row .mini,.rowact .mini,td .mini{margin-left:0}
.row{gap:12px}
.rowact{gap:8px}
.pill{font-size:12.5px}
input:not([type]),input[type=text],input[type=number],input[type=password],
input[type=search],input[type=url],input[type=email],select,textarea{
  font-size:14px;padding:10px 13px;min-height:38px}
.panel-note{font-size:13.5px;line-height:1.6;padding:12px 44px 12px 14px;position:relative}
.panel-note .note-x{position:absolute;top:8px;right:8px;width:28px;height:28px;
  display:flex;align-items:center;justify-content:center;border:0;border-radius:6px;
  background:transparent;color:var(--dim);font-size:18px;line-height:1;cursor:pointer}
.panel-note .note-x:hover{background:var(--surface-2);color:var(--fg)}
/* The rail's footer never covers the navigation: it scrolls inside a
   shorter box, and the nav above it keeps its own scroll. */
#railfoot{max-height:34vh;max-height:34dvh;overflow-y:auto}
#page p.help.clamp{display:-webkit-box;-webkit-line-clamp:2;line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
#page .help-more{border:0;background:none;padding:0;margin:-6px 0 12px;color:var(--accent-text);font-size:12.5px;cursor:pointer}
#notes-restore,#chat-fab-restore{display:block;margin:10px 0 0;padding:0;border:0;background:none;
  color:var(--accent-text);font-size:12.5px;cursor:pointer;text-align:left}
#notes-restore[hidden],#chat-fab-restore[hidden]{display:none}
/* ---- progressive disclosure & Simple / Advanced UI mode -------------------- */
details.adv{margin:14px 0;padding:10px 14px;background:var(--surface-2);
  border:1px solid var(--line-soft);border-radius:var(--r-md)}
details.adv>summary{cursor:pointer;font-weight:600;font-size:13.5px;
  color:var(--fg-2);list-style:none;display:flex;align-items:center;gap:8px}
details.adv>summary::-webkit-details-marker{display:none}
details.adv>summary::before{content:'▸';color:var(--accent-text);font-size:13px}
details.adv[open]>summary{margin-bottom:12px;padding-bottom:8px;
  border-bottom:1px solid var(--line-soft);color:var(--fg)}
details.adv[open]>summary::before{content:'▾'}
.proof-bar{margin:12px 0;padding:12px 14px;background:var(--surface-2);
  border:1px solid var(--line-soft);border-radius:var(--r-md)}
.proof-pill{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;
  border-radius:999px;font-size:12.5px;background:var(--bg);
  border:1px solid var(--line);color:var(--dim)}
.proof-pill.ok{border-color:color-mix(in srgb,var(--ok) 55%,var(--line));color:var(--fg)}
.best-match{margin:12px 0;padding:14px 16px;background:var(--surface-2);
  border:1px solid color-mix(in srgb,var(--ok) 55%,var(--line));
  border-left:4px solid var(--ok);border-radius:var(--r-md)}
#ui-mode-toggle{white-space:nowrap;font-size:12.5px;padding:6px 12px;min-height:34px}
:root[data-ui-mode="advanced"] #ui-mode-toggle{border-color:var(--accent-line);color:var(--accent-text)}
#cmd-trigger{white-space:nowrap;font-size:12.5px;padding:6px 12px;min-height:34px;display:inline-flex;align-items:center;gap:6px}
#cmd-trigger kbd{font:600 10.5px/1 ui-monospace,Menlo,monospace;padding:2px 5px;border-radius:4px;
  background:var(--surface-2);border:1px solid var(--line);color:var(--dim)}
.cmd-modal{position:fixed;inset:0;z-index:120;background:rgba(8,10,16,.66);
  -webkit-backdrop-filter:blur(8px);backdrop-filter:blur(8px);
  display:flex;align-items:flex-start;justify-content:center;padding:12vh 16px 24px}
.cmd-box{width:100%;max-width:560px;background:var(--surface);border:1px solid var(--line);
  border-radius:var(--r-lg);box-shadow:0 24px 64px rgba(0,0,0,.48);overflow:hidden}
.cmd-head{display:flex;align-items:center;gap:10px;padding:12px 16px;border-bottom:1px solid var(--line-soft)}
.cmd-head input{flex:1;background:transparent;border:0;outline:none;color:var(--fg);font-size:15px;min-height:32px;padding:0}
.cmd-list{max-height:52vh;overflow-y:auto;padding:6px}
.cmd-item{width:100%;display:flex;align-items:center;justify-content:space-between;gap:12px;
  text-align:left;padding:10px 12px;border:0;border-radius:var(--r-sm);background:transparent;
  color:var(--fg);cursor:pointer;font-size:13.5px;transition:background var(--t)}
.cmd-item:hover,.cmd-item.on{background:var(--accent-soft);color:var(--accent-text)}
.cmd-item small{color:var(--dim);font-size:11.5px}
.cmd-foot{display:flex;justify-content:space-between;padding:8px 14px;border-top:1px solid var(--line-soft);
  color:var(--dim);font-size:11.5px;background:var(--surface-2)}
/* ---- custom background wallpapers & textures ------------------------------- */
#bg-layer{position:fixed;inset:0;z-index:0;pointer-events:none;
  opacity:var(--bg-opacity,.22);filter:blur(var(--bg-blur,0px));
  background-image:var(--bg-img,none);background-size:var(--bg-size,cover);
  background-repeat:var(--bg-repeat,no-repeat);background-position:var(--bg-pos,center);
  transition:opacity .2s ease}
:root[data-bg-preset="grid"] #bg-layer{
  background-image:var(--bg-img,none),linear-gradient(var(--line) 1px,transparent 1px),linear-gradient(90deg,var(--line) 1px,transparent 1px);
  background-size:var(--bg-size,cover),28px 28px,28px 28px;
  background-repeat:var(--bg-repeat,no-repeat),repeat,repeat}
:root[data-bg-preset="dots"] #bg-layer{
  background-image:var(--bg-img,none),radial-gradient(var(--dim) 1px,transparent 1px);
  background-size:var(--bg-size,cover),20px 20px;
  background-repeat:var(--bg-repeat,no-repeat),repeat}
:root[data-bg-preset="scanlines"] #bg-layer{
  background-image:var(--bg-img,none),repeating-linear-gradient(0deg,rgba(0,0,0,.35) 0px,rgba(0,0,0,.35) 1px,transparent 1px,transparent 4px);
  background-size:var(--bg-size,cover),100% 4px;
  background-repeat:var(--bg-repeat,no-repeat),repeat}
:root[data-bg-preset="mesh"] #bg-layer{
  background-image:var(--bg-img,none),radial-gradient(900px 520px at 18% 0%,var(--accent-soft),transparent 65%),radial-gradient(760px 520px at 90% 95%,var(--accent-softer),transparent 65%);
  background-size:var(--bg-size,cover),100% 100%,100% 100%;
  background-repeat:var(--bg-repeat,no-repeat),no-repeat,no-repeat}
:root[data-bg-active="1"] #main{position:relative;z-index:1}
:root[data-bg-active="1"] .card{background:color-mix(in srgb,var(--surface) 88%,transparent);
  -webkit-backdrop-filter:blur(12px);backdrop-filter:blur(12px)}
.bg-ctrl{display:flex;flex-direction:column;gap:6px;margin-top:4px}
.bg-ctrl select,.bg-ctrl input[type=url]{width:100%;font-size:12px;padding:6px 8px;min-height:30px;
  background:var(--bg);color:var(--fg);border:1px solid var(--line);border-radius:var(--r-sm)}
.bg-range{display:flex;align-items:center;gap:8px;font-size:11.5px;color:var(--dim)}
.bg-range span{width:48px}
.bg-range input{flex:1;min-height:20px;padding:0;accent-color:var(--accent)}
/* ---- global floating AI chat dock ------------------------------------------ */
#chat-dock-fab-wrap{position:fixed;right:22px;bottom:78px;z-index:95;
  display:inline-flex;align-items:center;border-radius:999px;
  background:var(--accent);color:var(--accent-ink);
  box-shadow:0 10px 30px rgba(0,0,0,.38);transition:transform var(--t),filter var(--t);
  touch-action:none;user-select:none}
#chat-dock-fab-wrap[hidden]{display:none}
#chat-dock-fab-wrap:hover{transform:translateY(-2px);filter:brightness(1.06)}
#chat-dock-fab-wrap.dragging{transform:none;transition:none;cursor:grabbing;opacity:.92}
#chat-dock-fab{display:inline-flex;align-items:center;gap:7px;padding:10px 12px 10px 15px;
  border-radius:999px 0 0 999px;background:transparent;color:inherit;border:0;
  font-weight:650;font-size:13.5px;cursor:grab}
#chat-dock-fab-wrap.dragging #chat-dock-fab{cursor:grabbing}
#chat-dock-fab-hide{display:inline-flex;align-items:center;justify-content:center;
  padding:10px 12px 10px 8px;border:0;border-left:1px solid color-mix(in srgb,var(--accent-ink) 20%,transparent);
  border-radius:0 999px 999px 0;background:transparent;color:inherit;font-size:15px;
  line-height:1;font-weight:700;cursor:pointer;opacity:.75}
#chat-dock-fab-hide:hover{opacity:1;background:color-mix(in srgb,var(--accent-ink) 12%,transparent)}
#chat-dock{position:fixed;right:22px;bottom:22px;z-index:96;width:min(410px,calc(100vw - 24px));
  height:min(580px,calc(100dvh - 44px));display:flex;flex-direction:column;
  background:color-mix(in srgb,var(--surface) 95%,transparent);
  -webkit-backdrop-filter:blur(16px);backdrop-filter:blur(16px);
  border:1px solid var(--line);border-radius:var(--r-lg);box-shadow:0 24px 64px rgba(0,0,0,.5);overflow:hidden}
#chat-dock.min{height:auto}
#chat-dock.min .cd-body,#chat-dock.min .cd-foot{display:none}
.cd-head{display:flex;align-items:center;gap:8px;padding:11px 14px;border-bottom:1px solid var(--line-soft);
  background:var(--surface-2)}
.cd-head b{font-size:13.5px;flex:1}
.cd-body{flex:1;overflow-y:auto;padding:12px;display:flex;flex-direction:column;gap:8px}
.cd-foot{display:flex;gap:8px;padding:10px 12px;border-top:1px solid var(--line-soft);background:var(--surface-2)}
.cd-foot textarea{flex:1;min-height:38px;max-height:110px;padding:8px 10px;font-size:13px;resize:none}
.cd-msg{max-width:92%;padding:8px 11px;border-radius:10px;font-size:13px;line-height:1.45;white-space:pre-wrap;overflow-wrap:anywhere}
.cd-msg.user{align-self:flex-end;background:var(--accent);color:var(--accent-ink)}
.cd-msg.bot{align-self:flex-start;background:var(--bg);border:1px solid var(--line-soft);color:var(--fg)}
.cd-msg.bot.md{white-space:normal}
.cd-msg.bot.md p{margin:0 0 6px}
.cd-chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:4px}
@media(max-width:700px){
  #chat-dock-fab-wrap{right:14px;bottom:max(76px,calc(env(safe-area-inset-bottom) + 64px))}
  #chat-dock{right:12px;bottom:max(12px,env(safe-area-inset-bottom))}
}
"""

JS += r"""
// ---- dismissible notices ----------------------------------------------------
// Every .panel-note gets a close button. A closed note stays closed (per
// browser) until "Show hidden notices" in Appearance brings them back. A note
// that must stay -- an error being reported -- opts out with data-keep.
(()=>{
  const KEY='romarr.dismissedNotes';
  const read=()=>{try{return new Set(JSON.parse(localStorage.getItem(KEY)||'[]'));}catch{return new Set();}};
  const write=s=>{try{localStorage.setItem(KEY,JSON.stringify([...s].slice(-400)));}catch{}};
  const noteKey=el=>{const t=(el.textContent||'').replace(/\s+/g,' ').trim().slice(0,240);
    let h=0;for(let i=0;i<t.length;i++)h=(h*31+t.charCodeAt(i))|0;return 'n'+(h>>>0).toString(36);};
  const restore=()=>{const b=document.getElementById('notes-restore');if(b)b.hidden=!read().size;};
  const syncUiMode=(force)=>{
    const mode=(window.ROMTHEME&&typeof ROMTHEME.uiMode==='function')?ROMTHEME.uiMode():'simple';
    const adv=mode==='advanced';
    const btn=document.getElementById('ui-mode-toggle');
    if(btn){
      btn.textContent=adv?'Advanced view':'Simple view';
      btn.setAttribute('aria-pressed',String(adv));
      btn.title=adv?'Showing all advanced sections expanded — click for Simple view'
                   :'Clean Simple view (advanced sections folded) — click for Advanced view';
    }
    for(const prefix of ['up','status']){
      const panel=document.getElementById(prefix+'-advanced-card');
      const toggle=document.getElementById(prefix+'-advanced-toggle');
      if(!panel||!toggle)continue;
      const label=adv?'Hide Advanced':'Show Advanced';
      if(toggle.textContent!==t(label)||(toggle.firstChild?.__i18nEn??toggle.textContent)!==label){
        toggle.textContent=label;
        i18nEl(toggle);
      }
      toggle.setAttribute('aria-expanded',String(adv));
      if(panel.hidden===adv){
        if(!adv&&panel.contains(document.activeElement))toggle.focus();
        panel.hidden=!adv;
        if(adv&&prefix==='up')panel.dispatchEvent(new Event('updateadvancedshown'));
      }
    }
    document.querySelectorAll('#page details.adv').forEach(d=>{
      if(force){
        d.dataset.uiSynced='1';
        d.open=adv||Boolean(d.dataset.keepOpen);
      }else if(!d.dataset.uiSynced){
        d.dataset.uiSynced='1';
        if(!d.dataset.keepOpen) d.open=adv;
      }
    });
  };
  const openCommandPalette=()=>{
    if(document.querySelector('.cmd-modal'))return;
    const opener=document.activeElement;
    const actions=[
      {label:'Interactive Search',hint:'Find & grab any game',run:()=>go('search')},
      {label:'Add New Game',hint:'Request a game automatically',run:()=>go('add')},
      {label:'My Library (Games)',hint:'Browse your collection',run:()=>go('library')},
      {label:'Setup Guide & Live Proof',hint:'Verify library, downloads & sources',run:()=>go('setup')},
      {label:'ROM Hub Plugins',hint:'Install zero-key sources (Repacks, Archive.org, Myrient…)',run:()=>go('hub')},
      {label:'Library & Devices',hint:'Play in RomM or sync handhelds',run:()=>go('portal')},
      {label:'Show / Open AI Chat',hint:'Restore or open the floating AI Assistant',run:()=>{
        try{localStorage.removeItem('romarr.chatFabHidden');}catch{}
        window.dispatchEvent(new CustomEvent('romarr:chat-fab-open'));
      }},
      {label:'Download Queue',hint:'Check active downloads & imports',run:()=>go('queue')},
      {label:'Download Clients',hint:'1-click Direct HTTP, ROM Hub, qBittorrent, Usenet',run:()=>go('clients')},
      {label:'Indexers & Hydra Sources',hint:'Manage Prowlarr, Torznab, Newznab & Hydra',run:()=>go('indexers')},
      {label:'Manual Import',hint:'Adopt ROMs already on disk',run:()=>go('manualimport')},
      {label:'Collections (1G1R)',hint:'Compare DAT sets & request missing',run:()=>go('collections')},
      {label:'System Status & Health',hint:'Check connections & backups',run:()=>go('status')},
      {label:'Toggle Simple / Advanced View',hint:'Switch between clean & power-user mode',run:()=>{
        const next=(window.ROMTHEME&&ROMTHEME.uiMode()==='advanced')?'simple':'advanced';
        if(window.ROMTHEME)ROMTHEME.setUiMode(next);
        syncUiMode(true);
      }},
    ];
    const modal=document.createElement('div');
    modal.className='cmd-modal';
    modal.innerHTML='<div class="cmd-box" role="dialog" aria-modal="true" aria-label="Quick Command Palette">'
      +'<div class="cmd-head"><span aria-hidden="true">⌘</span>'
      +'<input id="cmd-q" type="search" placeholder="Jump to page or type a game title to search…" autocomplete="off">'
      +'<button type="button" class="mini" id="cmd-x">Esc</button></div>'
      +'<div class="cmd-list" id="cmd-list"></div>'
      +'<div class="cmd-foot"><span>↑↓ Navigate · Enter Open</span><span>ROMarr Quick Launch</span></div></div>';
    document.body.appendChild(modal);
    const input=modal.querySelector('#cmd-q'), list=modal.querySelector('#cmd-list');
    let idx=0, items=[];
    const close=()=>{
      modal.remove();
      if(opener&&typeof opener.focus==='function'&&opener.isConnected) opener.focus({preventScroll:true});
    };
    const paint=()=>{
      const raw=(input.value||'').trim(), q=raw.toLowerCase();
      items=actions.filter(a=>!q||a.label.toLowerCase().includes(q)||a.hint.toLowerCase().includes(q));
      if(raw.length>=2){
        const searchAct={label:'Search for "'+raw+'"',hint:'Open Interactive Search & run immediately',run:()=>{
          go('search');
          const f=$('#s-name'),b=$('#s-go');
          if(f&&b){f.value=raw;b.click();}
        }};
        items=items.length?[...items,searchAct]:[searchAct];
      }
      if(idx>=items.length) idx=0;
      list.innerHTML=items.map((it,n)=>'<button type="button" class="cmd-item'+(n===idx?' on':'')+'" data-ci="'+n+'">'
        +'<span><b>'+esc(it.label)+'</b></span><small>'+esc(it.hint)+'</small></button>').join('')
        ||'<div class="empty" style="padding:18px">No matching action.</div>';
      list.querySelectorAll('[data-ci]').forEach(b=>b.onclick=()=>{const it=items[Number(b.dataset.ci)];close();if(it)it.run();});
    };
    input.oninput=()=>{idx=0;paint();};
    modal.addEventListener('keydown',e=>{
      if(e.key==='Escape'){e.preventDefault();close();return;}
      if(e.key==='Tab'){
        const focusable=[...modal.querySelectorAll('button, input, [tabindex]:not([tabindex="-1"])')].filter(el=>!el.disabled);
        if(focusable.length){
          const first=focusable[0], last=focusable[focusable.length-1];
          if(e.shiftKey&&(document.activeElement===first||!modal.contains(document.activeElement))){e.preventDefault();last.focus();}
          else if(!e.shiftKey&&(document.activeElement===last||!modal.contains(document.activeElement))){e.preventDefault();first.focus();}
        }
        return;
      }
      if(document.activeElement===input){
        if(e.key==='ArrowDown'){e.preventDefault();if(items.length){idx=(idx+1)%items.length;paint();}}
        else if(e.key==='ArrowUp'){e.preventDefault();if(items.length){idx=(idx-1+items.length)%items.length;paint();}}
        else if(e.key==='Enter'){e.preventDefault();const it=items[idx];close();if(it)it.run();}
      }
    });
    modal.onclick=e=>{if(e.target===modal||e.target.id==='cmd-x')close();};
    paint();
    input.focus();
  };
  const decorate=()=>{
    const gone=read();
    document.querySelectorAll('#page .panel-note:not([data-keep]):not([data-note])').forEach(el=>{
      const k=noteKey(el);el.dataset.note=k;
      if(gone.has(k)){el.hidden=true;return;}
      const x=document.createElement('button');x.type='button';x.className='note-x';
      x.setAttribute('aria-label','Dismiss this notice');x.title='Dismiss';x.textContent='×';
      x.onclick=()=>{const s=read();s.add(k);write(s);el.hidden=true;restore();};
      el.appendChild(x);
    });
    // Long explanations fold to two lines with a More toggle: the first
    // lines say what a thing is, the rest is there when somebody wants it.
    document.querySelectorAll('#page p.help:not([data-fold])').forEach(p=>{
      p.dataset.fold='1';
      if((p.textContent||'').trim().length<220||p.closest('.modal'))return;
      p.classList.add('clamp');
      const b=document.createElement('button');b.type='button';b.className='help-more';b.textContent='More';
      b.onclick=()=>{const open=p.classList.toggle('clamp');b.textContent=open?'More':'Less';};
      p.after(b);
    });
    syncUiMode(false);
    restore();
  };
  let queued=false;
  const schedule=()=>{if(queued)return;queued=true;requestAnimationFrame(()=>{queued=false;decorate();});};
  const start=()=>{
    const page=document.getElementById('page');
    if(page&&window.MutationObserver)new MutationObserver(schedule).observe(page,{childList:true,subtree:true});
    const b=document.getElementById('notes-restore');
    if(b)b.onclick=()=>{write(new Set());document.querySelectorAll('#page .panel-note[data-note]').forEach(el=>{el.hidden=false;});restore();};
    const modeBtn=document.getElementById('ui-mode-toggle');
    if(modeBtn&&window.ROMTHEME&&typeof ROMTHEME.setUiMode==='function'){
      modeBtn.onclick=()=>{
        const next=ROMTHEME.uiMode()==='advanced'?'simple':'advanced';
        ROMTHEME.setUiMode(next);
        syncUiMode(true);
      };
      document.documentElement.addEventListener('uimodechange',()=>syncUiMode(true));
    }
    const cmdBtn=document.getElementById('cmd-trigger');
    if(cmdBtn) cmdBtn.onclick=openCommandPalette;
    document.addEventListener('keydown',e=>{
      if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'){
        e.preventDefault();
        openCommandPalette();
      }
    });
    // Background texture & wallpaper controls in Appearance
    const bindBg=()=>{
      if(!window.ROMTHEME||typeof ROMTHEME.bg!=='function') return;
      const preset=document.getElementById('bg-preset');
      const url=document.getElementById('bg-url');
      const fit=document.getElementById('bg-fit');
      const op=document.getElementById('bg-opacity');
      const bl=document.getElementById('bg-blur');
      const clr=document.getElementById('bg-clear');
      if(!preset||!url||!fit||!op||!bl) return;
      const paintBg=()=>{
        const c=ROMTHEME.bg();
        preset.value=c.preset||'none';
        url.value=c.url||'';
        fit.value=c.fit||'cover';
        op.value=String(c.opacity??22);
        bl.value=String(c.blur??0);
      };
      preset.onchange=()=>ROMTHEME.setBg({preset:preset.value});
      url.onchange=()=>ROMTHEME.setBg({url:url.value.trim()});
      fit.onchange=()=>ROMTHEME.setBg({fit:fit.value});
      op.oninput=()=>ROMTHEME.setBg({opacity:Number(op.value)});
      bl.oninput=()=>ROMTHEME.setBg({blur:Number(bl.value)});
      if(clr) clr.onclick=()=>{ROMTHEME.setBg({preset:'none',url:'',fit:'cover',opacity:22,blur:0});paintBg();};
      paintBg();
    };
    bindBg();

    // Global hovering, movable, hideable & returnable AI chat dock across every page
    const fabWrap=document.getElementById('chat-dock-fab-wrap');
    const fab=document.getElementById('chat-dock-fab');
    const fabHide=document.getElementById('chat-dock-fab-hide');
    const fabRestore=document.getElementById('chat-fab-restore');
    const dock=document.getElementById('chat-dock');
    if(fabWrap&&fab&&dock){
      const HIDE_KEY='romarr.chatFabHidden';
      const POS_KEY='romarr.chatFabPos';
      const body=document.getElementById('cd-body');
      const input=document.getElementById('cd-input');
      const sendBtn=document.getElementById('cd-send');
      let loaded=false, loading=false, busy=false, suppressClick=false;
      const isHidden=()=>{try{return localStorage.getItem(HIDE_KEY)==='1';}catch{return false;}};
      const readPos=()=>{try{const p=JSON.parse(localStorage.getItem(POS_KEY)||'null');return p&&typeof p.left==='number'&&typeof p.top==='number'?p:null;}catch{return null;}};
      const savePos=p=>{try{if(p)localStorage.setItem(POS_KEY,JSON.stringify(p));else localStorage.removeItem(POS_KEY);}catch{}};
      const clampPos=(left,top)=>{
        const r=fabWrap.getBoundingClientRect();
        const w=r.width||130, h=r.height||42;
        const maxL=Math.max(8,window.innerWidth-w-8);
        const maxT=Math.max(8,window.innerHeight-h-8);
        return {left:Math.round(Math.min(Math.max(8,left),maxL)),top:Math.round(Math.min(Math.max(8,top),maxT))};
      };
      const applyPos=(p)=>{
        if(!p){fabWrap.style.left='';fabWrap.style.top='';fabWrap.style.right='';fabWrap.style.bottom='';return;}
        const c=clampPos(p.left,p.top);
        fabWrap.style.left=c.left+'px';
        fabWrap.style.top=c.top+'px';
        fabWrap.style.right='auto';
        fabWrap.style.bottom='auto';
      };
      const syncDockVisibility=()=>{
        const onAssistant=(location.hash||'').slice(1)==='assistant';
        const hidden=isHidden();
        if(fabRestore) fabRestore.hidden=!hidden;
        if(onAssistant){fabWrap.hidden=true;dock.hidden=true;}
        else if(dock.hidden){fabWrap.hidden=hidden;if(!hidden){const p=readPos();if(p)applyPos(p);}}
      };
      window.addEventListener('hashchange',syncDockVisibility);
      window.addEventListener('resize',()=>{const p=readPos();if(p&&!fabWrap.hidden)applyPos(p);});
      window.addEventListener('romarr:chat-fab-open',()=>{
        syncDockVisibility();
        if((location.hash||'').slice(1)!=='assistant'){
          fabWrap.hidden=true;dock.hidden=false;dock.classList.remove('min');loadDock();input.focus();
        }
      });
      // Drag-to-move with 6px threshold so normal clicks still open chat cleanly
      let drag=null;
      fabWrap.addEventListener('pointerdown',e=>{
        if(e.button!==0||(fabHide&&fabHide.contains(e.target))) return;
        const r=fabWrap.getBoundingClientRect();
        drag={id:e.pointerId,sx:e.clientX,sy:e.clientY,ox:r.left,oy:r.top,moved:false};
        try{fabWrap.setPointerCapture(e.pointerId);}catch{}
      });
      fabWrap.addEventListener('pointermove',e=>{
        if(!drag||e.pointerId!==drag.id) return;
        const dx=e.clientX-drag.sx, dy=e.clientY-drag.sy;
        if(!drag.moved&&Math.hypot(dx,dy)<6) return;
        drag.moved=true;
        fabWrap.classList.add('dragging');
        applyPos({left:drag.ox+dx,top:drag.oy+dy});
      });
      const endDrag=e=>{
        if(!drag||e.pointerId!==drag.id) return;
        const wasMoved=drag.moved;
        drag=null;
        fabWrap.classList.remove('dragging');
        try{fabWrap.releasePointerCapture(e.pointerId);}catch{}
        if(wasMoved){
          const r=fabWrap.getBoundingClientRect();
          savePos(clampPos(r.left,r.top));
          suppressClick=true;
          setTimeout(()=>{suppressClick=false;},0);
        }
      };
      fabWrap.addEventListener('pointerup',endDrag);
      fabWrap.addEventListener('pointercancel',endDrag);
      if(fabHide){
        fabHide.onclick=e=>{
          e.stopPropagation();
          try{localStorage.setItem(HIDE_KEY,'1');}catch{}
          fabWrap.hidden=true;
          if(fabRestore) fabRestore.hidden=false;
          if(typeof toast==='function') toast('AI Chat button hidden — restore anytime in Appearance or Quick Launch (⌘K)');
        };
      }
      if(fabRestore){
        fabRestore.onclick=()=>{
          try{localStorage.removeItem(HIDE_KEY);}catch{}
          savePos(null);
          applyPos(null);
          syncDockVisibility();
          if(typeof toast==='function') toast('AI Chat button restored');
        };
      }
      const addMsg=(html,cls)=>{
        const div=document.createElement('div');
        div.className='cd-msg '+cls;
        div.innerHTML=html;
        body.appendChild(div);
        body.scrollTop=body.scrollHeight;
        return div;
      };
      const addConfirm=(ev)=>{
        const box=addMsg('<b>'+(ev.destructive?'Confirm removal':'Confirm action')+':</b> '+esc(ev.summary)
          +'<div class="row" style="margin-top:6px;gap:6px"><button type="button" class="mini accent" data-cdok>Confirm</button>'
          +'<button type="button" class="mini" data-cdno>Cancel</button></div>','bot');
        const answer=approve=>{
          if(busy||loading) return;
          box.querySelectorAll('button').forEach(b=>b.disabled=true);
          streamChat('/api/v1/chat/confirm',{id:ev.id,approve});
        };
        box.querySelector('[data-cdok]').onclick=()=>answer(true);
        box.querySelector('[data-cdno]').onclick=()=>answer(false);
      };
      const renderWelcome=(enabled)=>{
        body.innerHTML='';
        addMsg(enabled
          ?'<b>ROMarr AI Assistant</b><br><span class="help">Ask me anything about your library, setup, plugins, or games — I hover across every page.</span>'
            +'<div class="cd-chips">'
            +'<button type="button" class="chip" data-cdq="Check my setup status and tell me what is ready or missing">Audit my setup</button>'
            +'<button type="button" class="chip" data-cdq="What games are currently in my download queue?">Check queue</button>'
            +'<button type="button" class="chip" data-cdq="Search for Chrono Trigger on snes">Find a game</button>'
            +'</div>'
          :'<b>AI Assistant not configured yet</b><br><span class="help">Connect Ollama, OpenAI, OpenRouter, or Anthropic once to unlock live AI assistance across every page.</span>'
            +'<div style="margin-top:8px"><button type="button" class="mini accent" id="cd-setup-go">Configure AI Provider →</button></div>','bot md');
        body.querySelectorAll('[data-cdq]').forEach(b=>b.onclick=()=>{input.value=b.dataset.cdq;submitDock();});
        const sg=document.getElementById('cd-setup-go');
        if(sg) sg.onclick=()=>{dock.hidden=true;syncDockVisibility();go('assistant');};
      };
      const loadDock=async()=>{
        if(loaded||loading) return;
        loading=true;
        if(sendBtn) sendBtn.disabled=true;
        body.innerHTML='<div class="help">Connecting to ROMarr AI…</div>';
        try{
          const hist=await j('/api/v1/chat/history');
          loaded=true;
          const msgs=hist.messages||[];
          if(!msgs.length){renderWelcome(!!hist.enabled);return;}
          body.innerHTML='';
          msgs.forEach(m=>{
            if(m.role==='user') addMsg(esc(m.content),'user');
            else if(m.role==='assistant'&&m.content) addMsg(mdLite(m.content),'bot md');
          });
          (hist.pending||[]).forEach(addConfirm);
        }catch(_){renderWelcome(false);}
        finally{loading=false; if(sendBtn&&!busy) sendBtn.disabled=false;}
      };
      const streamChat=async(url,payload)=>{
        if(busy||loading) return;
        busy=true; if(sendBtn) sendBtn.disabled=true;
        let bot=null;
        const botNode=()=>{if(!bot) bot=addMsg('','bot md'); return bot;};
        try{
          const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
          if(!r.ok||!r.body){const e=await r.json().catch(()=>({}));throw new Error(e.error||('HTTP '+r.status));}
          const reader=r.body.getReader(), dec=new TextDecoder(); let buf='';
          for(;;){
            const {value,done}=await reader.read(); if(done) break;
            buf+=dec.decode(value,{stream:true}); let nl;
            while((nl=buf.indexOf('\n'))>=0){
              const line=buf.slice(0,nl).trim(); buf=buf.slice(nl+1); if(!line) continue;
              let ev; try{ev=JSON.parse(line);}catch(_){continue;}
              if(ev.type==='text'){const n=botNode(); n.dataset.raw=(n.dataset.raw||'')+ev.delta; n.innerHTML=mdLite(n.dataset.raw);}
              else if(ev.type==='tool_call'){bot=null; addMsg('<code>'+esc(ev.name)+'</code> <span class="help">running…</span>','bot');}
              else if(ev.type==='confirm'){bot=null; addConfirm(ev);}
              else if(ev.type==='error'){bot=null; addMsg('<span style="color:var(--bad)">'+esc(ev.message)+'</span>','bot');}
            }
            body.scrollTop=body.scrollHeight;
          }
        }catch(err){addMsg('<span style="color:var(--bad)">'+esc(err.message||err)+'</span>','bot');}
        finally{busy=false; if(sendBtn&&!loading) sendBtn.disabled=false;}
      };
      const submitDock=()=>{
        const text=(input.value||'').trim();
        if(!text||busy||loading) return;
        input.value='';
        addMsg(esc(text),'user');
        streamChat('/api/v1/chat',{message:text});
      };
      fab.onclick=()=>{if(suppressClick)return;fabWrap.hidden=true;dock.hidden=false;dock.classList.remove('min');loadDock();input.focus();};
      document.getElementById('cd-min').onclick=()=>dock.classList.toggle('min');
      document.getElementById('cd-close').onclick=()=>{dock.hidden=true;syncDockVisibility();};
      document.getElementById('cd-full').onclick=()=>{dock.hidden=true;go('assistant');};
      sendBtn.onclick=submitDock;
      input.onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();submitDock();}};
      syncDockVisibility();
    }
    schedule();
  };
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',start);else start();
})();
"""

APP_HEAD = ('<link rel="manifest" href="/manifest.webmanifest" crossorigin="use-credentials">'
            '<meta name="theme-color" content="#12141a">')
APP_BOOT = """
if ('serviceWorker' in navigator && window.isSecureContext) {
  navigator.serviceWorker.register('/service-worker.js', {scope:'/'}).catch(() => {});
}
let installPrompt;
window.addEventListener('beforeinstallprompt', event => {
  event.preventDefault(); installPrompt=event;
  document.getElementById('install-app').hidden=false;
});
document.getElementById('install-app').addEventListener('click', async () => {
  if (!installPrompt) return;
  const prompt=installPrompt; installPrompt=null;
  document.getElementById('install-app').hidden=true;
  await prompt.prompt();
});
window.addEventListener('appinstalled', () => {
  installPrompt=null; document.getElementById('install-app').hidden=true;
});
"""

def _release_announcement() -> str:
    """Render the announcement only for builds carrying the 1.18 release version."""
    from .version import VERSION

    if VERSION.split("+", 1)[0] != "1.18.0":
        return ""
    return (
        '<dialog id="release-announcement" aria-labelledby="release-announcement-title" '
        'data-version="1.18.0">'
        '<form method="dialog"><h2 id="release-announcement-title">New in ROMarr 1.18</h2>'
        '<ul><li>Choose a Lite setup for your own folders and add integrations as you need them.</li>'
        '<li>Find Cartridge in Hub and open issue reporting from the sidebar.</li>'
        '<li>Use TorBox as a torrent client and publish selected game links through Yarr.It.</li></ul>'
        '<p>Star ROMarr on GitHub to help reach the 1,000-star requirement for Proxmox Community Scripts.</p>'
        '<div class="row"><a class="btn" href="https://github.com/BlizzHacker/romarr" '
        'target="_blank" rel="noopener noreferrer">Star us on GitHub</a>'
        '<button class="btn ghost" autofocus>Close</button></div></form></dialog>'
    )


RELEASE_ANNOUNCEMENT_JS = """
(() => {
  const notice = document.getElementById('release-announcement');
  if (!notice || typeof notice.showModal !== 'function') return;
  const key = 'romarr:seen-release:' + notice.dataset.version;
  try {
    if (localStorage.getItem(key)) return;
    localStorage.setItem(key, '1');
    try {
      notice.showModal();
    } catch {
      localStorage.removeItem(key);
    }
  } catch {
    // A blocked storage policy would otherwise show the dialog on every visit.
  }
})();
"""


def page() -> str:
    """Render the shared web, desktop and mobile interface."""
    # Installers mark their own backend so packaged guidance is explicit.
    update_method = ""
    if os.environ.get("ROMARR_DESKTOP") == "1":
        update_method = ' data-romarr-update-method="windows"'
    else:
        method = os.environ.get("ROMARR_INSTALL_METHOD")
        if method in ("lxc", "homeassistant", "truenas", "synology-spk", "qnap-qpkg", "asustor-apk"):
            update_method = f' data-romarr-update-method="{method}"'
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>ROMarr</title><meta name="viewport" content="width=device-width,initial-scale=1">
{FAVICON_LINK}{APP_HEAD}<style>{CSS}</style><script>{THEME_BOOT}</script></head><body>
<div id="bg-layer" aria-hidden="true"></div>
<input id="sidebar-native-toggle" type="checkbox" aria-label="Toggle navigation" aria-controls="rail">
<nav id="rail" aria-label="Main navigation"><div id="brand">{BRAND_ICON_SVG}ROM<span>arr</span></div>
<button id="sidebar-close" type="button" aria-label="Close navigation">×</button>
<div id="navwrap">{_nav_html()}</div>
{_theme_control_html()}</nav>
<div id="sidebar-scrim" hidden></div>
<label id="sidebar-native-scrim" for="sidebar-native-toggle" aria-hidden="true"></label>
<div id="main">
  <div id="top"><label id="sidebar-menu-native" for="sidebar-native-toggle">☰</label>
  <button id="sidebar-menu" type="button" aria-label="Open navigation"
    aria-controls="rail" aria-expanded="false">☰</button><h1>Games</h1><button id="cmd-trigger" class="btn ghost" type="button" title="Quick jump or search any game">Quick Launch <kbd>⌘K</kbd></button><button id="ui-mode-toggle" class="btn ghost" type="button" aria-pressed="false" title="Toggle Simple / Advanced view">Simple view</button><button id="install-app" class="btn ghost" type="button" hidden>Install app</button><input id="search" aria-label="Filter current page" placeholder="Filter…" data-i18n-placeholder="Filter…" autocomplete="off"></div>
  <div class="page" id="page"{update_method}></div>
</div>
<div id="chat-dock-fab-wrap"><button id="chat-dock-fab" type="button" aria-label="Open AI Assistant" title="Open ROMarr AI Assistant (drag to move)">✦ AI Chat</button><button id="chat-dock-fab-hide" type="button" aria-label="Hide AI Chat button" title="Hide AI Chat button (restore in Appearance or Quick Launch)">×</button></div>
<aside id="chat-dock" aria-label="AI Assistant" hidden>
  <div class="cd-head">
    <b>✦ ROMarr AI</b>
    <button type="button" class="mini" id="cd-full" title="Open full Chat Agent & settings">⚙</button>
    <button type="button" class="mini" id="cd-min" title="Minimize">_</button>
    <button type="button" class="mini" id="cd-close" title="Close">×</button>
  </div>
  <div class="cd-body" id="cd-body" aria-live="polite"></div>
  <div class="cd-foot">
    <textarea id="cd-input" rows="1" maxlength="4000" placeholder="Ask ROMarr AI…"></textarea>
    <button type="button" class="btn" id="cd-send">Send</button>
  </div>
</aside>
{_release_announcement()}
<script>{JS}</script><script>{APP_BOOT}</script><script>{RELEASE_ANNOUNCEMENT_JS}</script></body></html>"""


# ------------------------------------------------------------ the door in --
#
# The API gate was built before the door. Every page of the UI loaded, and then
# every request it made came back 401, because a browser had no way to present
# a credential and no screen on which to offer one -- and the log line telling
# the operator to look under Settings pointed at a page that was itself 401ing.
# That is issue #8: an install that looks like it works and cannot be used.
#
# Two states, because a fresh install has nobody in it yet:
#
#   setup  -- nothing has claimed this install. The first visitor sets the
#             password. This is how Jellyfin, Gitea, Nextcloud and Authentik
#             all bootstrap, and it beats printing a secret into the log where
#             it stays forever and gets pasted into bug reports.
#   signin -- somebody has. Password, or an API key for anyone who kept one.
#
# An operator who does not want an unclaimed window at all sets ROMARR_PASSWORD
# or ROMARR_API_KEY in their template, and never sees the setup screen.

CSS += """
.rail-community.nav{margin:8px 10px 4px;padding:7px 10px;font-size:12px;border:1px solid var(--line);
  gap:7px;color:var(--accent-text);background:var(--accent-soft)}
.rail-community-note{margin:4px 10px 8px;font-size:11px;color:var(--dim);line-height:1.4}
.rail-community-note a{color:var(--accent-text)}
#release-announcement{margin:auto;width:min(480px,calc(100% - 32px));padding:24px;
  color:var(--fg);background:var(--surface);border:1px solid var(--line);border-radius:var(--r-lg)}
#release-announcement::backdrop{background:rgba(0,0,0,.66)}
#release-announcement li,#release-announcement p{margin:8px 0}
#release-announcement ul{padding-left:20px}
#release-announcement .row{gap:8px;margin-top:16px;flex-wrap:wrap}
"""

# What a theme's font, look and texture words mean (romarr/ui_themes.py lists
# them). Declared last so a theme's look wins any tie with the component rules
# above. Everything is drawn from the theme's own colour tokens and the
# platform's own fonts: nothing is downloaded, so a theme looks the same in a
# browser, the desktop and phone apps, and with no internet at all. Each effect
# steps aside for the operator's system settings -- reduced transparency gets
# solid panels, more contrast drops the textures, and touch screens get a
# background that scrolls instead of a fixed one, which phones repaint badly.
CSS += """
:root[data-theme-font="rounded"] body{font-family:ui-rounded,"SF Pro Rounded",
  "Nunito","Varela Round","Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif}
:root[data-theme-font="serif"] body{font-family:ui-serif,"Iowan Old Style",
  "Palatino Linotype",Palatino,"Book Antiqua",Georgia,"Noto Serif",serif}
:root[data-theme-font="mono"] body{font-family:ui-monospace,"Cascadia Mono",
  "SF Mono",Menlo,Consolas,"DejaVu Sans Mono","Roboto Mono",monospace;
  letter-spacing:-.01em}
:root[data-theme-font="mono"] #brand{letter-spacing:-.04em}

/* Bevelled: the raised and sunken edges of a classic desktop, made from white
   and black mixed into whatever the surface is, so it works on any colours. */
:root[data-theme-style="bevel"]{
  --bevel-hi:color-mix(in srgb,#fff 55%,transparent);
  --bevel-lo:color-mix(in srgb,#000 45%,transparent);
  --bevel-up:inset 1px 1px 0 var(--bevel-hi),inset -1px -1px 0 var(--bevel-lo);
  --bevel-down:inset 1px 1px 0 var(--bevel-lo),inset -1px -1px 0 var(--bevel-hi)}
:root[data-theme-style="bevel"] :is(.card,.pcard,.btn,.btn.ghost,.mini,.thm,
  .nav.on,#rail){box-shadow:var(--bevel-up)}
:root[data-theme-style="bevel"] :is(.btn,.btn.ghost,.mini,.thm):active,
:root[data-theme-style="bevel"] .thm[aria-pressed="true"],
:root[data-theme-style="bevel"] :is(input:not([type=color]):not([type=range]):not([type=checkbox]):not([type=radio]),
  select,textarea){box-shadow:var(--bevel-down)}
:root[data-theme-style="bevel"] .btn:active{transform:none}
:root[data-theme-style="bevel"] .pcard:hover{transform:none;box-shadow:var(--bevel-up)}

/* Frosted glass: panels let a little of the background through, blurred.
   Without backdrop-filter, or with reduced transparency, they stay solid. */
@supports ((-webkit-backdrop-filter:blur(1px)) or (backdrop-filter:blur(1px))){
  :root[data-theme-style="glass"] :is(.card,.pcard,#rail){
    background:color-mix(in srgb,var(--surface) 80%,transparent);
    -webkit-backdrop-filter:blur(16px) saturate(140%);
    backdrop-filter:blur(16px) saturate(140%)}
  :root[data-theme-style="glass"] #rail{
    background:color-mix(in srgb,var(--rail) 78%,transparent)}
  :root[data-theme-style="glass"] .card{border-color:color-mix(in srgb,var(--fg) 12%,transparent)}
}
:root[data-theme-style="glass"] .card{box-shadow:var(--shadow-2),inset 0 1px 0 color-mix(in srgb,#fff 8%,transparent)}

/* Neon: the accent glows on the things you press and the page you are on. */
:root[data-theme-style="neon"] .btn:where(:not(.ghost):not(.danger)){
  box-shadow:0 0 0 1px var(--accent),0 0 16px -2px color-mix(in srgb,var(--accent) 70%,transparent)}
:root[data-theme-style="neon"] .nav.on{box-shadow:inset 0 0 0 1px var(--accent-line),
  0 0 14px -4px color-mix(in srgb,var(--accent) 60%,transparent)}
:root[data-theme-style="neon"] :is(.card,.pcard){
  border-color:color-mix(in srgb,var(--accent) 30%,var(--line));
  box-shadow:0 0 22px -10px color-mix(in srgb,var(--accent) 55%,transparent)}
:root[data-theme-style="neon"] #brand span{
  text-shadow:0 0 10px color-mix(in srgb,var(--accent) 65%,transparent)}

/* Textures are painted on the page background itself, under everything, so
   they show between cards and never behind text. */
:root[data-theme-texture="glow"] body{background-image:
  radial-gradient(1100px 640px at 12% -8%,color-mix(in srgb,var(--accent) 22%,transparent),transparent 62%),
  radial-gradient(900px 620px at 108% 108%,color-mix(in srgb,var(--info) 18%,transparent),transparent 60%);
  background-attachment:fixed}
:root[data-theme-texture="grid"] body{background-image:
  linear-gradient(color-mix(in srgb,var(--accent) 9%,transparent) 1px,transparent 1px),
  linear-gradient(90deg,color-mix(in srgb,var(--accent) 9%,transparent) 1px,transparent 1px),
  linear-gradient(to top,color-mix(in srgb,var(--accent) 14%,transparent),transparent 45%);
  background-size:32px 32px,32px 32px,100% 100%;background-attachment:fixed}
:root[data-theme-texture="dots"] body{background-image:
  radial-gradient(color-mix(in srgb,var(--dim) 35%,transparent) 1px,transparent 1.6px);
  background-size:18px 18px;background-attachment:fixed}
:root[data-theme-texture="scanlines"] body{background-image:
  repeating-linear-gradient(0deg,rgba(0,0,0,.2) 0 1px,transparent 1px 3px);
  background-attachment:fixed}
@media (pointer:coarse){
  :root:not([data-theme-texture="none"]) body{background-attachment:scroll}
}
@media (prefers-contrast:more){
  :root:not([data-theme-texture="none"]) body{background-image:none}
  :root[data-theme-style="glass"] :is(.card,.pcard,#rail){background:var(--surface);
    -webkit-backdrop-filter:none;backdrop-filter:none}
  :root[data-theme-style="glass"] #rail{background:var(--rail)}
}
@media (prefers-reduced-transparency:reduce){
  :root[data-theme-style="glass"] :is(.card,.pcard,#rail){background:var(--surface);
    -webkit-backdrop-filter:none;backdrop-filter:none}
  :root[data-theme-style="glass"] #rail{background:var(--rail)}
}

/* The gallery's little previews show the same look and font. */
.theme-prev[data-font="rounded"]{font-family:ui-rounded,"SF Pro Rounded","Nunito","Segoe UI",sans-serif}
.theme-prev[data-font="serif"]{font-family:ui-serif,"Iowan Old Style","Palatino Linotype",Georgia,serif}
.theme-prev[data-font="mono"]{font-family:ui-monospace,Menlo,Consolas,monospace}
.tp-card span.tp-aa{background:none;height:auto;width:auto;opacity:1;border-radius:0;
  color:var(--tp-fg);font-size:13px;font-weight:700;line-height:1}
.theme-prev[data-style="bevel"] .tp-card,.theme-prev[data-style="bevel"] .tp-rail{
  box-shadow:inset 1px 1px 0 rgba(255,255,255,.5),inset -1px -1px 0 rgba(0,0,0,.45)}
.theme-prev[data-style="glass"] .tp-card{background:color-mix(in srgb,var(--tp-surface) 78%,transparent)}
.theme-prev[data-style="neon"] .tp-row em{box-shadow:0 0 8px var(--tp-accent)}
.theme-prev[data-texture="glow"] .tp-main{background:
  radial-gradient(circle at 15% 0%,color-mix(in srgb,var(--tp-accent) 30%,transparent),transparent 70%),
  radial-gradient(circle at 100% 100%,color-mix(in srgb,var(--tp-info) 26%,transparent),transparent 65%)}
.theme-prev[data-texture="grid"] .tp-main{background:
  linear-gradient(color-mix(in srgb,var(--tp-accent) 14%,transparent) 1px,transparent 1px) 0 0/12px 12px,
  linear-gradient(90deg,color-mix(in srgb,var(--tp-accent) 14%,transparent) 1px,transparent 1px) 0 0/12px 12px}
.theme-prev[data-texture="dots"] .tp-main{background:
  radial-gradient(color-mix(in srgb,var(--tp-dim) 50%,transparent) 1px,transparent 1.5px) 0 0/9px 9px}
.theme-prev[data-texture="scanlines"] .tp-main{background:
  repeating-linear-gradient(0deg,rgba(0,0,0,.25) 0 1px,transparent 1px 3px)}
.theme-tags{display:flex;gap:5px;flex-wrap:wrap}
.theme-tags span{font-size:10.5px;color:var(--dim);border:1px solid var(--line-soft);
  border-radius:var(--r-pill);padding:1px 7px}
.theme-filter{display:flex;gap:6px;flex-wrap:wrap;margin:0 0 12px}
.theme-filter button[aria-pressed="true"]{border-color:var(--accent-line);color:var(--accent-text);
  background:var(--accent-soft)}
.theme-share textarea{width:100%;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px}
.theme-steps{margin:6px 0 10px 18px;line-height:1.7;color:var(--fg-2);font-size:13px}
"""

LOGIN_CSS = """
/* The stored mode and accent reach this screen too -- it is served before any
   of the app is, so a door in the wrong colours is the first thing an operator
   who chose light mode would see. */
body{display:flex;align-items:center;justify-content:center;min-height:100vh;
  padding:20px;
  background:radial-gradient(1100px 620px at 50% -10%,
    var(--accent-softer),transparent 70%),var(--bg)}
.box{width:100%;max-width:390px;background:var(--surface);
  border:1px solid var(--line);border-radius:var(--r-lg);padding:30px;
  box-shadow:var(--shadow-2),var(--edge)}
.box h1{display:flex;align-items:center;gap:0;font-size:26px;font-weight:700;letter-spacing:-.03em;
  justify-content:center;margin-bottom:6px}
.box h1 span{color:var(--accent-text)}
.box h1 .brand-icon{width:36px;height:33px;margin-right:10px}
.box .sub{text-align:center;color:var(--dim);font-size:13px;margin-bottom:24px}
.box label{display:block;font-size:10.5px;font-weight:600;color:var(--dim);
  margin:15px 0 6px;text-transform:uppercase;letter-spacing:.08em}
.box input{width:100%;padding:10px 13px;background:var(--bg);color:var(--fg);
  border:1px solid var(--line);border-radius:var(--r-sm);outline:none;
  font-size:14px;transition:border-color var(--t),box-shadow var(--t)}
.box input:focus{border-color:var(--accent-line);box-shadow:var(--ring)}
.box button{width:100%;margin-top:22px;padding:11px;background:var(--accent);
  color:var(--accent-ink);border:0;border-radius:var(--r-sm);font-size:14px;
  font-weight:600;cursor:pointer;transition:filter var(--t),box-shadow var(--t)}
.box button:hover{filter:brightness(1.07);box-shadow:var(--shadow-1)}
.box button:disabled{opacity:.6;cursor:default;filter:none}
.note{margin-top:20px;padding:12px 14px;background:var(--bg);
  border:1px solid var(--line-soft);border-left:3px solid var(--info);
  border-radius:var(--r-sm);color:var(--dim);font-size:12px;line-height:1.65}
.err{margin-top:16px;padding:11px 13px;border-radius:var(--r-sm);font-size:13px;
  background:color-mix(in srgb,var(--bad) 14%,transparent);
  border:1px solid color-mix(in srgb,var(--bad) 45%,transparent);
  color:var(--bad);display:none}
.err.on{display:block}
.alt{margin-top:16px;text-align:center;font-size:12px;color:var(--dim)}
.alt a{cursor:pointer}
.sso{display:block;width:100%;padding:11px;margin-top:4px;text-align:center;
  background:var(--accent);color:var(--accent-ink);border-radius:var(--r-sm);
  font-size:14px;font-weight:600;text-decoration:none;
  transition:filter var(--t),box-shadow var(--t)}
.sso:hover{filter:brightness(1.07);box-shadow:var(--shadow-1)}
.sso-or{display:flex;align-items:center;gap:10px;margin:18px 0 2px;
  color:var(--dim);font-size:11px;text-transform:uppercase;letter-spacing:.08em}
.sso-or::before,.sso-or::after{content:"";flex:1;height:1px;
  background:var(--line)}
@media(max-width:420px){.box{padding:24px 20px}}
"""


def login_page(*, claimed: bool, totp: bool = False,
               oidc: dict | None = None) -> str:
    """The sign-in screen, or the first-run claim screen.

    Server-rendered and served unauthenticated, because the whole failure was
    a browser with no way to obtain a credential.

    `oidc` is service.oidc_status(): when enabled, an SSO button leads the
    round trip. Shown on the claim screen too — a configured IdP is a way in
    before anybody has set a password, and refusing it there would lock an
    SSO-only install out of its own setup.
    """
    oidc = oidc or {}
    sso_button = ""
    if oidc.get("enabled"):
        label = str(oidc.get("display_name") or "SSO")
        sso_button = (
            f'<a class="sso" href="/oidc/login">Sign in with '
            f'{label.replace("<", "").replace(">", "")}</a>'
            '<div class="sso-or"><span>or</span></div>')
    if claimed:
        title, action = "Sign in", "Sign in"
        fields = """
  <label for="password">Password</label>
  <input id="password" type="password" autocomplete="current-password" autofocus>
""" + ("""
  <label for="totp">Two-factor code</label>
  <input id="totp" inputmode="numeric" autocomplete="one-time-code"
         placeholder="000000">
""" if totp else "") + """
  <div class="alt"><a id="usekey">Use an API key instead</a></div>
  <div id="keyrow" style="display:none">
    <label for="apikey">API key</label>
    <input id="apikey" type="password" autocomplete="off">
  </div>
"""
        note = ("Lost the password? Set <code>ROMARR_API_KEY</code> in the "
                "container's environment and restart, then sign in with it.")
    else:
        title, action = "Set your password", "Create password"
        fields = """
  <label for="password">New password</label>
  <input id="password" type="password" autocomplete="new-password"
         minlength="8" autofocus>
  <label for="confirm">Confirm password</label>
  <input id="confirm" type="password" autocomplete="new-password" minlength="8">
"""
        note = ("Nobody has claimed this ROMarr yet, so this screen is open. "
                "Set the password now. To skip this step on future installs, "
                "put <code>ROMARR_PASSWORD</code> in your container "
                "environment.")

    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>{title} &middot; ROMarr</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
{FAVICON_LINK}<style>{CSS}{LOGIN_CSS}</style><script>{THEME_BOOT}</script></head><body>
<form class="box" id="f" autocomplete="on">
  <h1>{BRAND_ICON_SVG}ROM<span>arr</span></h1>
  <div class="sub">{title}</div>
  {sso_button}
  {fields}
  <button type="submit" id="go">{action}</button>
  <div class="err" id="err"></div>
  <div class="note">{note}</div>
</form>
<script>
var claimed = {str(bool(claimed)).lower()};
var f = document.getElementById('f'), err = document.getElementById('err'),
    go = document.getElementById('go');
var keylink = document.getElementById('usekey');
if (keylink) keylink.onclick = function() {{
  document.getElementById('keyrow').style.display = 'block';
  keylink.parentNode.style.display = 'none';
  document.getElementById('apikey').focus();
}};
function fail(m) {{ err.textContent = m; err.className = 'err on';
                    go.disabled = false; go.textContent = claimed ?
                    'Sign in' : 'Create password'; }}
f.onsubmit = async function(e) {{
  e.preventDefault();
  err.className = 'err';
  var pw = document.getElementById('password').value;
  var body, url;
  if (claimed) {{
    var keyEl = document.getElementById('apikey');
    var key = keyEl ? keyEl.value : '';
    var totpEl = document.getElementById('totp');
    url = '/api/v1/login';
    body = {{password: pw, apikey: key, totp: totpEl ? totpEl.value : ''}};
  }} else {{
    var confirmEl = document.getElementById('confirm');
    if (pw.length < 8) return fail('Use at least 8 characters.');
    if (pw !== confirmEl.value) return fail('The two passwords do not match.');
    url = '/api/v1/setup';
    body = {{password: pw}};
  }}
  go.disabled = true; go.textContent = 'Working…';
  try {{
    var r = await fetch(url, {{method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify(body)}});
    if (r.ok) {{ location.href = '/'; return; }}
    var d = {{}};
    try {{ d = await r.json(); }} catch (_) {{}}
    fail(d.detail || d.error || ('Refused (HTTP ' + r.status + ').'));
  }} catch (_) {{ fail('Could not reach ROMarr.'); }}
}};
</script></body></html>"""


# ------------------------------------------------------ the invitation link --
#
# Where a peering invitation lands, and the one page in ROMarr written for
# somebody who does not have an account here.
#
# Alice sends Bob a link. Bob clicks it and his browser goes to ALICE'S server,
# because Alice's address is the only address Alice knows. That is the whole
# difficulty with a Plex-style link in a system with no central anything:
# plex.tv/link works because plex.tv exists, and nothing here is allowed to. So
# this page's job is to hand Bob back to his own ROMarr, which it does by
# rewriting the same path and the same fragment onto the host he types once.
#
# The invariant that lets the page know which of the two servers it is running
# on: `u` appears in the fragment ONLY on a link that has been rehomed. No `u`
# means this is the inviter's server and there is nowhere to forward to. A `u`
# means the visitor is home, and the page hands the invitation to the app.
#
# Nothing here is a secret. The fragment carries an invitation id and a display
# name, and a browser never sends a fragment to any server -- so this page is
# reached, in the log, as a bare GET /link with no query and no referrer trail.
# The credential is the claim code, which travels by whatever channel the two
# of them chose and is typed in on the far side.

LINK_CSS = """
.box{max-width:460px}
.box .who{font-size:15px;font-weight:600;text-align:center;margin-bottom:4px}
.box .id{font:12px/1.5 ui-monospace,Menlo,monospace;color:var(--dim);
  text-align:center;word-break:break-all;margin-bottom:18px}
.box .step{display:flex;gap:10px;align-items:flex-start;margin:14px 0;
  font-size:13px;color:var(--dim);line-height:1.6}
.box .step b{display:flex;align-items:center;justify-content:center;
  flex:0 0 20px;height:20px;border-radius:50%;background:var(--surface-3);
  color:var(--fg);font-size:11px;margin-top:1px}
.box .copy{width:100%;margin-top:10px;padding:9px;background:transparent;
  color:var(--fg);border:1px solid var(--line);border-radius:4px;
  font-size:13px;cursor:pointer}
.box code{font:12px/1.6 ui-monospace,Menlo,monospace;word-break:break-all}
"""

#: Plain, uninterpolated: this script has regular expressions and apostrophes
#: in it, and every one of them is a chance for an f-string to eat a backslash
#: and produce a page that renders blank with one line in the console.
LINK_JS = r"""
/* The fragment, which never left this browser. */
function frag() {
  var out = {};
  location.hash.replace(/^#/, '').split('&').forEach(function (pair) {
    if (!pair) return;
    var i = pair.indexOf('=');
    var k = i < 0 ? pair : pair.slice(0, i);
    var v = i < 0 ? '' : pair.slice(i + 1);
    try { out[decodeURIComponent(k)] = decodeURIComponent(v); }
    catch (_) { out[k] = v; }
  });
  return out;
}
function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}
var box = document.getElementById('box');
var f = frag(), here = location.origin;

function bad(msg) {
  box.innerHTML = '<h1>ROM<span>arr</span></h1>'
    + '<div class="sub">Not an invitation</div>'
    + '<div class="note">' + esc(msg) + '</div>';
}

/* Home. The fragment was rehomed onto this host, so this IS the recipient's
   server. Hand the invitation to the app through sessionStorage rather than
   through the URL: the app's router owns the hash, and an invitation has no
   business surviving into the next tab. If nobody is signed in here, the app
   shell serves the sign-in screen and the invitation is waiting afterwards. */
function home() {
  try {
    sessionStorage.setItem('romarr-invite', JSON.stringify(
      {url: f.u, peer_id: f.i, name: f.n || ''}));
  } catch (_) {}
  location.replace('/#peers');
}

/* Away. This is the inviter's server. Ask for the recipient's own address and
   rewrite the same link onto it, carrying this origin in `u` so their ROMarr
   knows who invited them. Remembered locally, because the second invitation
   somebody receives should not ask twice. */
function away() {
  var mine = '';
  try { mine = localStorage.getItem('romarr-home') || ''; } catch (_) {}
  var link = here + '/link#i=' + encodeURIComponent(f.i)
    + (f.n ? '&n=' + encodeURIComponent(f.n) : '');
  box.innerHTML = '<h1>ROM<span>arr</span></h1>'
    + '<div class="sub">You have been invited to peer</div>'
    + '<div class="who">' + esc(f.n || here) + '</div>'
    + '<div class="id">' + esc(here) + '</div>'
    + '<div class="step"><b>1</b><span>Tell ROMarr where your own server '
    + 'lives. This page is on your friend&rsquo;s server, so it has to send '
    + 'you home.</span></div>'
    + '<label for="home">Your ROMarr address</label>'
    + '<input id="home" type="url" placeholder="http://192.168.1.20:7878" '
    + 'value="' + esc(mine) + '" autofocus>'
    + '<button id="go">Open this invitation on my ROMarr</button>'
    + '<div class="step"><b>2</b><span>Your ROMarr will ask for the '
    + '<b>claim code</b> &mdash; eight characters your friend sends you '
    + 'separately. It is deliberately not in this link, and it expires in '
    + '15 minutes.</span></div>'
    + '<div class="note">No ROMarr on this device? Copy the link and paste it '
    + 'into <b>Friends &rarr; I have an invitation</b> on your own server.'
    + '<br><br><code>' + esc(link) + '</code>'
    + '<button class="copy" id="copy">Copy the link</button></div>';
  document.getElementById('copy').onclick = function () {
    var b = document.getElementById('copy');
    navigator.clipboard.writeText(link).then(
      function () { b.textContent = 'Copied'; },
      function () { b.textContent = 'Select the link above and copy it'; });
  };
  document.getElementById('go').onclick = function () {
    var raw = document.getElementById('home').value.trim();
    if (!raw) return;
    if (!/^https?:\/\//i.test(raw)) raw = 'http://' + raw;
    raw = raw.replace(/\/+$/, '');
    try { localStorage.setItem('romarr-home', raw); } catch (_) {}
    location.href = raw + '/link#i=' + encodeURIComponent(f.i)
      + (f.n ? '&n=' + encodeURIComponent(f.n) : '')
      + '&u=' + encodeURIComponent(here);
  };
}

if (!f.i) bad('This link carries no invitation. Copy the whole thing, '
  + 'including the part after the # — that is where the invitation is, '
  + 'and some chat clients cut it off.');
else if (f.u) home();
else away();
"""


def link_page() -> str:
    """The landing page for an invitation link.

    A constant. It takes no parameters, reads no invitation and returns the
    same bytes to everybody, which is what lets it sit on the open-path list
    without being a thing that can leak: there is nothing behind it to ask.

    `referrer: no-referrer` because this page navigates to the recipient's own
    server, and the inviter's hostname is not the recipient's server's business
    to learn from a header.
    """
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>Invitation &middot; ROMarr</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
{FAVICON_LINK}<style>{CSS}{LOGIN_CSS}{LINK_CSS}</style></head><body>
<div class="box" id="box">
  <h1>{BRAND_ICON_SVG}ROM<span>arr</span></h1>
  <div class="sub">Checking this invitation&hellip;</div>
</div>
<script>{LINK_JS}</script></body></html>"""
