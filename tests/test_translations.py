"""Checks that every message, icon and action the code refers to is translated."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import yaml

COMPONENT = Path(__file__).parent.parent / "custom_components" / "barco_projector"


def _json(name: str) -> dict[str, Any]:
    return json.loads((COMPONENT / name).read_text(encoding="utf-8"))


def _keys(tree: dict[str, Any], prefix: str = "") -> set[str]:
    """Return the dotted paths of every leaf in a translation tree."""
    paths: set[str] = set()
    for key, value in tree.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            paths |= _keys(value, f"{path}.")
        else:
            paths.add(path)
    return paths


def _code() -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in COMPONENT.glob("*.py"))


def test_english_matches_strings() -> None:
    """translations/en.json is the same as strings.json."""
    assert _json("translations/en.json") == _json("strings.json")


def test_dutch_is_complete() -> None:
    """The Dutch translation has every string the English one has."""
    assert _keys(_json("translations/nl.json")) == _keys(_json("strings.json"))


def test_exception_messages_exist() -> None:
    """Every translated error the code raises has a message."""
    used = set(re.findall(r'(?:command_failed|invalid_input|wrong_target)\(\s*"(\w+)"', _code()))
    used |= set(re.findall(r'translation_key="(\w+)",\s*translation_placeholders', _code()))
    assert used
    assert used <= set(_json("strings.json")["exceptions"])


def test_icons_belong_to_entities_and_actions() -> None:
    """icons.json names only entities and actions that exist."""
    icons = _json("icons.json")
    entities = _json("strings.json")["entity"]
    code = _code()
    for platform, keys in icons["entity"].items():
        for key in keys:
            assert key in entities.get(platform, {}) or f'"{key}"' in code, f"{platform}.{key}"
    services = yaml.safe_load((COMPONENT / "services.yaml").read_text(encoding="utf-8"))
    assert set(icons["services"]) == set(services)
