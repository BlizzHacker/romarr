"""Provider outages must not turn into persistent folder-cover misses."""
from unittest.mock import MagicMock

import pytest

from romarr import catalog_metadata as cm
from romarr import metadata
from romarr import retro_metadata as rm


@pytest.mark.parametrize("code,body,expected", [
    (429, b"", ("quota",)), (401, b"", ("auth",)), (500, b"", ("network",)),
    (200, b"bad", ("network",)), (200, b"{}", ("network",)), (200, b'{"games":[]}', ()),
])
def test_moby_checked(monkeypatch, code, body, expected):
    monkeypatch.setattr(cm, "_moby_scopes", [])
    response = MagicMock(status_code=code, headers={})
    response.__enter__.return_value = response
    response.iter_content.return_value = [body]
    get = MagicMock(return_value=response)
    monkeypatch.setattr(cm.requests, "get", get)
    chain = metadata.Metadata([{"type": "mobygames", "api_key": "test"}])
    assert chain.identify_checked(filename="Game.sfc", platform="snes")[1] == expected
    # Local spacing is not a spent daily allowance.
    assert chain.identify_checked(filename="Other.sfc", platform="snes")[1] == ("network",)
    get.assert_called_once()


def test_unavailable_launchbox(tmp_path):
    catalog = cm.LaunchBoxCatalog(tmp_path / "catalog.db")
    chain = metadata.Metadata([{"type": "launchbox"}], catalog)
    assert chain.identify_checked(filename="Game.sfc", platform="snes")[1] == ("network",)
    catalog.path.touch()  # no schema
    assert chain.identify_checked(filename="Game.sfc", platform="snes")[1] == ("network",)


@pytest.mark.parametrize("code,body,expected", [
    (429, "", ("quota",)), (403, "", ("auth",)), (0, "", ("network",)),
    (200, "{}", ("network",)), (404, "", ()), (200, '{"data":[]}', ()),
])
def test_grid_checked(monkeypatch, code, body, expected):
    catalog = MagicMock()
    catalog.lookup.return_value = metadata.GameInfo(title="Game", source="LaunchBox")
    monkeypatch.setattr(rm, "_fetch", lambda *_: (code, body))
    chain = metadata.Metadata([{"type": "launchbox"}, {"type": "steamgriddb", "api_key": "test"}], catalog)
    assert chain.identify_checked(filename="Game.sfc", platform="snes")[1] == expected
