"""Tests for release version parity."""

import json

from scripts import check_version_consistency


def test_release_version_sources_include_lockfile() -> None:
    expected = check_version_consistency.read_version_file()

    assert check_version_consistency.read_pyproject_version() == expected
    assert check_version_consistency.read_pkg_version() == expected
    assert check_version_consistency.read_lock_version() == expected


def test_release_please_targets_the_editable_lock_entry() -> None:
    config = check_version_consistency.ROOT / "release-please-config.json"
    files = json.loads(config.read_text(encoding="utf-8"))["packages"]["."]["extra-files"]
    (rule,) = [item for item in files if isinstance(item, dict) and item["path"] == "uv.lock"]
    assert rule["type"] == "toml"
    selector = rule["jsonpath"]
    assert selector.startswith("$.package[?(")
    assert "fyi-archive" in selector
    assert "source.editable" in selector
    assert selector.endswith(")].version")
