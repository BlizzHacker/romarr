"""An offline classifier for what a release title is.

ROMarr's scorer is rule-based, and the rules decide. This is a second
opinion, shown beside a search result and never added to its score: a
multinomial naive Bayes model over title tokens, trained when the module is
imported from the small labelled corpus below. It has no dependency, no
download and no network access, and the same title always gets the same
answer.

Labels:

- ``game``: the game itself, any edition or repack;
- ``update``: a patch or update on its own;
- ``dlc``: add-on content on its own;
- ``crack``: a crack, fix or loader without the game;
- ``demo``: a demo, trial, beta or preview build;
- ``extra``: a soundtrack, artbook, manual, trainer or save file.

Selection does not read this yet. When the corpus grows enough to trust it,
it can become a tie-breaker; until then it only explains.
"""

from __future__ import annotations

import math
import re
from collections import Counter

LABELS = ("game", "update", "dlc", "crack", "demo", "extra")
MIN_CONFIDENCE = 0.6

# Hand-labelled release titles, shaped like what indexers return. Each line
# is "label|title". Add a misread title here with its right label.
_CORPUS = """
game|Hollow.Knight.v1.5.78-GOG
game|Celeste-PLAZA
game|Elden.Ring.Deluxe.Edition-RUNE
game|Cyberpunk.2077.Ultimate.Edition-FitGirl.Repack
game|The.Witcher.3.Wild.Hunt.Complete.Edition-GOG
game|Stardew.Valley.v1.6.8-GOG
game|Hades.II-TENOKE
game|Baldurs.Gate.3-DODI.Repack
game|Super Mario Odyssey [0100000000010000][v0] (NSP)
game|The Legend of Zelda Breath of the Wild (USA) (En,Fr,Es)
game|Metroid Prime Remastered NSP
game|God.of.War.Ragnarok.PS5-DUPLEX
game|Red.Dead.Redemption.2.Ultimate.Edition-EMPRESS
game|Disco.Elysium.The.Final.Cut-GOG
game|Factorio.v2.0.15-GOG
game|Chrono Trigger (USA)
game|Final Fantasy VII (USA) (Disc 1)
game|Persona.5.Royal.MULTi10-ElAmigos
game|Sekiro.Shadows.Die.Twice.GOTY.Edition-CODEX
game|Dead.Cells.The.Queens.and.the.Sea-GOG
game|Spider-Man 2 PS5 Complete
game|Hogwarts.Legacy.Deluxe.Edition-FitGirl.Repack
game|Portal 2 Complete Pack
game|Starfield.Premium.Edition-RUNE
update|Hollow.Knight.Update.v1.5.78-PLAZA
update|Cyberpunk.2077.Update.v2.12-RUNE
update|Elden.Ring.Update.v1.12.3-RUNE
update|Super Mario Odyssey [0100000000010800][v131072] Update
update|The Legend of Zelda Tears of the Kingdom Update 1.2.1 NSP
update|Baldurs.Gate.3.Patch.7.Hotfix.20-GOG
update|Starfield.Update.v1.13.61-RUNE
update|God.of.War.Ragnarok.PS5.Update.v1.003-DUPLEX
update|Persona.5.Royal.Update.v1.04-ElAmigos
update|Stardew.Valley.Patch.1.6.9
update|Factorio.Update.v2.0.20-GOG
update|Red.Dead.Redemption.2.Update.v1.0.1491.17-EMPRESS
update|Sekiro.Shadows.Die.Twice.Update.v1.06-CODEX
update|Hogwarts.Legacy.Hotfix.v1.0.2-RUNE
update|Game Title Update 1.05 CUSA12345-patch
update|Mario Kart 8 Deluxe Update v3.0.1
update|Title.Update.TU5.XBOX360-COMPLEX
update|Animal Crossing New Horizons v2.0.6 Update NSP
dlc|Cyberpunk.2077.Phantom.Liberty.DLC-RUNE
dlc|Elden.Ring.Shadow.of.the.Erdtree.DLC-RUNE
dlc|Super Mario Odyssey [0100000000011001] DLC
dlc|Mario Kart 8 Deluxe Booster Course Pass DLC NSP
dlc|The.Witcher.3.Blood.and.Wine.DLC-GOG
dlc|Hollow.Knight.Soundtrack.and.Season.Pass-DLC
dlc|Starfield.Shattered.Space.DLC-RUNE
dlc|Animal Crossing New Horizons Happy Home Paradise DLC
dlc|Persona.5.Royal.DLC.Pack-ElAmigos
dlc|Baldurs.Gate.3.Digital.Deluxe.Edition.Upgrade.DLC-GOG
dlc|Red Dead Redemption 2 Season Pass Add-On
dlc|Game CUSA12345-ac Add-On
dlc|Zelda Breath of the Wild Expansion Pass DLC
dlc|Factorio.Space.Age.Expansion-GOG
crack|Elden.Ring.Crack.Only-RUNE
crack|Cyberpunk.2077.Crackfix-RUNE
crack|Hogwarts.Legacy.Crack.Fix-EMPRESS
crack|Starfield.Fix.Repair.Steam.Emu-RUNE
crack|Red.Dead.Redemption.2.Crack.Only-EMPRESS
crack|Sekiro.Shadows.Die.Twice.Crackfix-CODEX
crack|Denuvo.Loader.Only-EMPRESS
crack|Persona.5.Royal.Crack.Only-CODEX
crack|Game.Steam.Emu.Fix-RUNE
crack|Baldurs.Gate.3.Online.Fix-ONLINE
demo|Hollow.Knight.Silksong.Demo-PLAZA
demo|Elden.Ring.Network.Test.Beta
demo|Resident Evil Village Demo PS5
demo|Super Mario Bros Wonder Trial NSP
demo|Final.Fantasy.XVI.Demo-RUNE
demo|Game.Playtest.Build.1234
demo|Starfield.Preview.Build-RUNE
demo|Cyberpunk.2077.Trial.Version
demo|Metroid Dread Demo (USA)
demo|Hades.II.Technical.Test.Beta
demo|Persona 3 Reload Demo
extra|Hollow.Knight.OST.FLAC
extra|Elden.Ring.Official.Soundtrack.MP3
extra|Cyberpunk.2077.Artbook.PDF
extra|The.Witcher.3.Game.Guide.Manual.PDF
extra|Stardew.Valley.Trainer.+12-FLiNG
extra|Elden.Ring.Trainer.+25-FLiNG
extra|Red.Dead.Redemption.2.Save.Game.100.Percent
extra|Persona.5.Royal.Original.Soundtrack
extra|Chrono Trigger Manual (Scan)
extra|Final Fantasy VII Strategy Guide PDF
extra|Baldurs.Gate.3.Cheat.Table
extra|Zelda Breath of the Wild Soundtrack FLAC
game|Animal Crossing New Horizons [01006F8002326000][v0] (NSP)
game|Mario Kart 8 Deluxe [0100152000022000][v0] XCI
game|Xenoblade Chronicles 3 NSP
game|Kirby and the Forgotten Land (USA) NSP
extra|Celeste.Original.Soundtrack.FLAC
extra|Hades.II.Soundtrack.MP3
extra|Stardew.Valley.Save.Game.Completed
extra|Elden.Ring.Cheat.Engine.Table
demo|Pikmin 4 Demo NSP
demo|Xenoblade.Chronicles.Trial
"""

