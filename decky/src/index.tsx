import {
  ButtonItem,
  ConfirmModal,
  DropdownItem,
  Field,
  ModalRoot,
  PanelSection,
  PanelSectionRow,
  ProgressBar,
  TextField,
  ToggleField,
  showModal,
  staticClasses,
} from "@decky/ui";
import { callable, definePlugin, toaster } from "@decky/api";
import { useEffect, useRef, useState } from "react";
import { FaCheck, FaCircle, FaExclamationTriangle, FaShieldAlt, FaTimes } from "react-icons/fa";

// --- backend -------------------------------------------------------------------------------------

type JsonResult<T> = { ok: boolean; data: T | null; error: string[] };
type TextResult = { ok: boolean; output: string };

type StepId = "install" | "key" | "secure-boot" | "eac" | "epic" | "play";
type Action = "setup" | "repair" | "own-keys-clear" | "reboot-bios" | "reboot-eac" | "switch-desktop" | "check" |
  "play" | "unsupported";

interface Next {
  step: StepId;
  action: Action;
  title: string;
  detail: string;
  steps: Record<string, boolean>;
  key_mode: "factory" | "owner" | null;
  fortnite_dir: string | null;
  epic_installed: boolean;
  eac_ready: boolean;
  failed_checks: string[];
}
interface CheckRow { requirement: string; status: string; detail: string }
interface Status {
  version: string;
  booted: string | null;
  secure_boot: boolean | null;
  setup_mode: boolean | null;
  esp_installed: boolean;
  boot_entry: { num: string }[];
  kernels: { id: string; kver: string; trust: string; title: string }[];
  active_kernel: string | null;
  last_sync: { ok: boolean | null; message?: string; slot?: string; entries?: string[] } | null;
  mok_pending: boolean;
  mok_enrolled: boolean | null;
  last_check: { time: number; results: CheckRow[] } | null;
  steam_deck: string | null;
  boot_update_needed: boolean;
  firmware_default: "eac" | "sb" | "stock" | "other" | null;
  progress: { id: string; title: string; state: "done" | "todo" | "waiting" | "failed" | "skip"; detail: string }[];
  setup_failed: { step: string; error: string } | null;
  esp_free_mib: number | null;
  next: Next;
}
interface EpicStatus {
  installed: boolean;
  shortcuts: { name: string; exe: string; start_dir: string; launch_options: string }[];
}
interface Poll { ok: boolean; done: boolean; code: number | null; lines: string[]; next: number; progress: string }

const getStatus = callable<[], JsonResult<Status>>("status");
const runCheck = callable<[], JsonResult<CheckRow[]>>("check");
const epicStatus = callable<[], JsonResult<EpicStatus>>("epic_status");
const kernelsAvailable = callable<[], JsonResult<{ pinned: { id: string; title?: string }[] }>>("kernels_available");
const updateCheck = callable<[channel: string], JsonResult<{ installed: string; version: string; update_available: boolean }>>("update_check");
const bootTo = callable<[target: string, how: string], TextResult>("boot");
const switchDesktop = callable<[], TextResult>("switch_desktop");
const plan = callable<[action: string, arg: string], TextResult>("plan");
const start = callable<[action: string, arg: string, mokPassword: string, title: string], { ok: boolean; id?: string; output?: string }>("start");
const poll = callable<[id: string, since: number], Poll>("poll");
const currentTask = callable<[], { id: string; title: string } | null>("current_task");

// --- look ------------------------------------------------------------------------------------------

const MUTED = "#8b929a";
const GOOD = "#59bf40";
const BAD = "#d94126";

const small = { fontSize: "12px", color: MUTED, lineHeight: "16px" } as const;
const mono = {
  fontFamily: "monospace", fontSize: "11px", lineHeight: "14px", whiteSpace: "pre-wrap" as const,
  wordBreak: "break-word" as const,
};

const Log = ({ text, height = "45vh" }: { text: string; height?: string }) => (
  <div style={{ ...mono, maxHeight: height, overflowY: "auto", background: "rgba(0,0,0,0.25)", padding: "8px", borderRadius: "4px" }}>
    {text || "(no output)"}
  </div>
);

