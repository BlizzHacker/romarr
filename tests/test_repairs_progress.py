"""A repair's steps, read from its case's History (repairs.progress)."""
from romarr import repairs

OLD = "/romm/library/roms/snes/Star Ocean (Japan) (Translated).zip"
NEW = "/romm/library/roms/snes/Star Ocean (Japan) (En) (DeJap) (1.0).sfc"
H = "217a97e694fb916ad26c8a471f6c0e84"


def ev(kind, detail="", release="", at="2026-12-29T20:00:00+00:00", **more):
    return {"kind": kind, "detail": detail, "release": release, "at": at, **more}


def newest_first(*events):
    return list(reversed(events))


def steps(result):
    return {s["id"]: s for s in result["stages"]}


def statuses(result):
    return [s["status"] for s in result["stages"]]


WANTED = ev("wanted", f"replacement for {OLD}; required RetroAchievements hashes: {H}; patched from a clean base")


def test_an_untouched_case_waits_for_a_choice():
    out = repairs.progress([], state="open")
    assert [s["id"] for s in out["stages"]] == list(repairs.STAGES)
    assert statuses(out) == ["pending"] * 5
    assert steps(out)["request"]["summary"] == "Choose a release"
    assert out["current"] == "" and out["outcome"] is None


def test_a_request_is_searching():
    out = repairs.progress(newest_first(WANTED), state="requested")
    assert statuses(out)[:2] == ["done", "active"]
    assert out["current"] == "find"
    request = steps(out)["request"]
    assert request["detail"] == (f"Requested a replacement for Star Ocean (Japan) (Translated).zip. "
                                 f"Only a file with the RetroAchievements hash {H} is accepted.")
    assert request["raw"] == WANTED["detail"], "the History text stays available"
    assert steps(out)["verify"]["label"] == "Patch and Verify", "a patched release says so"


def test_a_request_older_than_the_log_still_reads_as_on_wanted():
    out = repairs.progress([], state="requested")
    assert statuses(out)[:2] == ["done", "active"]


def test_a_search_that_finds_nothing_stops_at_find():
    out = repairs.progress(newest_first(
        WANTED, ev("failed", "no usable release among 1 result(s); 1 is on the blocklist")), state="requested")
    assert statuses(out) == ["done", "failed", "pending", "pending", "pending"]
    assert out["outcome"]["stage"] == "find" and out["outcome"]["status"] == "failed"
    assert out["outcome"]["message"] == ("The search returned 1 result(s), but none is a release this "
                                         "repair can use; 1 of them on the blocklist.")
    assert "Show Releases" in out["outcome"]["hint"]
    assert out["current"] == "find"


def test_a_wrong_hash_stops_at_verify_and_says_the_release_was_blocklisted():
    out = repairs.progress(newest_first(
        WANTED, ev("grabbed", release="Final Fantasy VI Advance (E) (M6)", indexer="hub:archive-org"),
        ev("failed", "copy/extraction or publication failed: RetroAchievements hash "
                     "65c1ce9257960895ab5f81d4e9699fe7 is not one this request requires."),
        ev("ignored", "blocklisted -- download import-failed", release="Final Fantasy VI Advance (E) (M6)"),
    ), state="requested")
    assert statuses(out) == ["done", "done", "done", "failed", "pending"]
    find = steps(out)["find"]
    assert find["summary"] == "Final Fantasy VI Advance (E) (M6)"
    assert find["detail"] == "Found Final Fantasy VI Advance (E) (M6) on hub:archive-org."
    verify = steps(out)["verify"]
    assert verify["detail"].startswith("The file's RetroAchievements hash, 65c1ce9257960895ab5f81d4e9699fe7, "
                                       "is not the release's, so it was refused.")
    assert "Final Fantasy VI Advance (E) (M6) was blocklisted" in verify["detail"]
    assert "was blocklisted" in out["outcome"]["message"]
    assert steps(out)["download"]["summary"] == "Downloaded"


