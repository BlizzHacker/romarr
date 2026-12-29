"""Automatic ROM Revision & Quality Upgrade Engine (pure *arr quality cutoffs for games).

Parses No-Intro and Redump release tags (`Proto`, `Beta`, `Demo`, `Sample`,
`Rev A`/`Rev 1`/`Rev 2`, `v1.0`/`v1.1`, bad-dump `[b]`) to rank releases
deterministically and identify concrete upgrade opportunities across a library.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Mapping

# Higher tier number = better release quality
TIER_BAD_DUMP = 10
TIER_SAMPLE_DEMO = 20
TIER_PROTO = 30
TIER_BETA = 40
TIER_UNLICENSED = 50
TIER_RETAIL = 100

_BAD_RE = re.compile(r"\[b\d*\]|\(bad\b", re.IGNORECASE)
_DEMO_RE = re.compile(r"\((?:demo|sample|kiosk|promo|trial)\b[^)]*\)", re.IGNORECASE)
_PROTO_RE = re.compile(r"\((?:proto(?:type)?|debug)\b[^)]*\)", re.IGNORECASE)
_BETA_RE = re.compile(r"\((?:beta|alpha|prerelease)\b[^)]*\)", re.IGNORECASE)
_UNL_RE = re.compile(r"\((?:unl|unlicensed|pirate)\)", re.IGNORECASE)
_REV_NUM_RE = re.compile(r"\(rev\s*(\d+)\)", re.IGNORECASE)
_REV_ALPHA_RE = re.compile(r"\(rev\s*([a-z])\)", re.IGNORECASE)
_VER_RE = re.compile(r"\(v(\d+)(?:\.(\d+))?(?:\.(\d+))?\)", re.IGNORECASE)


@dataclass(frozen=True)
class ReleaseQuality:
    title: str
    base_title: str
    tier: int
    tier_label: str
    revision: tuple[int, ...]
    revision_label: str

    def rank_key(self) -> tuple[int, tuple[int, ...]]:
        return (self.tier, self.revision)

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "base_title": self.base_title,
            "tier": self.tier,
            "tier_label": self.tier_label,
            "revision": list(self.revision),
            "revision_label": self.revision_label,
        }


def normalize_base_title(name: str) -> str:
    """Strip extension and parenthetical/bracket tags in linear O(n) time.

    A parenthetical before the region group is part of the title and is
    kept, using the same rule as `dat.base_title`, so Library Doctor and
    Collections agree on what one game is (#509).
    """
    from .dat import title_end
    raw = str(name or "").strip()[:512]
    dot = raw.rfind(".")
    stem = raw[:dot] if (dot > 0 and 1 <= len(raw) - dot - 1 <= 5 and raw[dot + 1:].isalnum()) else raw
    end = title_end(stem)
    prefix = ""
    if end > 0:
        prefix, stem = " ".join(stem[:end].split()).lower(), stem[end:]
    out: list[str] = []
    depth = 0
    for ch in stem:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            if depth > 0:
                depth -= 1
        elif depth == 0:
            out.append(ch)
    rest = " ".join("".join(out).split()).lower()
    return " ".join(part for part in (prefix, rest) if part)


def classify_release(name: str) -> ReleaseQuality:
    """Classify a ROM filename/title into its quality tier and revision tuple."""
    raw = str(name or "").strip()
    base = normalize_base_title(raw)

    if _BAD_RE.search(raw):
        tier, label = TIER_BAD_DUMP, "bad-dump"
    elif _DEMO_RE.search(raw):
        tier, label = TIER_SAMPLE_DEMO, "demo"
    elif _PROTO_RE.search(raw):
        tier, label = TIER_PROTO, "prototype"
    elif _BETA_RE.search(raw):
        tier, label = TIER_BETA, "beta"
    elif _UNL_RE.search(raw):
        tier, label = TIER_UNLICENSED, "unlicensed"
    else:
        tier, label = TIER_RETAIL, "retail"

    rev: tuple[int, ...] = (0,)
    rev_label = "original"
    m_num = _REV_NUM_RE.search(raw)
    m_alpha = _REV_ALPHA_RE.search(raw)
    m_ver = _VER_RE.search(raw)
    if m_num:
        n = int(m_num.group(1))
        rev = (n,)
        rev_label = f"Rev {n}"
    elif m_alpha:
        ch = m_alpha.group(1).upper()
        rev = (ord(ch) - ord("A") + 1,)
        rev_label = f"Rev {ch}"
    elif m_ver:
        parts = [int(p) for p in m_ver.groups() if p is not None]
        while len(parts) > 1 and parts[-1] == 0:
            parts.pop()
        rev = tuple(parts)
        rev_label = "v" + ".".join(str(x) for x in parts)

    return ReleaseQuality(
        title=raw,
        base_title=base,
        tier=tier,
        tier_label=label,
        revision=rev,
        revision_label=rev_label,
    )


def _support_key(name) -> str:
    """Fold a release name for RetroAchievements matching: no ROM suffix, case, or extra spaces.

    Only a known ROM or archive suffix goes, so `Game (USA) v1.0` keeps its version.
    """
    from .replacement import without_suffix
    text = without_suffix(name)
    return " ".join(text.split()).casefold()


def compare_upgrade(current_name: str, candidate_name: str, *,
                    supported: Iterable[str] | None = None) -> dict:
    """Return whether `candidate_name` is a strict quality/revision upgrade over `current_name`.

    `supported` lists the release names RetroAchievements supports for the game.
    When given, support decides the answer: a release that keeps or gains
    achievements beats one that loses them, and names decide only when both
    or neither are supported.
    """
    cur = classify_release(current_name)
    cand = classify_release(candidate_name)
    is_upgrade = cand.rank_key() > cur.rank_key()
    reasons: list[str] = []
    if cand.tier > cur.tier:
        reasons.append(f"tier upgrade: {cur.tier_label} -> {cand.tier_label}")
    elif cand.tier == cur.tier and cand.revision > cur.revision:
        reasons.append(f"newer revision: {cur.revision_label} -> {cand.revision_label}")
    out = {
        "upgrade": is_upgrade,
        "reasons": reasons,
        "current": cur.to_dict(),
        "candidate": cand.to_dict(),
    }
    if supported is None:
        return out
    names = {_support_key(name) for name in supported}
    cur_ok = _support_key(current_name) in names
    cand_ok = _support_key(candidate_name) in names
    out["retroachievements"] = {"current": cur_ok, "candidate": cand_ok}
    if cur_ok != cand_ok:
        out["upgrade"] = cand_ok
        if cand_ok:
            reasons.insert(0, "RetroAchievements supports the candidate, not the current release")
        else:
            reasons.insert(0, "RetroAchievements supports the current release, not the candidate")
    return out


def support_key(game_id, library_id="") -> str:
    """The key of one library row in RetroAchievements support data.

    Backend game ids repeat across libraries, so the library is part of it.
    """
    game_id, library_id = str(game_id or ""), str(library_id or "")
    return f"{library_id}/{game_id}" if library_id else game_id


def scan_upgrade_candidates(games: Iterable[Mapping[str, object]], *,
                            retroachievements: Mapping[str, Mapping[str, object]] | None = None) -> dict:
    """Scan a library and report every game eligible for a retail or revision upgrade.

    `retroachievements` maps a row's `support_key` to whether its file is supported and the
    supported release names, best first. A supported file keeps its achievements
    and is not reported; an unsupported file with a supported release is reported
    with that first release as its target, even when its tier is retail.
    """
    opportunities: list[dict] = []
    by_tier: dict[str, int] = {}
    total = 0
    checked = 0
    supported_count = 0

    for g in games:
        title = str(g.get("file_name") or g.get("name") or g.get("title") or "").strip()
        if not title:
            continue
        total += 1
        q = classify_release(title)
        by_tier[q.tier_label] = by_tier.get(q.tier_label, 0) + 1
        ra = None
        if retroachievements is not None:
            ra = retroachievements.get(support_key(g.get("id"), g.get("library_id")))
        if ra is not None:
            checked += 1
            if ra.get("supported"):
                supported_count += 1
                continue
        releases = [str(r) for r in (ra.get("releases") or [])] if ra is not None else []
        target = releases[0] if releases else ""
        if q.tier >= TIER_RETAIL and not target:
            continue
        opportunity = {
            "id": str(g.get("id") or ""),
            "title": str(g.get("name") or title),
            "file_name": title,
            "platform": str(g.get("platform") or ""),
            "current_tier": q.tier_label,
            "current_revision": q.revision_label,
            "target_tier": "retail",
            "reason": f"Owned copy is {q.tier_label}; monitor for verified retail release",
        }
        if target:
            opportunity["target_release"] = target
            opportunity["target_tier"] = classify_release(target).tier_label
            opportunity["retroachievements"] = "unsupported"
            opportunity["reason"] = (
                "Owned copy is not RetroAchievements-supported; "
                f"{target} is supported and is the recommended release"
            )
        opportunities.append(opportunity)

    result = {
        "scanned": total,
        "upgradeable_count": len(opportunities),
        "tier_breakdown": by_tier,
        "opportunities": opportunities[:500],
    }
    if retroachievements is not None:
        result["retroachievements_checked"] = checked
        result["retroachievements_supported"] = supported_count
    return result
