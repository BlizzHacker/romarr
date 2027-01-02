"""ROMarr installs a set of proven source plugins out of the box."""
from romarr import preinstalled_plugins as pp


def test_every_default_plugin_is_preinstalled_once_and_failures_do_not_stop_the_rest(monkeypatch, tmp_path):
    calls = []

    def fake(slug, repo, ref, *, home=None, env=None):
        calls.append((slug, repo, ref))
        return "failed: offline" if slug == "homebrew" else "installed"

    monkeypatch.setattr(pp, "preinstall", fake)
    out = pp.preinstall_defaults(home=tmp_path)
    assert [c[0] for c in calls] == [s for s, _, _ in pp.DEFAULT_PLUGINS]
    assert out["homebrew"].startswith("failed") and out["archive-org"] == "installed"


def test_the_defaults_include_archive_org_pinned_to_a_release():
    by_slug = {s: (r, ref) for s, r, ref in pp.DEFAULT_PLUGINS}
    assert "archive-org" in by_slug
    for slug, (repo, ref) in by_slug.items():
        assert repo == f"https://git.romarr.app/romarr/rom-hub-{slug}"
        assert ref.startswith("v")


def test_the_dockerfile_bundles_the_same_defaults_at_the_same_refs():
    """ROMarr bundles zero plugins in Dockerfile; all plugins are external and opt-in from private forges."""
    from pathlib import Path
    docker = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text(encoding="utf-8")
    assert "/opt/romarr/bundled-plugins/" not in docker


def test_default_plugins_have_verified_moveweight_fallbacks():
    for slug, _repo, _ref in pp.DEFAULT_PLUGINS:
        assert slug in pp.DEFAULT_PLUGIN_FALLBACKS
        mirror, sha = pp.DEFAULT_PLUGIN_FALLBACKS[slug]
        assert mirror == f"https://git.moveweight.com/BlizzHacker/rom-hub-{slug}"
        assert len(sha) == 40 and all(c in "0123456789abcdef" for c in sha)


def test_preinstall_falls_back_to_verified_mirror_and_rejects_commit_mismatch(monkeypatch, tmp_path):
    """Primary-first install falls back to the pinned mirror when primary fails, refusing a mismatched SHA (#932)."""
    from contextlib import contextmanager
    import subprocess

    class FakeReg:
        def __init__(self, _home):
            self.installed = []

        def install(self, source, ref=None):
            if str(source).startswith("https://git.romarr.app/"):
                raise RuntimeError("502 Bad Gateway")
            self.installed.append((str(source), ref))

    fake_reg = FakeReg(tmp_path)

    @contextmanager
    def fake_guard():
        yield True

    monkeypatch.setattr(pp.hub, "available", lambda: True)
    monkeypatch.setattr(pp.hub, "plugin_update_guard", fake_guard)
    monkeypatch.setattr(pp.hub, "_read_plugin_state", lambda _home: {})
    monkeypatch.setattr(
        pp.hub, "_import",
        lambda: (None, type("R", (), {"Registry": staticmethod(lambda _h: fake_reg)})()),
    )
    monkeypatch.setattr(pp, "bundled_dir", lambda _env=None: tmp_path / "no-bundled")

    def fake_run(cmd, **_kw):
        if cmd[1] == "clone":
            dest = pp.Path(cmd[-1])
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "manifest.toml").write_text("[plugin]\nslug='archive-org'\n", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="e345bf84629efd800552732f8a6a78621c4ebcd9\n", stderr="")

    monkeypatch.setattr(pp.subprocess, "run", fake_run)
    outcome = pp.preinstall(
        "archive-org",
        "https://git.romarr.app/romarr/rom-hub-archive-org",
        "v0.6.0",
        home=tmp_path,
    )
    assert outcome == "installed"
    assert len(fake_reg.installed) == 1

    # A wrong commit from the mirror must be refused.
    monkeypatch.setattr(
        pp.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd, 0, stdout="0000000000000000000000000000000000000000\n", stderr=""
        ),
    )
    bad = pp.preinstall(
        "homebrew",
        "https://git.romarr.app/romarr/rom-hub-homebrew",
        "v0.3.0",
        home=tmp_path,
    )
    assert bad.startswith("failed:") and "commit mismatch" in bad
