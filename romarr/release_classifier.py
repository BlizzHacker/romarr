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

It never adds to a score. Selection reads it in one place only: between
releases the rules scored exactly the same, it prefers the one whose kind
matches what was asked for, when the model is at least ``TIE_CONFIDENCE``
sure (``tie_rank``). A score difference always wins.
"""

from __future__ import annotations

import math
import re
from collections import Counter

LABELS = ("game", "update", "dlc", "crack", "demo", "extra")
MIN_CONFIDENCE = 0.6
# How sure the model must be before it may break a tie between two releases
# the rules scored the same.
TIE_CONFIDENCE = 0.8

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
game|Hades.II.Early.Access.v0.9.1-TENOKE
game|Palworld.Early.Access.v0.3.4-RUNE
game|Enshrouded.Early.Access-P2P
game|Resident.Evil.4.Gold.Edition-EMPRESS
game|Death.Stranding.Directors.Cut-GOG
game|Skyrim.Anniversary.Edition-CODEX
game|Divinity.Original.Sin.2.Definitive.Edition-GOG
game|Halo.The.Master.Chief.Collection-HOODLUM
game|Super.Smash.Bros.Ultimate.[01006A800016E000][v0].NSP
game|The.Last.of.Us.Part.I.Remake-FitGirl.Repack
update|Hades.II.Update.v0.9.2-TENOKE
update|Palworld.Update.v0.3.5.Hotfix-RUNE
update|Super.Smash.Bros.Ultimate.[01006A800016E800][v131072].Update.NSP
update|Cyberpunk.2077.Patch.2.13-GOG
update|No.Mans.Sky.Update.v5.11-RUNE
update|Elden.Ring.Regulation.Update.v1.14-RUNE
update|Divinity.Original.Sin.2.Definitive.Edition.Update.v3-GOG
update|Skyrim.Anniversary.Edition.Update.v1.6.1170-CODEX
update|Resident.Evil.4.Gold.Edition.Update.v1.05-EMPRESS
dlc|Super.Smash.Bros.Ultimate.Fighters.Pass.DLC.Pack.NSP
dlc|Monster.Hunter.Rise.Sunbreak.Expansion.DLC-EMPRESS
dlc|Street.Fighter.6.Character.Pass.DLC-RUNE
dlc|Sims.4.Expansion.Pack.DLC.Unlocker
dlc|Persona.3.Reload.Expansion.Pass.DLC
dlc|Zelda.Hyrule.Warriors.Season.Pass.DLC.NSP
crack|Starfield.Steamworks.Fix-ONLINE
crack|Monster.Hunter.Rise.Crackfix.v2-EMPRESS
crack|Palworld.Online.Fix.v3-ONLINE
crack|Elden.Ring.Bypass.Loader.Only
crack|Cyberpunk.2077.NoDVD.Crack.Only-RUNE
demo|Metaphor.ReFantazio.Prologue.Demo-RUNE
demo|Monster.Hunter.Wilds.Open.Beta.Test
demo|Black.Myth.Wukong.Benchmark.Tool
demo|Street.Fighter.6.Closed.Beta.Build
extra|Hollow.Knight.Digital.Artbook.and.Wallpapers
extra|Final.Fantasy.VII.Rebirth.Mini.Soundtrack.FLAC
extra|Cyberpunk.2077.Official.Guide.PDF
extra|Baldur.Gate.3.Save.Editor.Trainer
game|Lies.of.P-RUNE
game|Alan.Wake.2.Deluxe.Edition-RUNE
game|Armored.Core.VI.Fires.of.Rubicon-RUNE
game|Sea.of.Stars-GOG
game|Balatro.v1.0.1-GOG
game|Dave.the.Diver-TENOKE
game|Pizza.Tower-GOG
game|Hi-Fi.Rush-FLT
game|Octopath.Traveler.II-RUNE
game|Lethal.Company-P2P
game|Manor.Lords.Early.Access-P2P
game|Satisfactory-RUNE
game|Prince.of.Persia.The.Lost.Crown-RUNE
game|Dragons.Dogma.2-FitGirl.Repack
game|Final.Fantasy.XVI.Complete.Edition-RUNE
game|Silent.Hill.2.Remake-RUNE
game|Star.Wars.Outlaws-RUNE
game|Space.Marine.2-DODI.Repack
game|Pokemon Scarlet [0100A3D008C5C000][v0] (XCI)
game|Super Mario Bros Wonder [010015100B514000][v0] NSP
game|Fire Emblem Engage [0100A6301214E000][v0] NSP
game|Sonic Mania (Europe) NSP
game|Castlevania Symphony of the Night (USA)
game|Metal Gear Solid (USA) (Disc 2)
game|Gran Turismo 2 (Europe) (En,Fr,De,Es,It)
game|EarthBound (USA)
game|Secret of Mana (Japan)
game|Gears.of.War.4-CODEX
game|Ori.and.the.Will.of.the.Wisps.Definitive.Edition-GOG
game|Mass.Effect.Legendary.Edition-FitGirl.Repack
update|Lies.of.P.Update.v1.5.0.0-RUNE
update|Alan.Wake.2.Update.v1.2.8-RUNE
update|Armored.Core.VI.Patch.v1.07-RUNE
update|Balatro.Update.v1.0.1g-GOG
update|Satisfactory.Update.v1.0.1.3-RUNE
update|Dragons.Dogma.2.Update.v1.0.0.3-RUNE
update|Pokemon Scarlet [0100A3D008C5C800][v393216] Update NSP
update|Super Mario Bros Wonder [010015100B514800][v65536] Update
update|Fire Emblem Engage Update 2.0.0 NSP
update|Space.Marine.2.Patch.4.0-RUNE
update|Final.Fantasy.XVI.Hotfix.v1.03-RUNE
update|Halo.Infinite.Title.Update.TU9-XBOX
update|Forza Horizon 5 Update 1.649 CUSA12345-patch
update|Manor.Lords.Update.v0.8.024-P2P
update|Star.Wars.Outlaws.Update.v1.4.0-RUNE
update|Silent.Hill.2.Remake.Update.v1.06-RUNE
update|Sonic.Frontiers.Update.v1.41-RUNE
update|Gran Turismo 7 Update v1.53 PS5 patch
dlc|Lies.of.P.Overture.DLC-RUNE
dlc|Alan.Wake.2.Night.Springs.Expansion-RUNE
dlc|Armored.Core.VI.Regulation.Pack.DLC
dlc|Pokemon Scarlet The Hidden Treasure of Area Zero [0100A3D008C5D001] DLC NSP
dlc|Fire Emblem Engage Expansion Pass [0100A6301214F001] DLC
dlc|Final.Fantasy.XVI.The.Rising.Tide.DLC-RUNE
dlc|Dragons.Dogma.2.Character.Pack.DLC-RUNE
dlc|Space.Marine.2.Season.Pass.DLC
dlc|Star.Wars.Outlaws.Wild.Card.DLC-RUNE
dlc|Mass.Effect.Legendary.Edition.DLC.Bundle
dlc|Forza.Horizon.5.Expansion.Bundle.DLC
dlc|Mario Kart 8 Deluxe Booster Course Pass Wave 6 DLC
dlc|Destiny.2.The.Final.Shape.Add-On
dlc|Diablo.IV.Vessel.of.Hatred.Expansion-RUNE
crack|Lies.of.P.Crack.Only-RUNE
crack|Alan.Wake.2.Crackfix-RUNE
crack|Dragons.Dogma.2.Crack.Fix-RUNE
crack|Silent.Hill.2.Remake.Bypass.Crack.Only
crack|Space.Marine.2.Online.Fix-ONLINE
crack|Star.Wars.Outlaws.Steam.Emu.Fix
crack|Satisfactory.Steamworks.Fix-ONLINE
crack|Final.Fantasy.XVI.Crack.Only-RUNE
crack|Armored.Core.VI.Online.Fix.Repair
crack|Manor.Lords.Crackfix-P2P
demo|Lies.of.P.Demo-RUNE
demo|Armored.Core.VI.Network.Test
demo|Dragons.Dogma.2.Character.Creator.Demo
demo|Final.Fantasy.VII.Rebirth.Demo PS5
demo|Pokemon Scarlet Trial NSP
demo|Octopath.Traveler.II.Prologue.Demo-RUNE
demo|Satisfactory.Experimental.Playtest.Build
demo|Space.Marine.2.Closed.Beta.Test
demo|Silent.Hill.2.Remake.Preview.Build
demo|Sonic.Frontiers.Demo
demo|Star.Wars.Outlaws.Open.Beta
demo|Balatro.Demo-GOG
extra|Lies.of.P.Original.Soundtrack.FLAC
extra|Alan.Wake.2.Soundtrack.MP3
extra|Armored.Core.VI.Artbook.PDF
extra|Sea.of.Stars.OST.FLAC
extra|Balatro.Soundtrack.FLAC
extra|Satisfactory.Save.Game.Completed
extra|Dragons.Dogma.2.Trainer.+30-FLiNG
extra|Silent.Hill.2.Remake.Trainer.+18-FLiNG
extra|Final.Fantasy.XVI.Cheat.Engine.Table
extra|Pokemon Scarlet Official Strategy Guide PDF
extra|Castlevania Symphony of the Night Manual (Scan)
extra|Space.Marine.2.Digital.Artbook.and.Wallpapers
extra|Mass.Effect.Legendary.Edition.Save.Editor
"""