def test_a_damaged_download_retries_then_the_repair_finishes():
    events = [WANTED, ev("grabbed", release="Star Ocean (Japan)"),
              ev("failed", "the download arrived damaged (ZIP end-of-central-directory record missing); "
                           "fetching it again (attempt 1 of 2)")]
    retrying = repairs.progress(newest_first(*events), state="requested")
    assert steps(retrying)["download"]["status"] == "warn"
    assert retrying["outcome"]["status"] == "warn" and "tries again by itself" in retrying["outcome"]["hint"]
    assert steps(retrying)["download"]["detail"] == (
        "The download arrived damaged (ZIP end-of-central-directory record missing). "
        "ROMarr is fetching it again (attempt 1 of 2).")
    done = repairs.progress(newest_first(
        *events,
        ev("patched", "Clean base d686ba6df942084216393ada009126dc patched with Star Ocean (Japan) (En) (v1.0) "
                      "(DeJap).bps from https://github.com/RetroAchievements/RAPatches/raw/main/x.zip"),
        ev("imported", f"{NEW} (extracted) archive members require extraction"),
        ev("cleaned", f"removed RomM's entry for Star Ocean (Japan) (Translated).zip, replaced by a verified file"),
        ev("replaced", f"{OLD} replaced by {NEW}"),
    ), state="requested")
    assert statuses(done) == ["done"] * 5 and done["outcome"] is None
    assert steps(done)["download"]["summary"] == "Downloaded after a retry"
    assert steps(done)["verify"]["summary"] == "Patched"
    assert steps(done)["replace"]["detail"] == (
        "Deleted Star Ocean (Japan) (Translated).zip. The library now has Star Ocean (Japan) (En) (DeJap) "
        "(1.0).sfc. RomM's entry for the old file was removed.")


def test_patching_a_file_in_the_library_needs_no_search():
    out = repairs.progress(newest_first(
        ev("patched", "Your file Game (USA).zip patched with Game (USA) (Fix).bps from https://example/x"),
        ev("imported", "manual import (unknown): /roms/gg/Game (USA) (Fix).gg (copy) ; RetroAchievements hash: x"),
        ev("replaced", "/roms/gg/Game (USA).zip replaced by /roms/gg/Game (USA) (Fix).gg"),
    ), state="requested")
    assert statuses(out) == ["done", "skipped", "skipped", "done", "done"]
    assert steps(out)["request"]["summary"] == "Approved"
    assert steps(out)["verify"]["label"] == "Patch and Verify"


def test_only_the_newest_attempt_counts():
    out = repairs.progress(newest_first(
        WANTED, ev("failed", "no usable release among 3 result(s)"), WANTED), state="requested")
    assert statuses(out)[:2] == ["done", "active"] and out["outcome"] is None


def test_a_new_download_clears_an_earlier_failure():
    out = repairs.progress(newest_first(
        WANTED, ev("grabbed", release="A"), ev("failed", "already in the library (gba: gba/A (Europe).gba)"),
        ev("grabbed", release="B")), state="requested")
    assert statuses(out) == ["done", "done", "active", "pending", "pending"]
    assert out["outcome"] is None and out["current"] == "download"


def test_an_unknown_failure_stops_the_step_the_repair_had_reached():
    out = repairs.progress(newest_first(WANTED, ev("grabbed", release="A"), ev("failed", "something odd")),
                           state="requested")
    assert steps(out)["download"]["status"] == "failed"
    assert steps(out)["download"]["detail"] == "Something odd."


def test_a_failed_retirement_stops_at_replace():
    out = repairs.progress(newest_first(
        WANTED, ev("grabbed", release="A"), ev("imported", "/r/A.sfc"),
        ev("failed", "/r/old.zip was not retired: the replacement request changed")), state="requested")
    assert statuses(out) == ["done", "done", "done", "done", "failed"]
    assert "old one was kept" in out["outcome"]["hint"]


def test_a_supported_copy_beside_the_file_asks_for_a_choice():
    out = repairs.progress([], state="both-present")
    assert statuses(out) == ["skipped"] * 4 + ["warn"]
    assert "Remove the Unsupported Copy" in out["outcome"]["message"]
    assert out["current"] == "replace"


def test_a_confirmed_case_has_every_step_done():
    out = repairs.progress(newest_first(WANTED), state="confirmed")
    assert statuses(out) == ["done"] * 5 and out["outcome"] is None and out["current"] == ""


def test_malformed_events_are_ignored():
    out = repairs.progress([None, "x", {"kind": 3}], state="open")
    assert statuses(out) == ["pending"] * 5


