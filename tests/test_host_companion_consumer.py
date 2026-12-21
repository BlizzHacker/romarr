import hashlib

import pytest

from romarr import host_companion as consumer


GOOD = b'{"schema_version":1,"adapter":"romm-on-demand","minimum_client_contract":1}'


def pins(blob):
    return frozenset({hashlib.sha256(blob).hexdigest()})


def test_no_production_descriptor_has_been_approved():
    with pytest.raises(consumer.CompanionUnavailable, match="not approved"):
        consumer.discover_shipped_companion(GOOD, opted_in=True)


def test_catalogue_or_tampered_bytes_are_not_authority():
    with pytest.raises(consumer.CompanionUnavailable, match="not approved"):
        consumer._register_reviewed(GOOD + b" ", pins=pins(GOOD), opted_in=True)


def test_fixture_uses_exact_rom_hub_validator_and_explicit_owner_action():
    pytest.importorskip("rom_hub.host_companion")
    before = consumer._register_reviewed(GOOD, pins=pins(GOOD), opted_in=False)
    after = consumer._register_reviewed(GOOD, pins=pins(GOOD), opted_in=True)
    assert (before.status, before.action) == ("available", None)
    assert (after.status, after.action) == ("registered", "open-romm-on-demand-setup")
    assert before.adapter_id == after.adapter_id == "romm-on-demand"


@pytest.mark.parametrize("field,value", [("schema_version", "2"), ("minimum_client_contract", "2"),
                                        ("adapter", '"other"'), ("url", '"https://example.invalid"'),
                                        ("command", '"none"'), ("credentials", "{}")])
def test_even_matching_fixture_pin_does_not_override_schema(field, value):
    import json
    pytest.importorskip("rom_hub.host_companion")
    obj = json.loads(GOOD)
    obj[field] = json.loads(value)
    test = json.dumps(obj).encode()
    with pytest.raises(consumer.CompanionUnavailable, match="validator"):
        consumer._register_reviewed(test, pins=pins(test), opted_in=True)


def test_install_enable_is_independently_persisted_and_admin_only(tmp_path):
    pytest.importorskip("rom_hub.host_companion")

    class FixtureRegistry(consumer.CompanionRegistry):
        def _pins(self):
            return pins(GOOD)

    first = FixtureRegistry(tmp_path)
    for action in ("discover", "install", "enable"):
        with pytest.raises(PermissionError):
            first.admin_action(role="member", artifact=GOOD, action=action)
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(consumer.CompanionUnavailable, match="Install"):
        first.admin_action(role="admin", artifact=GOOD, action="enable")
    assert first.admin_action(role="admin", artifact=GOOD).status == "available"
    installed = first.admin_action(role="admin", artifact=GOOD, action="install")
    assert installed.status == "installed" and installed.action is None
    second = FixtureRegistry(tmp_path)
    assert second.admin_action(role="admin", artifact=GOOD).status == "installed"
    enabled = second.admin_action(role="admin", artifact=GOOD, action="enable")
    assert enabled.status == "enabled" and enabled.action == "open-romm-on-demand-setup"
    assert FixtureRegistry(tmp_path).admin_action(role="admin", artifact=GOOD) == enabled
    with pytest.raises(consumer.CompanionUnavailable, match="not approved"):
        consumer.CompanionRegistry(tmp_path).admin_action(role="admin", artifact=GOOD)
    with pytest.raises(consumer.CompanionUnavailable, match="not approved"):
        second.admin_action(role="admin", artifact=GOOD + b" ")


def test_setup_recognizes_only_a_reviewed_shipped_descriptor(monkeypatch):
    pytest.importorskip("rom_hub.host_companion")
    monkeypatch.setattr(consumer, "read_shipped_artifact", lambda: GOOD)
    assert not consumer.reviewed_package_available()
    monkeypatch.setattr(consumer, "_REVIEWED_PACKAGE_DIGESTS", pins(GOOD))
    assert consumer.reviewed_package_available()
    monkeypatch.setattr(consumer, "read_shipped_artifact", lambda: GOOD + b" ")
    assert not consumer.reviewed_package_available()