function showText(title: string, text: string) {
  showModal(<ConfirmModal strTitle={title} strOKButtonText="Close" bAlertDialog={true}><Log text={text} /></ConfirmModal>);
}

type Prog = Status["progress"][number];
const STATE_COLOR: Record<Prog["state"], string> = {
  done: GOOD, failed: BAD, waiting: "#e8a33d", todo: "rgba(255,255,255,0.15)", skip: "rgba(255,255,255,0.08)",
};

function Steps({ progress, open, onToggle }: { progress: Prog[]; open: boolean; onToggle: () => void }) {
  const shown = progress.filter((p) => p.state !== "skip");
  const done = shown.filter((p) => p.state === "done").length;
  return (
    <Field label={`Setup: ${done} of ${shown.length}`} bottomSeparator="none" padding="compact"
      onActivate={onToggle} focusable={true} highlightOnFocus={true}
      description={
        <div>
          <div style={{ display: "flex", gap: "3px", margin: "4px 0" }}>
            {shown.map((p) => <div key={p.id} style={{ flex: 1, height: "3px", borderRadius: "2px", background: STATE_COLOR[p.state] }} />)}
          </div>
          {open && shown.map((p) => (
            <div key={p.id} style={{ display: "flex", gap: "6px", alignItems: "baseline", margin: "3px 0" }}>
              <span style={{ width: "10px", color: STATE_COLOR[p.state] }}>{p.state === "done" ? "✓" : p.state === "failed" ? "!" : p.state === "waiting" ? "…" : "·"}</span>
              <span style={{ color: p.state === "done" ? MUTED : "#dcdedf" }}>
                {p.title}
                {p.detail && <span style={{ ...small, display: "block" }}>{p.detail}</span>}
              </span>
            </div>
          ))}
        </div>
      } />
  );
}

const StatusIcon = ({ status }: { status: string }) =>
  status === "pass" ? <FaCheck color={GOOD} size={11} /> :
  status === "fail" ? <FaTimes color={BAD} size={11} /> :
  status === "warn" ? <FaExclamationTriangle color="#e8a33d" size={11} /> : <FaCircle color={MUTED} size={8} />;

// --- jobs ------------------------------------------------------------------------------------------

/** Live view of a running `--apply` job. Resolves with its exit code. */
function showJob(id: string, title: string): Promise<boolean> {
  return new Promise((resolve) => {
    const Job = ({ closeModal }: { closeModal?: () => void }) => {
      const [lines, setLines] = useState<string[]>([]);
      const [progress, setProgress] = useState("");
      const [code, setCode] = useState<number | null | undefined>(undefined);
      const since = useRef(0);
      const end = useRef<HTMLDivElement>(null);
      useEffect(() => {
        let stop = false;
        const tick = async () => {
          while (!stop) {
            const p = await poll(id, since.current);
            since.current = p.next;
            if (p.lines.length) setLines((l) => [...l, ...p.lines].slice(-400));
            setProgress(p.progress);
            if (p.done) { setCode(p.code); resolve(p.code === 0); return; }
            await new Promise((r) => setTimeout(r, 700));
          }
        };
        tick();
        return () => { stop = true; };
      }, []);
      useEffect(() => end.current?.scrollIntoView({ block: "end" }), [lines.length]);
      const running = code === undefined;
      return (
        <ModalRoot closeModal={closeModal} bAllowFullSize={true}>
          <div className={staticClasses.Title} style={{ marginBottom: "6px" }}>
            {running ? title : code === 0 ? `${title}: done` : `${title}: stopped`}
          </div>
          <div style={{ ...small, marginBottom: "8px" }}>
            {running ? "You can close this; the job keeps running." : code === 0 ? "" : "Nothing after the failing step was changed."}
          </div>
          {running && <ProgressBar indeterminate={true} />}
          {progress && <div style={{ ...small, ...mono, marginTop: "6px" }}>{progress}</div>}
          <div style={{ ...mono, maxHeight: "50vh", overflowY: "auto", marginTop: "8px", background: "rgba(0,0,0,0.25)", padding: "8px", borderRadius: "4px" }}>
            {lines.join("\n") || "starting…"}
            <div ref={end} />
          </div>
        </ModalRoot>
      );
    };
    showModal(<Job />);
  });
}

