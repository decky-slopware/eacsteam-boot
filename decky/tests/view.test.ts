// node --test decky/tests/  (Node 22.6+ strips the types itself)
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { panelView, type Status } from "../src/view.ts";

// `eacsteam status --json` from the ROG Ally X, booted into SteamOS (Secure Boot), own keys
const ally: Status = JSON.parse(readFileSync(new URL("../../tests/fixtures/status-ally-sb.json", import.meta.url), "utf8"));
const like = (patch: Partial<Status>, next: Partial<Status["next"]> = {}): Status =>
  ({ ...structuredClone(ally), ...patch, next: { ...ally.next, ...next } });
const ids = (v: ReturnType<typeof panelView>) => v.restart.map((r) => r.id);
const notDone = (st: Status, id: string, state: "todo" | "waiting" | "failed" = "todo") =>
  st.progress!.map((p) => (p.id === id ? { ...p, state } : p));

test("own keys, booted into SteamOS (Secure Boot): switcher with the other two", () => {
  const v = panelView(ally);
  assert.equal(v.mode, "ready");
  assert.equal(v.running, "sb");
  assert.deepEqual(ids(v), ["eac", "stock"]);
  assert.equal(v.restart.find((r) => r.id === "stock")!.viaBios, true, "SB is on: Valve's entry needs the BIOS");
  assert.deepEqual(v.defaults.map((d) => d.id), ["eac", "sb", "stock"]);
  assert.equal(v.play, "restart-and-play");
});

test("own keys, booted into SteamOS + EAC", () => {
  const v = panelView(like({ booted: "eac" }));
  assert.equal(v.mode, "ready");
  assert.deepEqual(ids(v), ["sb", "stock"]);
  assert.equal(v.play, "play");
  assert.equal(v.summary, "Anti-cheat ready");
});

test("booted through Valve's own entry (Secure Boot off): switcher stays", () => {
  const v = panelView(like({ booted: null, secure_boot: false }));
  assert.equal(v.mode, "ready");
  assert.deepEqual(ids(v), ["eac", "sb"]);
  assert.ok(v.restart.every((r) => !r.viaBios));
});

test("factory keys: no SteamOS (Secure Boot) anywhere", () => {
  const st = like({ booted: "eac", menu_entries: ["eac", "firmware", "fwsetup"] }, { key_mode: "factory" });
  const v = panelView(st);
  assert.deepEqual(ids(v), ["stock"]);
  assert.equal(v.restart[0].viaBios, true);
  assert.deepEqual(v.defaults.map((d) => d.id), ["eac", "stock"]);
});

test("switcher survives a failed last sync (entries come from the menu file)", () => {
  const v = panelView(like({ booted: "eac", last_sync: null }));
  assert.deepEqual(ids(v), ["sb", "stock"]);
});

test("checks are only run on SteamOS + EAC, so other entries still count as set up", () => {
  for (const booted of ["sb", null]) {
    assert.equal(panelView(like({ booted })).mode, "ready", `booted=${booted}`);
  }
});

test("failing checks on SteamOS + EAC are counted", () => {
  const results = [
    { requirement: "a", status: "fail", detail: "" }, { requirement: "b", status: "fail", detail: "" },
    { requirement: "c", status: "pass", detail: "" },
  ];
  const v = panelView(like({ booted: "eac", last_check: { time: 0, results } }));
  assert.equal(v.summary, "2 anti-cheat checks fail");
  assert.equal(v.failing.length, 2);
});

test("mid-setup (keys in Setup Mode): setup view, one next step, switcher still there", () => {
  const st = like({ booted: "eac", progress: notDone(ally, "keys") },
    { action: "setup", title: "Finish enrolling your keys", detail: "x" });
  const v = panelView(st);
  assert.equal(v.mode, "setup");
  assert.equal(v.next!.label, "Finish enrolling your keys");
  assert.deepEqual(ids(v), ["sb", "stock"]);
  assert.equal(v.play, null);
});

test("waiting on the BIOS: the next step is the BIOS restart", () => {
  const st = like({ progress: notDone(ally, "secure-boot", "waiting"), secure_boot: false },
    { action: "reboot-bios", title: "Turn Secure Boot on", detail: "x" });
  const v = panelView(st);
  assert.equal(v.mode, "setup");
  assert.equal(v.next!.label, "Restart into the BIOS");
});

test("a failed run is shown", () => {
  const v = panelView(like({ setup_failed: { step: "keys", error: "sbctl refused" }, progress: notDone(ally, "keys", "failed") }));
  assert.equal(v.failedRun, "sbctl refused");
  assert.equal(v.mode, "setup");
});

test("fresh install: setup view, nothing to switch to", () => {
  const st = like({
    esp_installed: false, boot_entry: [], menu_entries: [], booted: null, secure_boot: false, last_check: null,
    progress: ally.progress!.map((p) => ({ ...p, state: "todo" as const })),
  }, { action: "setup", title: "Set up eacsteam", detail: "x" });
  const v = panelView(st);
  assert.equal(v.mode, "setup");
  assert.equal(v.next!.label, "Set up eacsteam");
  assert.deepEqual(v.restart, []);
  assert.deepEqual(v.defaults, []);
});

test("Fortnite not installed: sign in instead of play", () => {
  const v = panelView(like({ booted: "eac" }, { fortnite_dir: null }));
  assert.equal(v.play, "sign-in");
});

test("boot files out of date are offered once installed", () => {
  assert.equal(panelView(like({ boot_update_needed: true })).bootUpdate, true);
});

test("Steam Deck: only the warning", () => {
  const v = panelView(like({ steam_deck: "Steam Deck OLED" }, { action: "unsupported", detail: "nope" }));
  assert.equal(v.mode, "unsupported");
  assert.deepEqual(v.restart, []);
});

test("no status: error, nothing else", () => {
  assert.equal(panelView(null).mode, "error");
});

test("Fortnite installed but no shortcut: offer to add it", () => {
  assert.equal(panelView(like({ booted: "eac" }), { hasShortcut: false }).play, "add-shortcut");
  assert.equal(panelView(like({ booted: "eac" }), { hasShortcut: true }).play, "play");
  assert.equal(panelView(like({ booted: "eac" }, { fortnite_dir: null }), { hasShortcut: false }).play, "sign-in");
});
