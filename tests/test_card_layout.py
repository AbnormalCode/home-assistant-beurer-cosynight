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

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node not installed"
)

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
        [
            "node",
            "-e",
            HARNESS,
            str(CARD),
            json.dumps({"zones": zones, "timers": timers}),
        ],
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
    return {
        "name": name,
        "timer_entity": fields.pop("timer_entity", "number.x"),
        **fields,
    }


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


EDITOR_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const defined = {};
class HTMLElement {}
class CustomEvent {
  constructor(type, init) { this.type = type; this.detail = init && init.detail; }
}
const sandbox = {
  HTMLElement,
  CustomEvent,
  customElements: { get: (n) => defined[n], define: (n, c) => { defined[n] = c; } },
  window: {},
  document: { createElement: () => ({}) },
  console,
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);

const input = JSON.parse(process.argv[2]);
const Editor = defined["beurer-cosynight-card-editor"];
const editor = Object.create(Editor.prototype);
const elements = {};
const events = [];
const element = (sel) => {
  if (!elements[sel]) {
    elements[sel] = { innerHTML: "", value: "", addEventListener() {}, getAttribute() { return "0"; } };
  }
  return elements[sel];
};
editor.querySelector = element;
editor.querySelectorAll = () => [];
editor.dispatchEvent = (event) => events.push(event);

// Home Assistant can hand the editor a read-only config.
const deepFreeze = (o) => { Object.values(o).forEach((v) => v && typeof v === "object" && deepFreeze(v)); return Object.freeze(o); };
editor.setConfig(input.freeze ? deepFreeze(input.config) : input.config);  // full editor render
Object.entries(input.values || {}).forEach(([sel, value]) => { element(sel).value = value; });
if (input.action === "add-timer") editor._addTimer();
else if (input.action === "remove-timer") editor._removeTimer(0);
else if (input.action === "add-zone") editor._addZone();
else if (input.action === "remove-zone") editor._removeZone(0);
else editor._updateConfig();

console.log(JSON.stringify({
  timersHtml: element("#timers-container").innerHTML,
  saved: events.length ? events[events.length - 1].detail.config : null,
}));
"""


def run_editor(config, values=None, action="update", freeze=False) -> dict:
    payload = {
        "config": config,
        "values": values or {},
        "action": action,
        "freeze": freeze,
    }
    result = subprocess.run(
        ["node", "-e", EDITOR_HARNESS, str(CARD), json.dumps(payload)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


EDITOR_CONFIG = {
    "zones": BOTH_SIDES,
    "timers": [
        {"name": "Left Side", "timer_entity": "number.a"},
        {"name": "Timer", "timer_entity": "number.b", "side": "right"},
    ],
}


def test_editor_renders_a_side_dropdown_per_timer():
    """Regression: the editor called a method that only the card has."""
    html = run_editor(EDITOR_CONFIG)["timersHtml"]
    assert html.count('class="timer-side"') == 2
    assert '<option value="right" selected>' in html
    assert '<option value="" selected>' in html  # first timer is on Auto


def test_editor_saves_the_chosen_side():
    saved = run_editor(
        EDITOR_CONFIG,
        {'.timer-side[data-idx="0"]': "", '.timer-side[data-idx="1"]': "left"},
    )["saved"]
    assert "side" not in saved["timers"][0]
    assert saved["timers"][1]["side"] == "left"


def test_editor_add_timer_row_works():
    saved = run_editor(EDITOR_CONFIG, action="add-timer")["saved"]
    assert len(saved["timers"]) == 3
    assert saved["timers"][2]["name"] == "Timer"


@pytest.mark.parametrize(
    ("action", "key", "count"),
    [
        ("add-timer", "timers", 3),
        ("remove-timer", "timers", 1),
        ("add-zone", "zones", len(BOTH_SIDES) + 1),
        ("remove-zone", "zones", len(BOTH_SIDES) - 1),
    ],
)
def test_editor_add_and_remove_work_on_a_read_only_config(action, key, count):
    """Regression: "Add Timer Row" did nothing because HA's config is frozen."""
    saved = run_editor(EDITOR_CONFIG, action=action, freeze=True)["saved"]
    assert len(saved[key]) == count
