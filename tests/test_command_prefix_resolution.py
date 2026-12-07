"""``Feature.get_skill_for_command`` and ``AgentTool.can_handle_command``
resolve whole words, longest first."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kestrel_sdk.features.base import Feature
from kestrel_sdk.tools import AgentTool, resolve_command_prefix


CONTEXT = {
    "!context": "context",
    "!context stash": "context_stash",
    "!recall": "recall",
    "!recall types": "recall_types",
}


class _Tools:
    """Stands in for a feature: ``get_tools()`` in a chosen declaration order."""

    def __init__(self, prefixes):
        self._tools = [
            SimpleNamespace(name=skill, schema=SimpleNamespace(command_prefix=prefix))
            for prefix, skill in prefixes
        ]

    def get_tools(self):
        return self._tools


ORDERS = [list(CONTEXT.items()), list(reversed(CONTEXT.items()))]


@pytest.mark.parametrize("ordered", ORDERS)
@pytest.mark.parametrize(
    ("command", "skill"),
    [
        # longest registered prefix, whatever the declaration order
        ("!context stash pop", "context_stash"),
        ("!context stash", "context_stash"),
        ("!recall types now", "recall_types"),
        # exact match and trailing arguments
        ("!context", "context"),
        ("!context show 3", "context"),
        ("!recall some words", "recall"),
        ("  !Context\tSTASH  pop ", "context_stash"),
        # a prefix never claims another word that merely starts with it
        ("!recall-types", None),
        ("!recalls", None),
        ("!contexts stash", None),
        ("!unknown", None),
        ("", None),
    ],
)
def test_get_skill_for_command(ordered, command, skill):
    assert Feature.get_skill_for_command(_Tools(ordered), command) == skill


def test_tools_without_a_prefix_are_skipped_and_the_first_duplicate_wins():
    feature = _Tools([(None, "silent"), ("", "blank"), ("!go", "first"), ("!go", "second")])

    assert Feature.get_skill_for_command(feature, "!go now") == "first"


@pytest.mark.parametrize("ordered", ORDERS)
def test_resolve_command_prefix_returns_the_target_of_the_longest_prefix(ordered):
    assert resolve_command_prefix("!context stash pop", ordered) == "context_stash"
    assert resolve_command_prefix("!recall-types", ordered) is None
    assert resolve_command_prefix("!context", []) is None


def _handles(prefix, line):
    tool = SimpleNamespace(schema=SimpleNamespace(command_prefix=prefix))
    return AgentTool.can_handle_command(tool, line)


@pytest.mark.parametrize(
    ("prefix", "line"),
    [
        ("!recall", "!recall"),
        ("!recall", "!recall foo"),
        ("!recall", "  !recall\tfoo  "),
        ("!recall", "!RECALL foo"),
        ("!Recall", "!recall foo"),
        ("!context stash", "!context stash pop"),
        ("!context stash", "!context   stash"),
    ],
)
def test_can_handle_command_accepts_the_prefix_as_whole_words(prefix, line):
    assert _handles(prefix, line) is True


@pytest.mark.parametrize(
    ("prefix", "line"),
    [
        ("!recall", "!recall-types"),
        ("!recall", "!recalls"),
        ("!recall", "!recall=foo"),
        ("!recall", "say !recall foo"),
        ("!context stash", "!context"),
        ("!context stash", "!context stashed"),
        ("!recall", ""),
        (None, "!recall"),
        ("", "!recall"),
    ],
)
def test_can_handle_command_rejects_anything_but_whole_words(prefix, line):
    assert _handles(prefix, line) is False
