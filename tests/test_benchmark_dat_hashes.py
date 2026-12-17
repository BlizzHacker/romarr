import json

from scripts import benchmark_dat_hashes as bench


def test_two_workers_match_single_on_explicit_fixture(tmp_path, capsys):
    a = tmp_path / 'private-fixture.nes'
    a.write_bytes(b'NES\x1a' + b'\x00' * 12 + b'A' * 1024)
    b = tmp_path / 'other-private-fixture.gb'
    b.write_bytes(b'B' * 512)
    assert bench.main(['--json', '--pairs', '2', str(a), str(b)]) == 0
    stdout, stderr = capsys.readouterr()
    result = json.loads(stdout)
    assert result['files'] == 2
    assert result['bytes'] == 1552
    assert result['hash_variants_match']
    assert [p['workers'] for p in result['passes']] == [1, 2, 2, 1]
    assert 'private-fixture' not in stdout + stderr


def test_reject_duplicate_and_archive_without_path_in_report(tmp_path, capsys):
    p = tmp_path / 'private.bin'
    p.write_bytes(b'A')
    assert bench.main([str(p), str(p)]) == 1
    assert bench.main([str(tmp_path / 'private.zip')]) == 1
    assert str(tmp_path) not in capsys.readouterr().err


def test_scheduler_keeps_at_most_two_futures_in_flight(monkeypatch):
    from concurrent.futures import Future

    active = set()
    peak = 0

    class FakeExecutor:
        def __init__(self, max_workers):
            assert max_workers == 2

        def submit(self, fn, row):
            nonlocal peak
            future = Future()
            future.set_result(({"id": row},))
            active.add(future)
            peak = max(peak, len(active))
            assert len(active) <= 2
            return future

        def shutdown(self, *, cancel_futures):
            assert cancel_futures
            assert not active

    def fake_wait(pending, *, return_when):
        assert set(pending) == active
        future = next(iter(pending))
        active.remove(future)
        return {future}, active

    monkeypatch.setattr(bench, "ThreadPoolExecutor", FakeExecutor)
    monkeypatch.setattr(bench, "wait", fake_wait)
    results, _ = bench.run(list(range(8)), 2, 8, False)
    assert results == [({"id": i},) for i in range(8)]
    assert peak == 2


def test_mismatched_variant_fails_without_success_json(tmp_path, monkeypatch, capsys):
    fixture = tmp_path / "fixture.bin"
    fixture.write_bytes(b"A")
    calls = iter([({"sha1": "same"}, {"crc": "first"}),
                  ({"sha1": "same"}, {"crc": "second"})])
    monkeypatch.setattr(bench, "file_hash_variants", lambda path: next(calls))
    assert bench.main(["--json", "--pairs", "1", str(fixture)]) == 1
    output = capsys.readouterr()
    assert not output.out
    assert "hash mismatch" in output.err


def test_fixture_mutation_during_hash_fails(tmp_path, monkeypatch, capsys):
    fixture = tmp_path / "fixture.bin"
    fixture.write_bytes(b"A")
    original = bench.file_hash_variants

    def change_after_read(path):
        known = original(path)
        path.write_bytes(b"fixture changed")
        return known

    monkeypatch.setattr(bench, "file_hash_variants", change_after_read)
    assert bench.main(["--json", "--pairs", "1", str(fixture)]) == 1
    output = capsys.readouterr()
    assert not output.out
    assert "changed fixture" in output.err
