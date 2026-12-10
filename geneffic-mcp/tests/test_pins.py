"""The Niti pin in pyproject.toml and NITI_REV must name the same commit."""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_pyproject_pins_the_same_niti_commit_as_niti_rev() -> None:
    rev = (ROOT / "NITI_REV").read_text().strip()
    source = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["uv"]["sources"]["niti"]
    assert source["rev"] == rev


def test_bundle_pins_send_email_as_ask_and_nothing_else() -> None:
    import json

    manifest = json.loads((ROOT / "plugin" / "geneffic.plugin.json").read_text())
    approvals = manifest["contributes"]["hooks"][0]["tool_approvals"]
    assert approvals.pop("send_email") == "ask"
    assert set(approvals.values()) == {"none"}