function MokPassword({ onDone }: { onDone: (pw: string) => void }) {
  const [pw, setPw] = useState("");
  const [again, setAgain] = useState("");
  const bad = pw.length > 0 && again.length > 0 && pw !== again;
  return (
    <ConfirmModal strTitle="One-time password" strOKButtonText="Continue" bOKDisabled={!pw || pw !== again}
      onOK={() => onDone(pw)}>
      <div style={{ ...small, color: "#dcdedf", marginBottom: "8px" }}>
        After the next restart a blue key screen asks for this once. It has no on-screen keyboard, so keep a
        USB keyboard nearby and pick something short.
      </div>
      <TextField label="Password" value={pw} bIsPassword={true} onChange={(e) => setPw(e.target.value)} />
      <TextField label="Again" value={again} bIsPassword={true} onChange={(e) => setAgain(e.target.value)} />
      {bad && <div style={{ ...small, color: BAD }}>They don't match.</div>}
    </ConfirmModal>
  );
}

/** Dry run, confirm, then run for real with live output. */
async function runAction(action: string, title: string, opts: { arg?: string; mok?: boolean; intro?: string } = {}): Promise<boolean> {
  const busy = await currentTask();
  if (busy) { await showJob(busy.id, busy.title); return false; }
  toaster.toast({ title: "eacsteam", body: "Working out what would change…" });
  const p = await plan(action, opts.arg ?? "");
  if (!p.ok) { showText(`${title}: can't continue`, p.output); return false; }
  const accepted = await new Promise<boolean>((resolve) =>
    showModal(
      <ConfirmModal strTitle={title} strOKButtonText="Go ahead" strCancelButtonText="Cancel"
        onOK={() => resolve(true)} onCancel={() => resolve(false)}>
        <div style={{ ...small, marginBottom: "8px" }}>
          {opts.intro ? `${opts.intro} ` : ""}Nothing has changed yet. This is everything that will:
        </div>
        <Log text={p.output} />
      </ConfirmModal>,
    ));
  if (!accepted) return false;
  let password = "";
  if (opts.mok) {
    password = await new Promise<string>((resolve) => showModal(<MokPassword onDone={resolve} />));
  }
  const s = await start(action, opts.arg ?? "", password, title);
  if (!s.ok || !s.id) { showText(`${title}: didn't start`, s.output ?? ""); return false; }
  return showJob(s.id, title);
}

function explain(title: string, body: React.ReactNode, ok: string): Promise<boolean> {
  return new Promise((resolve) =>
    showModal(
      <ConfirmModal strTitle={title} strOKButtonText={ok} strCancelButtonText="Not now"
        onOK={() => resolve(true)} onCancel={() => resolve(false)}>
        <div style={{ lineHeight: "20px" }}>{body}</div>
      </ConfirmModal>,
    ));
}

const ol = { margin: "6px 0 0", paddingLeft: "20px", lineHeight: "22px" } as const;

// --- Steam shortcuts -------------------------------------------------------------------------------

declare const SteamClient: any;
declare const appStore: any;
const SHORTCUT_KEY = "eacsteam.shortcuts";
const LAUNCH_KEY = "eacsteam.launchAfterBoot";

function knownShortcuts(): Record<string, number> {
  try { return JSON.parse(localStorage.getItem(SHORTCUT_KEY) ?? "{}"); } catch { return {}; }
}

async function ensureShortcuts(specs: EpicStatus["shortcuts"]): Promise<Record<string, number>> {
  const known = knownShortcuts();
  for (const s of specs) {
    if (known[s.name] && appStore?.GetAppOverviewByAppID?.(known[s.name])) continue;
    const id: number = await SteamClient.Apps.AddShortcut(s.name, s.exe, s.start_dir, s.launch_options);
    SteamClient.Apps.SetShortcutName(id, s.name);
    SteamClient.Apps.SetShortcutLaunchOptions(id, s.launch_options);
    known[s.name] = id;
  }
  localStorage.setItem(SHORTCUT_KEY, JSON.stringify(known));
  return known;
}

function runShortcut(appid: number) {
  SteamClient.Apps.RunGame(((BigInt(appid) << 32n) | 0x02000000n).toString(), "", -1, 100);
}

async function playFortnite() {
  const e = await epicStatus();
  if (!e.ok || !e.data) { showText("Can't find the launcher", e.error.join(" ")); return; }
  const ids = await ensureShortcuts(e.data.shortcuts);
  if (ids["Fortnite"]) runShortcut(ids["Fortnite"]);
}

// --- panel -----------------------------------------------------------------------------------------

function Content() {
  const [st, setSt] = useState<Status | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(true);
  const [checks, setChecks] = useState<CheckRow[] | null>(null);
  const [showChecks, setShowChecks] = useState(false);
  const [advanced, setAdvanced] = useState(false);
  const [showSteps, setShowSteps] = useState(false);
  const [pinned, setPinned] = useState<{ id: string; title?: string }[]>([]);
  const [job, setJob] = useState<{ id: string; title: string } | null>(null);
  const promptedUpdate = useRef(false);

  const refresh = async () => {
    const r = await getStatus();
    setLoading(false);
    if (r.ok && r.data) { setSt(r.data); setErr(""); setChecks(r.data.last_check?.results ?? null); }
    else setErr(r.error.join(" ") || "eacsteam isn't answering");
    setJob(await currentTask());
    return r.data;
  };

  useEffect(() => {
    refresh().then((s) => {
      if (!s) return;
      // "Restart and play": start Fortnite once SteamOS EAC is up
      const want = Number(localStorage.getItem(LAUNCH_KEY) ?? 0);
      if (want && s.booted === "eac" && Date.now() - want < 15 * 60 * 1000) {
        localStorage.removeItem(LAUNCH_KEY);
        playFortnite();
      }
      if (s.boot_update_needed && !promptedUpdate.current) {
        promptedUpdate.current = true;
        runAction("repair", "Update the boot files", { intro: `eacsteam is now ${s.version}.` }).then(refresh);
      }
    });
    if (advanced) kernelsAvailable().then((a) => a.ok && a.data && setPinned(a.data.pinned));
  }, [advanced]);

  const n = st?.next;
  const installed = !!st && st.esp_installed && st.boot_entry.length > 0;
  const entries = st?.last_sync?.entries ?? [];
  const passCount = checks?.filter((c) => c.status === "pass").length ?? 0;

  const doNext = async () => {
    if (!st || !n) return;
    switch (n.action) {
      case "setup":
        await runAction("setup", n.title, { mok: st.mok_enrolled === false && !st.mok_pending });
        break;
      case "repair":
        await runAction("repair", n.title);
        break;
      case "own-keys-clear":
        if (await explain("Clear the factory keys", <>
          Your current keys are already backed up. In the BIOS:
          <ol style={ol}>
            <li>Advanced mode, then Security, then Secure Boot</li>
            <li>Secure Boot Mode: Custom, Key Management: Clear Secure Boot keys</li>
            <li>Save and exit. SteamOS starts; open this panel again</li>
          </ol>
        </>, "Restart into the BIOS")) {
          const r = await bootTo("eac", "bios");
          if (!r.ok) showText("Can't restart into the BIOS", r.output);
        }
        return;
      case "reboot-bios":
        if (await explain("Turn Secure Boot on", <>
          <ol style={ol}>
            <li>Security, then Secure Boot: Enabled</li>
            <li>Save and exit. The Ally starts SteamOS EAC</li>
            {st.mok_pending && <li>A blue key screen appears: Enroll MOK, Continue, Yes, type your password (USB keyboard), Reboot</li>}
          </ol>
          <div style={{ ...small, marginTop: "8px" }}>Plain SteamOS then needs Secure Boot off (or your own keys, under Advanced).</div>
        </>, "Restart into the BIOS")) {
          const r = await bootTo("eac", "bios");
          if (!r.ok) showText("Can't restart into the BIOS", r.output);
        }
        return;
      case "reboot-eac":
        await restartInto("eac", n.fortnite_dir ? "Restart and play Fortnite" : "Restart into SteamOS EAC", !!n.fortnite_dir);
        return;
      case "switch-desktop":
        if (await explain("Sign in to Epic", <>
          The Epic launcher signs in through a web browser, which Game Mode doesn't have. It remembers you afterwards.
          <ol style={ol}>
            <li>Open Epic Games Launcher from the app menu and sign in</li>
            <li>Install Fortnite</li>
            <li>Return to Gaming Mode (desktop icon)</li>
          </ol>
        </>, "Switch to Desktop")) {
          const r = await switchDesktop();
          if (!r.ok) showText("Couldn't switch", r.output);
        }
        return;
      case "check":
        setShowChecks(true);
        return;
      case "play":
        await playFortnite();
        return;
    }
    refresh();
  };

  const restartInto = async (target: string, title: string, andPlay = false) => {
    if (!(await explain(title, target === "stock" ? "Starts Valve's own boot entry once." :
      andPlay ? "Fortnite starts by itself once SteamOS EAC is up." : "This boot only; the usual default applies afterwards.",
      "Restart"))) return;
    if (andPlay) localStorage.setItem(LAUNCH_KEY, String(Date.now()));
    const r = await bootTo(target, "reboot");
    if (!r.ok) { localStorage.removeItem(LAUNCH_KEY); showText("Can't restart there", r.output); }
  };

  const advancedAction = async (action: string, title: string, arg = "") => {
    await runAction(action, title, { arg });
    refresh();
  };

  if (loading) return <PanelSection><PanelSectionRow><div style={small}>Loading…</div></PanelSectionRow></PanelSection>;

  return (
    <>
      {err && (
        <PanelSection>
          <PanelSectionRow><Field label="eacsteam isn't answering" description={err} /></PanelSectionRow>
        </PanelSection>
      )}

      {job && (
        <PanelSection>
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={async () => { await showJob(job.id, job.title); refresh(); }}>
              {job.title}: running…
            </ButtonItem>
          </PanelSectionRow>
        </PanelSection>
      )}

      {st && n && (
        <PanelSection>
          {n.action !== "unsupported" && st.progress?.length > 0 && (
            <PanelSectionRow><Steps progress={st.progress} open={showSteps} onToggle={() => setShowSteps(!showSteps)} /></PanelSectionRow>
          )}
          <PanelSectionRow>
            <div style={{ fontSize: "15px", fontWeight: 600, marginBottom: "2px" }}>
              {n.action === "play" ? "Ready to play" : n.title}
            </div>
            <div style={small}>{n.detail}</div>
            {st.setup_failed && (
              <div style={{ ...small, color: BAD, marginTop: "4px" }}>Last run stopped: {st.setup_failed.error}</div>
            )}
          </PanelSectionRow>
          {n.action !== "unsupported" && (
            <PanelSectionRow>
              <ButtonItem layout="below" onClick={doNext}>
                {{
                  setup: n.title, repair: "Update boot files", "own-keys-clear": "Restart into the BIOS",
                  "reboot-bios": "Restart into the BIOS", "reboot-eac": n.fortnite_dir ? "Restart and play" : "Restart into SteamOS EAC",
                  "switch-desktop": "Switch to Desktop", check: "Show what fails", play: "Play Fortnite", unsupported: "",
                }[n.action]}
              </ButtonItem>
            </PanelSectionRow>
          )}
          {n.action === "switch-desktop" && (
            <PanelSectionRow>
              <ButtonItem layout="below" onClick={playFortnite}>Already installed? Play</ButtonItem>
            </PanelSectionRow>
          )}
        </PanelSection>
      )}

      {installed && (() => {
        // "SteamOS" is the normal system: through eacsteam with your own keys (works with Secure
        // Boot on), otherwise Valve's own boot entry (needs Secure Boot off)
        const own = entries.includes("sb");
        const normal = own ? "sb" : "stock";
        const normalBlocked = !own && !!st?.secure_boot;
        return (
          <PanelSection title="Boot">
            <PanelSectionRow>
              <DropdownItem label="Starts by default"
                description={st?.firmware_default === "stock" && st?.secure_boot
                  ? "Valve's boot loader can't start with Secure Boot on, so the Ally skips to the next entry"
                  : undefined}
                rgOptions={[
                  { data: "eac", label: "SteamOS EAC" },
                  { data: normal, label: "SteamOS" },
                  ...(own && st?.firmware_default === "stock" ? [{ data: "stock", label: "SteamOS (Valve's boot loader)" }] : []),
                  ...(st?.firmware_default === "other" ? [{ data: "other", label: "Something else" }] : []),
                ]}
                selectedOption={st?.firmware_default ?? "stock"}
                onChange={async (o) => {
                  if (o.data === "other" || o.data === st?.firmware_default) return;
                  await runAction(`default-${o.data}`, `Start ${o.label} by default`);
                  refresh();
                }} />
            </PanelSectionRow>
            <PanelSectionRow>
              <ButtonItem layout="below" disabled={st?.booted === "eac"} onClick={() => restartInto("eac", "Restart into SteamOS EAC")}>
                Restart into SteamOS EAC
              </ButtonItem>
            </PanelSectionRow>
            <PanelSectionRow>
              {normalBlocked ? (
                <ButtonItem layout="below" description="Needs Secure Boot off: restarts into the BIOS. Your own keys (Advanced) remove this step."
                  onClick={async () => { const r = await bootTo("eac", "bios"); if (!r.ok) showText("Can't restart", r.output); }}>
                  Restart into SteamOS (via BIOS)
                </ButtonItem>
              ) : (
                <ButtonItem layout="below" disabled={st?.booted === normal || (!own && st?.booted === null)}
                  onClick={() => restartInto(normal, "Restart into SteamOS")}>
                  Restart into SteamOS
                </ButtonItem>
              )}
            </PanelSectionRow>
          </PanelSection>
        );
      })()}

      {installed && (
        <PanelSection title="Anti-cheat checks">
          <PanelSectionRow>
            <Field label={checks ? `${passCount} of ${checks.length} pass` : "Not checked on this boot"}
              description={st?.booted === "eac" ? "Epic's published requirements, on this boot" : "Only meaningful on SteamOS EAC"}
              onActivate={() => setShowChecks(!showChecks)} highlightOnFocus={true} focusable={true} />
          </PanelSectionRow>
          {showChecks && checks?.map((c) => (
            <PanelSectionRow key={c.requirement}>
              <Field icon={<StatusIcon status={c.status} />} label={c.requirement} description={c.detail} bottomSeparator="none" />
            </PanelSectionRow>
          ))}
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={async () => {
              const r = await runCheck();
              if (r.data) { setChecks(r.data); setShowChecks(true); } else showText("Check failed", r.error.join(" "));
            }}>Check again</ButtonItem>
          </PanelSectionRow>
        </PanelSection>
      )}

      {st && !st.steam_deck && (
        <PanelSection title="Advanced">
          <PanelSectionRow>
            <ToggleField label="Show advanced options" checked={advanced} onChange={setAdvanced} />
          </PanelSectionRow>
          {advanced && installed && (
            <>
              {st.kernels.length > 0 && (
                <PanelSectionRow>
                  <DropdownItem label="EAC kernel" rgOptions={st.kernels.map((k) => ({ data: k.id, label: k.title }))}
                    selectedOption={st.active_kernel}
                    onChange={(o) => o.data !== st.active_kernel && advancedAction("kernel-select", `Switch to ${o.label}`, o.data)} />
                </PanelSectionRow>
              )}
              {pinned.filter((p) => !st.kernels.some((k) => k.id === p.id)).map((p) => (
                <PanelSectionRow key={p.id}>
                  <ButtonItem layout="below" onClick={() => advancedAction("kernel-add", `Add ${p.title ?? p.id}`, p.id)}>
                    Add kernel: {p.title ?? p.id}
                  </ButtonItem>
                </PanelSectionRow>
              ))}
              {st.kernels.filter((k) => k.id !== st.active_kernel).map((k) => (
                <PanelSectionRow key={k.id}>
                  <ButtonItem layout="below" onClick={() => advancedAction("kernel-remove", `Remove ${k.title}`, k.id)}>
                    Remove kernel: {k.title}
                  </ButtonItem>
                </PanelSectionRow>
              ))}
              {n?.key_mode === "factory" && (
                <PanelSectionRow>
                  <ButtonItem layout="below"
                    description="Lets plain SteamOS start with Secure Boot on too, so switching never needs the BIOS. Needs one key reset in the BIOS."
                    onClick={async () => {
                      if (await runAction("own-keys", "Use your own Secure Boot keys")) await runAction("setup", "Set up your own keys");
                      refresh();
                    }}>Use my own Secure Boot keys</ButtonItem>
                </PanelSectionRow>
              )}
              <PanelSectionRow>
                <ButtonItem layout="below" onClick={() => advancedAction("sb-backup", "Back up the Secure Boot keys")}>Back up Secure Boot keys</ButtonItem>
              </PanelSectionRow>
              <PanelSectionRow>
                <ButtonItem layout="below" onClick={async () => {
                  const e = await epicStatus();
                  if (!e.ok || !e.data?.installed) { showText("Launcher not installed", e.error.join(" ")); return; }
                  await ensureShortcuts(e.data.shortcuts);
                  toaster.toast({ title: "eacsteam", body: "Epic Games Launcher and Fortnite are in your library" });
                }}>Add launcher and Fortnite to Steam</ButtonItem>
              </PanelSectionRow>
              <PanelSectionRow>
                <ButtonItem layout="below" onClick={() => advancedAction("epic-update", "Re-download the Epic launcher")}>Re-download Epic launcher</ButtonItem>
              </PanelSectionRow>
              <PanelSectionRow>
                <ButtonItem layout="below" onClick={() => advancedAction(n?.eac_ready ? "eac-uninstall" : "eac-install",
                  n?.eac_ready ? "Remove Easy Anti-Cheat's service" : "Install Easy Anti-Cheat's service")}>
                  {n?.eac_ready ? "Remove Easy Anti-Cheat service" : "Install Easy Anti-Cheat service"}
                </ButtonItem>
              </PanelSectionRow>
              {st.mok_pending && (
                <PanelSectionRow>
                  <ButtonItem layout="below" onClick={() => advancedAction("mok-cancel", "Cancel the key request")}>Cancel key request</ButtonItem>
                </PanelSectionRow>
              )}
              <PanelSectionRow>
                <ButtonItem layout="below" onClick={() => advancedAction("repair", "Repair")}>Repair</ButtonItem>
              </PanelSectionRow>
            </>
          )}
          {advanced && (
            <>
              <PanelSectionRow>
                <ButtonItem layout="below" onClick={async () => {
                  const c = await updateCheck("stable");
                  if (!c.ok || !c.data) { showText("Update check failed", c.error.join(" ")); return; }
                  if (!c.data.update_available) { toaster.toast({ title: "eacsteam", body: `Up to date (${c.data.installed})` }); return; }
                  await runAction("self-update", `Update to ${c.data.version}`, { intro: "The boot files are refreshed right after." });
                  refresh();
                }}>Check for updates</ButtonItem>
              </PanelSectionRow>
              <PanelSectionRow>
                <ButtonItem layout="below" onClick={() => advancedAction("self-rollback", "Go back to the previous version")}>Undo last update</ButtonItem>
              </PanelSectionRow>
              {installed && (
                <PanelSectionRow>
                  <ButtonItem layout="below" onClick={() => advancedAction("uninstall", "Remove eacsteam's boot entry")}>Remove boot entry</ButtonItem>
                </PanelSectionRow>
              )}
              <PanelSectionRow>
                <ButtonItem layout="below" description="Boot entry, kernels and eacsteam's own code. Keys, Epic and Fortnite stay."
                  onClick={() => advancedAction("uninstall-purge", "Remove everything eacsteam installed")}>Remove everything</ButtonItem>
              </PanelSectionRow>
              <PanelSectionRow>
                <div style={{ ...small, fontSize: "11px" }}>
                  eacsteam {st.version}
                  {st.esp_free_mib !== null ? ` · ${st.esp_free_mib} MiB free on the EFI partition` : ""}
                </div>
              </PanelSectionRow>
            </>
          )}
        </PanelSection>
      )}
    </>
  );
}

export default definePlugin(() => ({
  name: "eacsteam",
  titleView: <div className={staticClasses.Title}>eacsteam</div>,
  content: <Content />,
  icon: <FaShieldAlt />,
  onDismount() {},
}));
