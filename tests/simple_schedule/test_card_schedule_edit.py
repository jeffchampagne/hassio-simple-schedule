#!/usr/bin/env python3
"""Guard schedule-window ▾ Edit expand against missing wait/step helpers.

Regression: w/p-lineage cards called sscNormalizeStepList/formatWait in the
expanded action editor without defining them, so Expand threw and the UI
looked like Edit did nothing (solo + group-embedded).
"""

from __future__ import annotations

import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WWW = ROOT / "custom_components" / "simple_schedule" / "www"
# Helpers + behaviour guards run against the editable source; HA serves the minified build.
CARD = WWW / "simple-schedule-card.src.js"
CARD_BUILT = WWW / "simple-schedule-card.js"

OVERNIGHT_LEGEND = (
    "This is an overnight schedule. All actions are based on the day the schedule starts."
)


class CardScheduleEditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.src = CARD.read_text(encoding="utf-8")

    def test_card_file_exists(self):
        self.assertTrue(CARD.is_file(), f"missing card: {CARD}")

    def test_step_wait_helpers_defined(self):
        for name in (
            "sscNormalizeWaitStep",
            "sscNormalizeStep",
            "sscNormalizeStepList",
            "sscStepsToStorage",
            "formatWait",
        ):
            self.assertRegex(
                self.src,
                rf"function {name}\s*\(",
                f"{name} must be defined (Edit expand calls it)",
            )

    def test_expand_toggle_and_render_path(self):
        self.assertIn("_expandedWindowId", self.src)
        self.assertIn("▾ Edit", self.src)
        self.assertIn("▴ Collapse", self.src)
        # Expanded form renders action picker which needs step helpers
        self.assertIn("sscNormalizeStepList(w[field])", self.src)
        self.assertIn("formatWait(act.seconds)", self.src)

    def test_overnight_legend_copy_and_gate(self):
        self.assertIn(OVERNIGHT_LEGEND, self.src)
        self.assertNotIn(
            "↺ overnight window (split bands) · DOW = start day", self.src
        )
        # Legend only renders when overnight is true
        self.assertRegex(
            self.src,
            r"\$\{overnight\s*\?[\s\S]*?" + re.escape(OVERNIGHT_LEGEND),
        )

    def test_node_open_close_solo_and_group_paths(self):
        """Execute helpers + open/close state like solo and group-embedded Edit."""
        # Slice helper block from card source for a clean node eval.
        m_start = re.search(r"function sscNormalizeWaitStep\s*\(", self.src)
        m_end = re.search(r"function sscActionChipLabel\s*\(", self.src)
        self.assertIsNotNone(m_start)
        self.assertIsNotNone(m_end)
        # Need sscNormalizeAction too (dependency of sscNormalizeStep)
        m_action = re.search(r"function sscNormalizeAction\s*\(", self.src)
        self.assertIsNotNone(m_action)
        helpers = self.src[m_action.start() : m_end.start()]

        script = r"""
const sample = {
  id: "w_evening_lights",
  from: { kind: "sunset", offset_minutes: 0 },
  to: { kind: "sunrise", offset_minutes: 0 },
  on_start: [
    { service: "scene.turn_on", target: { entity_id: ["scene.example_evening"] }, data: {} },
    { type: "wait", seconds: 90 },
  ],
  on_end: [
    { service: "scene.turn_on", target: { entity_id: ["scene.example_lights_off"] }, data: {} },
  ],
};

function renderExpandedActionPicker(w, field) {
  // Mirrors _renderActionPicker's first lines — throws if helpers missing.
  const actions = sscNormalizeStepList(w[field]);
  return actions.map((act, i) => {
    if (act.type === "wait") return `${i}:wait:${formatWait(act.seconds)}`;
    return `${i}:action:${act.service}`;
  });
}

function openClose(kind) {
  let expandedWindowId = null;
  const toggle = (id) => {
    expandedWindowId = expandedWindowId === id ? null : id;
  };
  toggle(sample.id);
  if (expandedWindowId !== sample.id) throw new Error(kind + ": failed to open");
  const start = renderExpandedActionPicker(sample, "on_start");
  const end = renderExpandedActionPicker(sample, "on_end");
  if (!start.some((s) => s.includes("wait:1m 30s"))) {
    throw new Error(kind + ": wait step not rendered: " + JSON.stringify(start));
  }
  if (!end.some((s) => s.includes("scene.turn_on"))) {
    throw new Error(kind + ": end actions missing");
  }
  // Persist shape keeps waits
  const stored = sscStepsToStorage(sscNormalizeStepList(sample.on_start));
  if (!stored.some((s) => s.type === "wait" && s.seconds === 90)) {
    throw new Error(kind + ": sscStepsToStorage dropped wait");
  }
  toggle(sample.id);
  if (expandedWindowId !== null) throw new Error(kind + ": failed to close");
}

HELPERS
openClose("solo");
openClose("group-embedded"); // same window editor path inside embedded member card
console.log("ok");
""".replace("HELPERS", helpers)

        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            self.fail(
                f"node open/close harness failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
            )
        self.assertIn("ok", proc.stdout)

    def test_card_parses(self):
        for path in (CARD, CARD_BUILT):
            proc = subprocess.run(
                ["node", "--check", str(path)], capture_output=True, text=True, check=False
            )
            self.assertEqual(proc.returncode, 0, f"{path}: {proc.stderr}")

    def test_built_card_is_minified(self):
        self.assertTrue(CARD_BUILT.is_file())
        self.assertLess(CARD_BUILT.stat().st_size, CARD.stat().st_size)
        self.assertIn("simple-schedule-card v", CARD_BUILT.read_text(encoding="utf-8")[:80])

    def test_built_card_registers_elements_and_custom_cards(self):
        """Execute minified card bundle in Node VM (immediate and delayed HA boot)."""
        script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = (cond, msg) => { if (!cond) throw new Error(msg); };
