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
