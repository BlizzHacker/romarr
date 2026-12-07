"""The Helm chart in packaging/helm/romarr (competitor gap #6).

The suite has no YAML parser and CI has no helm binary, so these read the
chart as text and pin what a broken chart would get wrong: the port, the
health probe the image itself uses, where state lives, one replica, and that
uninstalling never deletes /config. The version is pinned with the other
store packages in test_packaging.package_versions().
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHART = ROOT / "packaging" / "helm" / "romarr"


def read(rel: str) -> str:
    return (CHART / rel).read_text(encoding="utf-8")


def test_chart_metadata():
    chart = read("Chart.yaml")
    assert re.search(r"^apiVersion: v2$", chart, re.M)
    assert re.search(r"^name: romarr$", chart, re.M)
    assert re.search(r"^version: \d+\.\d+\.\d+$", chart, re.M)
    assert re.search(r'^appVersion: "\d+\.\d+\.\d+"$', chart, re.M)
    assert "ROMarr" in chart and "Romarr" not in chart


def test_port_and_probe_match_the_image():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "EXPOSE 6868" in dockerfile and "/api/health" in dockerfile
    deployment = read("templates/deployment.yaml")
    assert "containerPort: 6868" in deployment
    assert deployment.count("path: /api/health") == 3
    assert "port: 6868" in read("values.yaml")


def test_state_is_one_replica_on_a_kept_claim():
    deployment = read("templates/deployment.yaml")
    assert "type: Recreate" in deployment
    assert "mountPath: /config" in deployment
    pvc = read("templates/pvc.yaml")
    assert "helm.sh/resource-policy: keep" in pvc
    assert re.search(r"^replicaCount: 1$", read("values.yaml"), re.M)


def test_optional_volumes_need_an_existing_claim():
    deployment = read("templates/deployment.yaml")
    assert 'required "persistence.library.existingClaim' in deployment
    assert 'required "persistence.downloads.existingClaim' in deployment


def test_templates_balance_their_blocks():
    """A missing {{- end }} is the commonest way to break a chart by hand."""
    for path in (CHART / "templates").glob("*"):
        text = path.read_text(encoding="utf-8")
        opens = len(re.findall(r"\{\{-?\s*(?:if|with|range|define)\b", text))
        ends = len(re.findall(r"\{\{-?\s*end\s*-?\}\}", text))
        assert opens == ends, f"{path.name}: {opens} blocks opened, {ends} closed"
        assert text.count("{{") == text.count("}}"), path.name


def test_install_guide_points_at_the_chart():
    assert "packaging/helm/romarr" in (ROOT / "docs" / "INSTALL.md").read_text(encoding="utf-8")
