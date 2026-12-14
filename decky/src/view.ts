// What the panel shows for a given `eacsteam status --json`. Pure, so it can be tested
// against real status snapshots (decky/tests/view.test.ts) without the Steam client.

export type Entry = "eac" | "sb" | "stock";
export type Action = "setup" | "repair" | "own-keys-clear" | "reboot-bios" | "reboot-eac" | "switch-desktop" |
  "check" | "play" | "unsupported";

export interface CheckRow { requirement: string; status: string; detail: string }
export interface Prog { id: string; title: string; state: "done" | "todo" | "waiting" | "failed" | "skip"; detail: string }
export interface Next {
  step: string;
  action: Action;
  title: string;
  detail: string;
  key_mode: "factory" | "owner" | null;
  fortnite_dir: string | null;
  eac_ready: boolean;
}
export interface Status {
  version: string;
  booted: string | null;
  secure_boot: boolean | null;
  esp_installed: boolean;
  boot_entry: { num: string }[];
  kernels: { id: string; kver: string; trust: string; title: string }[];
  active_kernel: string | null;
  mok_pending: boolean;
  mok_enrolled: boolean | null;
  last_check: { time: number; results: CheckRow[] } | null;
  steam_deck: string | null;
  boot_update_needed: boolean;
  firmware_default: "eac" | "sb" | "stock" | "other" | null;
  progress?: Prog[];
  setup_failed: { step: string; error: string } | null;
  esp_free_mib: number | null;
  menu_entries?: string[];
  last_sync?: { entries?: string[] } | null;
  next: Next;
}

export const LABEL: Record<Entry, string> = {
  eac: "SteamOS + EAC",
  sb: "SteamOS (Secure Boot)",
  stock: "SteamOS",
};

export const NEXT_LABEL: Record<Action, string> = {
  setup: "", repair: "Update boot files", "own-keys-clear": "Restart into the BIOS",
  "reboot-bios": "Restart into the BIOS", "reboot-eac": "Restart into SteamOS + EAC",
  "switch-desktop": "Switch to Desktop", check: "Show what fails", play: "Play Fortnite", unsupported: "",
};

export interface View {
  mode: "error" | "unsupported" | "setup" | "ready";
  running: Entry;
  steps: Prog[];
  next: { action: Action; label: string; detail: string } | null;
  failedRun: string | null;
  summary: string;
  failing: CheckRow[];
  play: "play" | "restart-and-play" | "sign-in" | "add-shortcut" | null;
  bootUpdate: boolean;
  restart: { id: Entry; label: string; viaBios: boolean }[];
  defaults: { id: string; label: string }[];
  defaultSelected: string;
  showMore: boolean;
}

export function running(st: Status): Entry {
  return st.booted === "eac" ? "eac" : st.booted === "sb" ? "sb" : "stock";
}

/** hasShortcut: whether Steam has eacsteam's Fortnite shortcut (only the frontend knows). */
export function panelView(st: Status | null, opts: { hasShortcut?: boolean } = {}): View {
  const empty: View = {
    mode: "error", running: "stock", steps: [], next: null, failedRun: null, summary: "", failing: [],
    play: null, bootUpdate: false, restart: [], defaults: [], defaultSelected: "stock", showMore: false,
  };
  if (!st) return empty;
  const n = st.next;
  const cur = running(st);
  const installed = st.esp_installed && st.boot_entry.length > 0;
  // the menu file on the ESP, not what the last sync remembered
  const entries = st.menu_entries ?? st.last_sync?.entries ?? [];
  const own = entries.includes("sb");
  const steps = (st.progress ?? []).filter((p) => p.state !== "skip");
  const setupDone = steps.length > 0 && steps.filter((p) => p.id !== "fortnite").every((p) => p.state === "done");
  const checks = st.last_check?.results ?? [];
  const failing = checks.filter((c) => c.status === "fail");

  if (n.action === "unsupported") {
    return { ...empty, mode: "unsupported", running: cur, summary: n.detail };
  }

  const all: Entry[] = own ? ["eac", "sb", "stock"] : ["eac", "stock"];
  const restart = installed
    ? all.filter((e) => e !== cur).map((e) => ({
      id: e, label: LABEL[e],
      // Valve's own entry can't start with Secure Boot on: go through the BIOS to turn it off
      viaBios: e === "stock" && !!st.secure_boot,
    }))
    : [];
  const defaults = installed
    ? [...all.map((e) => ({ id: e, label: LABEL[e] })),
      ...(st.firmware_default === "other" ? [{ id: "other", label: "Something else" }] : [])]
    : [];

  const summary = cur !== "eac" ? "Anti-cheat games need SteamOS + EAC"
    : !checks.length ? "Not checked yet"
    : failing.length ? `${failing.length} anti-cheat check${failing.length > 1 ? "s" : ""} fail`
    : "Anti-cheat ready";

  return {
    mode: setupDone ? "ready" : "setup",
    running: cur,
    steps,
    next: setupDone ? null : { action: n.action, label: NEXT_LABEL[n.action] || n.title, detail: n.detail },
    failedRun: st.setup_failed?.error ?? null,
    summary,
    failing,
    play: !setupDone ? null : !n.fortnite_dir ? "sign-in" : opts.hasShortcut === false ? "add-shortcut"
      : cur === "eac" ? "play" : "restart-and-play",
    bootUpdate: installed && st.boot_update_needed,
    restart,
    defaults,
    defaultSelected: st.firmware_default ?? "stock",
    showMore: !st.steam_deck,
  };
}