_TOKEN = re.compile(r"[a-z]+|\d+")
_SWITCH_TID = re.compile(r"\b0100[0-9a-f]{9}([0-9a-f]{3})\b", re.I)

# Only these words reach the model. Game names, release groups and platform
# words say nothing about what kind of release a title is, and with a corpus
# this small the model would learn them as noise ("RUNE" means update).
CUES = frozenset("""
update patch hotfix tu
dlc addon add on expansion season pass upgrade booster pack bundle
crack crackfix fix only loader emu steam online repair
demo trial beta preview playtest test technical network build
ost soundtrack flac mp artbook manual guide strategy pdf scan trainer
cheat engine table save completed percent official original
edition complete goty deluxe ultimate premium remastered definitive
repack nsp xci usa europe japan disc final cut
""".split())


def tokens(title: str) -> list[str]:
    """The signal words of a release title, plus a few structural tokens.

    A title with none of them gets ``<plain>``: a bare name, usually with a
    group or a region, which is the shape of the game itself.
    """
    text = str(title or "")
    out: list[str] = []
    for tid in _SWITCH_TID.findall(text):
        tail = tid.lower()
        out.append("<tid-base>" if tail == "000" else "<tid-update>" if tail == "800" else "<tid-dlc>")
    words = [w for w in _TOKEN.findall(text.lower()) if not w.isdigit()]
    out.extend(w for w in words if w in CUES)
    if re.search(r"\bcusa\d+-patch\b", text, re.I):
        out.append("<ps-patch>")
    if re.search(r"\bcusa\d+-ac\b", text, re.I):
        out.append("<ps-addon>")
    if not out:
        out.append("<plain>")
    return out


class NaiveBayes:
    def __init__(self, rows: list[tuple[str, str]], alpha: float = 0.5):
        self.alpha = alpha
        self.labels = sorted({label for label, _ in rows})
        self.docs = Counter(label for label, _ in rows)
        self.words: dict[str, Counter] = {label: Counter() for label in self.labels}
        for label, title in rows:
            self.words[label].update(tokens(title))
        self.vocab = set().union(*self.words.values())
        self.totals = {label: sum(c.values()) for label, c in self.words.items()}

    def scores(self, title: str) -> dict[str, float]:
        toks = [t for t in tokens(title) if t in self.vocab]
        n = sum(self.docs.values())
        v = len(self.vocab)
        logs = {}
        for label in self.labels:
            lp = math.log(self.docs[label] / n)
            denom = self.totals[label] + self.alpha * v
            for tok in toks:
                lp += math.log((self.words[label][tok] + self.alpha) / denom)
            logs[label] = lp
        top = max(logs.values())
        exp = {label: math.exp(lp - top) for label, lp in logs.items()}
        total = sum(exp.values())
        return {label: value / total for label, value in exp.items()}


def _rows() -> list[tuple[str, str]]:
    rows = []
    for line in _CORPUS.strip().splitlines():
        label, _, title = line.partition("|")
        if label not in LABELS:
            raise ValueError(f"unknown label {label!r} in the classifier corpus")
        rows.append((label, title))
    return rows


MODEL = NaiveBayes(_rows())


def classify(title: str) -> dict:
    """{label, confidence} for one release title.

    A title with no word the model knows reads as ``game`` with confidence
    0, so the UI shows nothing for it.
    """
    if not any(t in MODEL.vocab for t in tokens(title)):
        return {"label": "game", "confidence": 0.0}
    scores = MODEL.scores(title)
    label = max(scores, key=lambda k: (scores[k], k == "game"))
    return {"label": label, "confidence": round(scores[label], 3)}
