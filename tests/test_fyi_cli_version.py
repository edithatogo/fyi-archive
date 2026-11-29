"""Verify the installed legacy capture tool's version and Git revision."""

from __future__ import annotations

import json
import tomllib
from importlib.metadata import distribution
from pathlib import Path


def test_fyi_cli_version_matches_pyproject() -> None:
    pyproject_path = Path(__file__).resolve().parents[1] / "pyproject.toml"
    with pyproject_path.open("rb") as manifest:
        pyproject = tomllib.load(manifest)

    dependencies = pyproject["project"]["dependencies"]
    (expected_version,) = (
        dep.removeprefix("fyi-cli==") for dep in dependencies if dep.startswith("fyi-cli==")
    )
    expected_source = pyproject["tool"]["uv"]["sources"]["fyi-cli"]

    installed = distribution("fyi-cli")
    assert installed.version == expected_version
    direct_url = installed.read_text("direct_url.json")
    assert direct_url is not None, "fyi-cli is missing its Git provenance"
    installed_source = json.loads(direct_url)
    assert installed_source["url"] == expected_source["git"]
    assert installed_source["vcs_info"]["commit_id"] == expected_source["rev"]
