"""Layout tests for the bundled card, run against the real JS under Node."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

CARD = (
    Path(__file__).parent.parent
    / "custom_components"
    / "beurer_cosynight"
    / "frontend"
    / "beurer-cosynight-card.js"
)

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const defined = {};
class HTMLElement {}
const sandbox = {
  HTMLElement,
  customElements: { get: (n) => defined[n], define: (n, c) => { defined[n] = c; } },
  window: {},
  document: { createElement: () => ({}) },
  console,
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
const Card = defined["beurer-cosynight-card"];
const card = Object.create(Card.prototype);
const input = JSON.parse(process.argv[2]);
const layout = card._buildLayout(input.zones, input.timers);
const names = (t) => (t ? t.name : null);
console.log(JSON.stringify({
  sides: layout.sides,
  timerRows: layout.timerRows.map((row) => row.map(names)),
}));
"""


def build_layout(zones, timers) -> dict:
    result = subprocess.run(
        ["node", "-e", HARNESS, str(CARD), json.dumps({"zones": zones, "timers": timers})],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


BOTH_SIDES = [
    {"name": "Left Body", "entity": "select.left_body", "colour_style": "body"},
    {"name": "Right Body", "entity": "select.right_body", "colour_style": "body"},
]


def timer(name, **fields):
    return {"name": name, "timer_entity": fields.pop("timer_entity", "number.x"), **fields}


def test_second_timer_goes_to_the_other_side_of_a_named_one():
    """Regression: 'Left Side' + a new 'Timer' used to stack on the left."""
    layout = build_layout(BOTH_SIDES, [timer("Left Side"), timer("Timer")])
    assert layout["sides"] == ["left", "right"]
    assert layout["timerRows"] == [["Left Side", "Timer"]]


def test_named_right_then_generic_goes_left():
    layout = build_layout(BOTH_SIDES, [timer("Right Side"), timer("Timer")])
    assert layout["timerRows"] == [["Timer", "Right Side"]]


def test_two_generic_timers_split_across_the_bed():
    layout = build_layout(BOTH_SIDES, [timer("Timer"), timer("Timer 2")])
    assert layout["timerRows"] == [["Timer", "Timer 2"]]


def test_side_is_read_from_entity_ids():
    layout = build_layout(
        BOTH_SIDES,
        [
            timer("Timer", timer_entity="number.right_side_timer"),
            timer("Timer 2", timer_entity="number.left_side_timer"),
        ],
    )
    assert layout["timerRows"] == [["Timer 2", "Timer"]]


def test_explicit_side_beats_name_and_entities():
    layout = build_layout(
        BOTH_SIDES,
        [
            timer("Left Side", side="right", timer_entity="number.left_side_timer"),
            timer("Timer"),
        ],
    )
    assert layout["timerRows"] == [["Timer", "Left Side"]]


def test_auto_side_is_ignored():
    layout = build_layout(BOTH_SIDES, [timer("Timer", side="auto"), timer("Timer 2")])
    assert layout["timerRows"] == [["Timer", "Timer 2"]]


def test_timer_can_open_a_side_that_has_no_zones():
    only_left = BOTH_SIDES[:1]
    layout = build_layout(only_left, [timer("Left Side"), timer("Right Side")])
    assert layout["sides"] == ["left", "right"]
    assert layout["timerRows"] == [["Left Side", "Right Side"]]


def test_two_timers_without_any_hints_still_use_two_sides():
    layout = build_layout([], [timer("Timer"), timer("Timer 2")])
    assert len(layout["sides"]) == 2
    assert layout["timerRows"] == [["Timer", "Timer 2"]]


def test_three_timers_stack_on_the_lighter_side():
    layout = build_layout(
        BOTH_SIDES, [timer("Left Side"), timer("Timer"), timer("Timer 2")]
    )
    assert layout["timerRows"] == [["Left Side", "Timer"], ["Timer 2", None]]


def test_single_timer_is_unchanged():
    layout = build_layout(BOTH_SIDES, [timer("Timer")])
    assert layout["timerRows"] == [["Timer", None]]
