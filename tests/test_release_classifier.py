"""The offline release classifier: a second opinion, never a score."""

import json
import shutil
import subprocess

import pytest

from romarr import release_classifier as rc
from romarr.ui import JS


@pytest.mark.parametrize("title,label", [
    ("Hollow.Knight.Silksong-RUNE", "game"),
    ("Doom.The.Dark.Ages-RUNE", "game"),
    ("Split.Fiction-FitGirl.Repack", "game"),
    ("Pokemon Legends Z-A [01001F5010DFA000][v0] (NSP)", "game"),
    ("Pokemon Legends Z-A [01001F5010DFA800][v65536] Update", "update"),
    ("Monster.Hunter.Wilds.Update.v1.011-RUNE", "update"),
    ("Kingdom.Come.Deliverance.II.Crack.Only", "crack"),
    ("Silent Hill f Demo", "demo"),
    ("Indiana.Jones.and.the.Great.Circle.DLC.Pack-RUNE", "dlc"),
    ("Elden.Ring.Nightreign.Soundtrack", "extra"),
])
def test_titles_it_has_not_seen(title, label):
    assert rc.classify(title)["label"] == label


def test_group_names_carry_no_signal():
    # The corpus has RUNE on games, updates, DLC and cracks alike; a bare
    # name from that group must still read as the game.
    out = rc.classify("Some.Brand.New.Game-RUNE")
    assert out["label"] == "game"
    assert out["confidence"] >= rc.MIN_CONFIDENCE


def test_leave_one_out_accuracy_stays_high():
    rows = rc._rows()
    right = 0
    for i, (label, title) in enumerate(rows):
        model = rc.NaiveBayes(rows[:i] + rows[i + 1:])
        scores = model.scores(title)
        right += max(scores, key=scores.get) == label
    assert right / len(rows) >= 0.9


def test_same_title_same_answer_and_empty_titles():
    assert rc.classify("Celeste-PLAZA") == rc.classify("Celeste-PLAZA")
    assert rc.classify("")["label"] == "game"
    assert rc.classify(None)["label"] == "game"


def test_every_corpus_label_is_known():
    assert {label for label, _ in rc._rows()} == set(rc.LABELS)


def _pill(kind):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    start = JS.index("function kindPill(")
    end = JS.index("RENDER.search=", start)
    esc = "const esc=s=>String(s==null?'':s).replace(/[&<>\"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;'}[c]));"
    src = esc + JS[start:end] + f"process.stdout.write(JSON.stringify(kindPill({json.dumps(kind)})));"
    return json.loads(subprocess.run([node, "-"], input=src, encoding="utf-8", capture_output=True, text=True, check=True).stdout)


def test_ui_shows_a_pill_only_when_sure_and_not_the_game():
    assert _pill({"label": "game", "confidence": 0.99}) == ""
    assert _pill({"label": "update", "confidence": 0.4}) == ""
    assert _pill(None) == ""
    assert "Update?" in _pill({"label": "update", "confidence": 0.9})
    assert "does not change the score" in _pill({"label": "demo", "confidence": 0.7})


def test_corpus_has_grown_past_two_hundred_titles():
    assert len(rc._rows()) >= 200


def test_tie_rank_needs_high_confidence():
    assert rc.tie_rank("Elden.Ring.Update.v1.12.3-RUNE") == 1
    assert rc.tie_rank("Elden.Ring-RUNE") == 0
    assert rc.tie_rank("Some Title") == 0, "an unsure model never reorders"
    assert rc.tie_rank("Elden.Ring.Shadow.of.the.Erdtree.DLC-RUNE", "dlc") == 0


def test_wanted_kind_reads_the_title_that_was_asked_for():
    assert rc.wanted_kind("Elden Ring") == "game"
    assert rc.wanted_kind("Elden Ring Shadow of the Erdtree DLC") == "dlc"


def _rel(title, size=1000):
    from romarr.selection import Release
    return Release(title=title, size=size, download_url="magnet:?xt=urn:btih:" + "a" * 40,
                   seeders=10, categories=(), indexer="x", protocol="torrent")


def test_best_release_breaks_only_equal_scores_by_kind(monkeypatch):
    from romarr import selection

    class Verdict:
        def __init__(self, points):
            self.points = points

    scores = {}
    monkeypatch.setattr(selection, "judge", lambda r, *a, **k: Verdict(scores[r.title]))
    game = _rel("Hollow.Knight-GOG", size=900)
    update = _rel("Hollow.Knight.Update.v1.5.78-GOG", size=100)
    # Equal scores: the smaller update would win on size; the classifier
    # puts the game first.
    scores.update({game.title: 50, update.title: 50})
    assert selection.best_release([update, game], "Hollow Knight") is game
    # A higher score always wins, whatever the classifier thinks.
    scores.update({game.title: 49})
    assert selection.best_release([update, game], "Hollow Knight") is update
    # Asked for the update itself, the update wins the tie.
    scores.update({game.title: 50})
    assert selection.best_release([game, update], "Hollow Knight Update") is update