const code = fs.readFileSync(process.argv[1], "utf8");

function makeEnv(predefineHa) {
  class FakeLitElement {}
  FakeLitElement.prototype.html = () => {};
  FakeLitElement.prototype.css = () => {};
  class FakeHomeAssistant extends FakeLitElement {}
  const registry = new Map();
  let resolveHa;
  const haReady = new Promise((r) => { resolveHa = r; });
  if (predefineHa) {
    registry.set("home-assistant", FakeHomeAssistant);
    resolveHa(FakeHomeAssistant);
  }
  const sandbox = {
    window: {},
    customElements: {
      get: (name) => registry.get(name),
      define: (name, cls) => {
        if (registry.has(name)) throw new Error("duplicate define: " + name);
        registry.set(name, cls);
      },
      whenDefined: () => haReady,
    },
    setTimeout,
    clearTimeout,
    console,
    CustomEvent: class CustomEvent {},
    document: { createElement: (t) => ({ tagName: t }) },
  };
  sandbox.globalThis = sandbox;
  return { sandbox, registry, finishHa: () => { registry.set("home-assistant", FakeHomeAssistant); resolveHa(FakeHomeAssistant); } };
}

function assertRegistered(sandbox, registry, label) {
  for (const tag of ["simple-schedule-card", "simple-schedule-group-card", "simple-schedule-card-editor"]) {
    assert(registry.has(tag), `${label}: missing customElement ${tag}`);
  }
  const cards = sandbox.window.customCards || [];
  const types = cards.map((c) => c.type);
  assert(types.includes("simple-schedule-card"), `${label}: missing simple-schedule-card in customCards`);
  assert(types.includes("simple-schedule-group-card"), `${label}: missing simple-schedule-group-card in customCards`);
  assert(cards.length === 2, `${label}: expected 2 customCards, got ${cards.length}`);
}