def test_no_results_are_said_plainly():
    out = repairs.progress(newest_first(WANTED, ev("failed", "no usable release among 0 result(s)")),
                           state="requested")
    assert out["outcome"]["message"] == "The search returned no results."


def test_an_ended_attempt_says_the_request_is_gone_and_how_to_try_again():
    out = repairs.progress(newest_first(WANTED, ev("failed", "no usable release among 4 result(s)")),
                           state="open")
    request = steps(out)["request"]
    assert request["summary"] == "No longer on Wanted"
    assert request["detail"].endswith("The request is no longer on Wanted.")
    assert "searches again on its schedule" not in out["outcome"]["hint"]
    assert out["outcome"]["hint"] == ("Show Releases lists what your sources return for this game. "
                                      "Select Repair With This Release to try again.")
    waiting = repairs.progress(newest_first(WANTED), state="open")
    assert statuses(waiting) == ["done"] + ["pending"] * 4, "nothing runs once the request is gone"


def test_a_repair_older_than_history_claims_no_route():
    out = repairs.progress([], state="confirmed")
    assert [s["summary"] for s in out["stages"]] == ["Done"] * 4 + ["Repaired"]
    assert "no longer has" in steps(out)["download"]["detail"]


# -- #907 review ------------------------------------------------------------------

def test_the_attempt_start_is_found_after_many_retries():
    failures = [ev("failed", "no usable release among 2 result(s)") for _ in range(25)]
    out = repairs.progress(newest_first(WANTED, *failures), state="open")
    assert steps(out)["request"]["summary"] == "No longer on Wanted"
    assert out["outcome"]["hint"].endswith("Select Repair With This Release to try again.")


def test_patch_mode_is_the_requests_not_the_top_releases():
    unpatched = ev("wanted", f"replacement for {OLD}; required RetroAchievements hashes: {H}")
    out = repairs.progress(newest_first(unpatched), state="requested", patched=True)
    assert steps(out)["verify"]["label"] == "Verify"
    assert steps(repairs.progress([], state="open", patched=True))["verify"]["label"] == "Patch and Verify"


def test_a_failed_deletion_after_patching_in_place_stops_at_replace():
    out = repairs.progress(newest_first(
        ev("patched", "Your file Game (USA).zip patched with Fix.bps from https://example/x"),
        ev("failed", "/roms/gg/Game (USA).zip could not delete it: Permission denied")), state="open")
    assert statuses(out) == ["done", "skipped", "skipped", "done", "failed"]


def test_a_download_kept_for_a_retry_says_how_to_retry_it():
    out = repairs.progress(newest_first(
        WANTED, ev("grabbed", release="Base (Japan)"),
        ev("failed", "RetroAchievements could not be reached for the patch; the download is kept for a retry.")),
        state="requested")
    assert out["outcome"]["status"] == "failed" and steps(out)["verify"]["status"] == "failed"
    assert "Queue → Retry" in out["outcome"]["hint"] and "by itself" in out["outcome"]["hint"]
    assert "Nothing to do" not in out["outcome"]["hint"]


def test_an_ordinary_import_is_not_a_repair():
    out = repairs.progress(newest_first(ev("imported", "/roms/snes/Game (USA) (Rev 1).sfc (copy)")), state="open")
    assert statuses(out) == ["pending"] * 5 and out["current"] == ""
    assert steps(out)["request"]["summary"] == "Choose a release"


def test_a_supported_copy_after_a_failed_search_opens_on_replace():
    out = repairs.progress(newest_first(WANTED, ev("failed", "no usable release among 1 result(s)")),
                           state="both-present")
    assert out["current"] == "replace" and out["outcome"]["stage"] == "replace"
    assert steps(out)["find"]["status"] == "skipped", "the old search no longer matters"


def test_a_kept_download_that_imports_on_retry_moves_on_to_replace():
    out = repairs.progress(newest_first(
        WANTED, ev("grabbed", release="Base (Japan)"),
        ev("failed", "RetroAchievements could not be reached for the patch; the download is kept for a retry."),
        ev("patched", "Clean base x patched with Fix.bps from https://example/x"),
        ev("imported", "/roms/snes/Game (En).sfc (copy)")), state="requested")
    assert out["outcome"] is None and out["current"] == "replace"
    assert steps(out)["verify"]["status"] == "done" and "Queue" not in steps(out)["verify"]["detail"]