_TOKEN = re.compile(r"[a-z]+|\d+")
_SWITCH_TID = re.compile(r"\b0100[0-9a-f]{9}([0-9a-f]{3})\b", re.I)

# Only these words reach the model. Game names, release groups and platform
# words say nothing about what kind of release a title is, and with a corpus
# this small the model would learn them as noise ("RUNE" means update).
CUES = frozenset("""
update patch hotfix tu regulation
dlc addon add on expansion season pass upgrade booster pack bundle unlocker character fighters
crack crackfix fix only loader emu steam steamworks online repair bypass nodvd
demo trial beta preview playtest test technical network build prologue benchmark open closed
ost soundtrack flac mp artbook wallpapers manual guide strategy pdf scan trainer
cheat engine table save completed percent official original editor mini digital
edition complete goty deluxe ultimate premium remastered definitive gold anniversary directors cut remake early access collection
repack nsp xci usa europe japan disc final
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


def wanted_kind(wanted: str) -> str:
    """What kind of release a wanted title asks for: ``game`` unless the
    title itself plainly names an update, DLC, demo and so on."""
    out = classify(wanted)
    return out["label"] if out["confidence"] >= TIE_CONFIDENCE else "game"


def tie_rank(title: str, want: str = "game") -> int:
    """0 when a release looks like the kind that was asked for, else 1.

    Only for ordering releases whose scores are equal: a release reads as
    another kind only when the model is at least ``TIE_CONFIDENCE`` sure, so
    an unsure model never reorders anything.
    """
    out = classify(title)
    if out["confidence"] < TIE_CONFIDENCE:
        return 0
    return int(out["label"] != want)