(async () => {
  // Immediate boot (Lovelace resource / already-loaded HA)
  const imm = makeEnv(true);
  vm.runInNewContext(code, imm.sandbox);
  assertRegistered(imm.sandbox, imm.registry, "immediate");
  // Re-evaluating the bundle must be idempotent (no duplicate customCards or define errors).
  vm.runInNewContext(code, imm.sandbox);
  assertRegistered(imm.sandbox, imm.registry, "idempotent");

  // Delayed boot (extra_module_url loaded before home-assistant is defined)
  const delayed = makeEnv(false);
  vm.runInNewContext(code, delayed.sandbox);
  assert(delayed.registry.size === 0, "delayed: should wait for home-assistant");
  delayed.finishHa();
  await new Promise((r) => setTimeout(r, 150));
  assertRegistered(delayed.sandbox, delayed.registry, "delayed");
  console.log("ok");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            ["node", "-e", script, str(CARD_BUILT)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            self.fail(
                f"card registration harness failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
            )
        self.assertIn("ok", proc.stdout)

    def test_hass_relevance_filter(self):
        """Card re-renders only when its own entity or watched entities change."""
        m_action = re.search(r"function sscNormalizeAction\s*\(", self.src)
        m_chip = re.search(r"function sscActionChipLabel\s*\(", self.src)
        m_targets = re.search(r"function sscActionTargetEntityIds\s*\(", self.src)
        m_coerce = re.search(r"function coerceWindows\s*\(", self.src)
        for m in (m_action, m_chip, m_targets, m_coerce):
            self.assertIsNotNone(m)
        helpers = (
            self.src[m_action.start() : m_chip.start()]
            + self.src[m_targets.start() : m_coerce.start()]
        )
        script = r"""
HELPERS
const eid = "simple_schedule.porch";
const sched = {
  state: "off",
  attributes: {
    windows: [{
      id: "w",
      from: { kind: "sunset", offset_minutes: 0 },
      to: { kind: "clock", time: "23:00" },
      on_start: [{ service: "light.turn_on", target: { entity_id: ["light.porch"] } }],
      conditions: [{ entity_id: "input_boolean.away", op: "=", state: "on" }],
    }],
  },
};
const sun = (extra = {}) => ({
  state: "below_horizon",
  attributes: {
    next_setting: "2026-11-26T22:00:00+00:00",
    elevation: -10,
    ...extra,
  },
});
const base = {
  [eid]: sched,
  "light.porch": { state: "off" },
  "input_boolean.away": { state: "off" },
  "sun.sun": sun(),
  "sensor.unrelated": { state: "1" },
};
const services = {};
const hass = (overrides) => ({ states: { ...base, ...overrides }, services });
const assert = (cond, msg) => { if (!cond) throw new Error(msg); };

const h0 = hass({});
assert(!sscHassRelevantChanged(hass({ "sensor.unrelated": { state: "2" } }), h0, eid, false),
  "unrelated entity must not re-render");
assert(sscHassRelevantChanged(hass({ "light.porch": { state: "on" } }), h0, eid, false),
  "action target change must re-render");
assert(sscHassRelevantChanged(hass({ "input_boolean.away": { state: "on" } }), h0, eid, false),
  "condition entity change must re-render");
assert(!sscHassRelevantChanged(hass({ "sun.sun": sun({ elevation: -11 }) }), h0, eid, false),
  "sun elevation churn must not re-render");
assert(sscHassRelevantChanged(
  hass({ "sun.sun": sun({ next_setting: "2026-11-26T22:01:00+00:00" }) }), h0, eid, false),
  "sun next_* change must re-render for sun-bound windows");
assert(sscHassRelevantChanged(hass({ [eid]: { ...sched, state: "on" } }), h0, eid, false),
  "own entity change must re-render");
assert(sscHassRelevantChanged(hass({}), h0, eid, true), "force must re-render");

const a = sscCollectWatchedEntityIds(h0, eid);
const b = sscCollectWatchedEntityIds(hass({ "sensor.unrelated": { state: "3" } }), eid);
assert(a === b, "watched ids should be cached per state object");
const size = a.size;
sscHassRelevantChanged(hass({ [eid]: { ...sched, attributes: { windows: [] } } }), h0, eid, false);
assert(a.size === size, "cached watched-id set must not be mutated");
console.log("ok");
""".replace("HELPERS", helpers)
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            self.fail(f"hass relevance harness failed:\n{proc.stderr}")
        self.assertIn("ok", proc.stdout)

    def test_action_fail_bus_teardown(self):
        """One module-level subscription; last unregister tears it down."""
        m_bus = re.search(r"const sscActionFailCards = new Set\(\);", self.src)
        m_coerce = re.search(r"function coerceWindows\s*\(", self.src)
        self.assertIsNotNone(m_bus)
        self.assertIsNotNone(m_coerce)
        helpers = self.src[m_bus.start() : m_coerce.start()]
        script = r"""
HELPERS
const assert = (cond, msg) => { if (!cond) throw new Error(msg); };
let live = 0;
const unsubs = [];
const makeConn = () => ({
  subscribeEvents: async (cb, type) => {
    live += 1;
    assert(type === "simple_schedule_action_failed", "wrong event");
    const unsub = () => { live -= 1; };
    unsubs.push(unsub);
    return unsub;
  },
});
const hass = { connection: makeConn() };
const a = { hass, seen: 0, _onActionFailed(ev) { this.seen += 1; } };
const b = { hass, seen: 0, _onActionFailed(ev) { this.seen += 1; } };
sscRegisterActionFailCard(a);
sscRegisterActionFailCard(b);
await Promise.resolve();
await Promise.resolve();
assert(live === 1, "expected one live subscription, got " + live);
sscDispatchActionFailed({ data: {} });
assert(a.seen === 1 && b.seen === 1, "fan-out failed");
sscUnregisterActionFailCard(a);
assert(live === 1, "bus should stay up while cards remain");
sscUnregisterActionFailCard(b);
assert(live === 0, "last unregister must tear down bus");
sscRegisterActionFailCard(a);
await Promise.resolve();
await Promise.resolve();
assert(live === 1, "re-register should subscribe again");
sscUnregisterActionFailCard(a);
assert(live === 0, "final teardown failed");
console.log("ok");
""".replace("HELPERS", helpers)
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            self.fail(
                f"action-fail bus harness failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
            )
        self.assertIn("ok", proc.stdout)

    def test_now_timer_and_toast_cleanup_hooks(self):
        self.assertIn("_startNowTimer", self.src)
        self.assertIn("_stopNowTimer", self.src)
        self.assertRegex(
            self.src,
            r"disconnectedCallback\(\)\s*\{[\s\S]*?_stopNowTimer\(\)",
        )
        # Both cards clear toast timers on disconnect.
        self.assertGreaterEqual(
            len(re.findall(r"clearTimeout\(this\._toastTimer\)", self.src)), 2
        )


if __name__ == "__main__":
    unittest.main()
