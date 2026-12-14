import {
  ButtonItem,
  ConfirmModal,
  DropdownItem,
  Field,
  ModalRoot,
  Navigation,
  QuickAccessTab,
  PanelSection,
  PanelSectionRow,
  ProgressBar,
  Spinner,
  TextField,
  ToggleField,
  showModal,
  staticClasses,
} from "@decky/ui";
import { callable, definePlugin } from "@decky/api";
import { createContext, useContext, useEffect, useRef, useState } from "react";
import { LABEL, panelView, type CheckRow, type Prog, type Status } from "./view";
import { FaCheck, FaCircle, FaExclamationTriangle, FaShieldAlt, FaTimes } from "react-icons/fa";

// --- backend -------------------------------------------------------------------------------------

type JsonResult<T> = { ok: boolean; data: T | null; error: string[] };
type TextResult = { ok: boolean; output: string };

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
const setDefault = callable<[entry: string], TextResult>("set_default");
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

const STATE_COLOR: Record<Prog["state"], string> = {
  done: GOOD, failed: BAD, waiting: "#e8a33d", todo: "rgba(255,255,255,0.15)", skip: "rgba(255,255,255,0.08)",
};

const StatusIcon = ({ status }: { status: string }) =>
  status === "pass" ? <FaCheck color={GOOD} size={11} /> :
  status === "fail" ? <FaTimes color={BAD} size={11} /> :
  status === "warn" ? <FaExclamationTriangle color="#e8a33d" size={11} /> : <FaCircle color={MUTED} size={8} />;

// --- jobs ------------------------------------------------------------------------------------------

/** Live view of a running `--apply` job. Resolves with its exit code. */
interface JobView { lines: string[]; progress: string; code: number | null | undefined }

/** Live view of a running `--apply` job. Polling runs outside the window, so closing it only
 * hides the output; the promise still resolves (true on success) when the job ends. */
function showJob(id: string, title: string): Promise<boolean> {
  const view: JobView = { lines: [], progress: "", code: undefined };
  const listeners = new Set<(v: JobView) => void>();
  const emit = () => listeners.forEach((f) => f({ ...view }));

  const done = (async () => {
    let since = 0;
    for (;;) {
      const p = await poll(id, since);
      since = p.next;
      if (p.lines.length) view.lines = [...view.lines, ...p.lines].slice(-400);
      view.progress = p.progress;
      if (p.done) { view.code = p.code; emit(); return p.code === 0; }
      emit();
      await new Promise((r) => setTimeout(r, 700));
    }
  })();

  const Job = ({ closeModal }: { closeModal?: () => void }) => {
    const [v, setV] = useState<JobView>({ ...view });
    const end = useRef<HTMLDivElement>(null);
    useEffect(() => { listeners.add(setV); return () => { listeners.delete(setV); }; }, []);
    useEffect(() => end.current?.scrollIntoView({ block: "end" }), [v.lines.length]);
    const running = v.code === undefined;
    return (
      <ModalRoot closeModal={closeModal} bAllowFullSize={true}>
        <div className={staticClasses.Title} style={{ marginBottom: "6px" }}>
          {running ? title : v.code === 0 ? `${title}: done` : `${title}: stopped`}
        </div>
        <div style={{ ...small, marginBottom: "8px" }}>
          {running ? "You can close this; it keeps running." : v.code === 0 ? "" : "Nothing after the failing step was changed."}
        </div>
        {running && <ProgressBar indeterminate={true} />}
        {v.progress && <div style={{ ...small, ...mono, marginTop: "6px" }}>{v.progress}</div>}
        <div style={{ ...mono, maxHeight: "50vh", overflowY: "auto", marginTop: "8px", background: "rgba(0,0,0,0.25)", padding: "8px", borderRadius: "4px" }}>
          {v.lines.join("\n") || "starting…"}
          <div ref={end} />
        </div>
      </ModalRoot>
    );
  };
  showModal(<Job />);
  return done;
}

function MokPassword({ onDone }: { onDone: (pw: string | null) => void }) {
  const [pw, setPw] = useState("");
  const [again, setAgain] = useState("");
  const bad = pw.length > 0 && again.length > 0 && pw !== again;
  return (
    <ConfirmModal strTitle="One-time password" strOKButtonText="Continue" bOKDisabled={!pw || pw !== again}
      onOK={() => onDone(pw)} onCancel={() => onDone(null)}>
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
    const pw = await new Promise<string | null>((resolve) => showModal(<MokPassword onDone={resolve} />));
    if (pw === null) return false;
    password = pw;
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

const playResult = callable<[], { ok: boolean; code?: string; message?: string; time: number } | null>("play_result");
const artwork = callable<[], { images: { asset: number; data: string; type: "png" | "jpg" }[]; logo_position: object | null }>("artwork");

function knownShortcuts(): Record<string, number> {
  try { return JSON.parse(localStorage.getItem(SHORTCUT_KEY) ?? "{}"); } catch { return {}; }
}

function shortcutExists(id: number | undefined) {
  return !!id && !!appStore?.GetAppOverviewByAppID?.(id);
}

function fortniteShortcut(): number | null {
  const id = knownShortcuts()["Fortnite"];
  return shortcutExists(id) ? id : null;
}

async function applyArtwork(id: number) {
  const art = await artwork();
  for (const img of art.images) await SteamClient.Apps.SetCustomArtworkForApp(id, img.data, img.type, img.asset);
  if (art.images.length && art.logo_position) {
    await SteamClient.Apps.SetCustomLogoPositionForApp(id, JSON.stringify({ nVersion: 1, logoPosition: art.logo_position }));
  }
}

/** Make the shortcuts match `specs` (just Fortnite now). Existing ones are updated in place, so
 * their artwork stays; shortcuts this plugin made earlier and no longer wants are removed. */
async function ensureShortcuts(specs: EpicStatus["shortcuts"]): Promise<Record<string, number>> {
  const known = knownShortcuts();
  for (const [name, id] of Object.entries(known)) {
    if (!specs.some((s) => s.name === name)) {
      if (shortcutExists(id)) SteamClient.Apps.RemoveShortcut(id);
      delete known[name];
    }
  }
  for (const s of specs) {
    if (shortcutExists(known[s.name])) {
      SteamClient.Apps.SetShortcutExe(known[s.name], s.exe);
      SteamClient.Apps.SetShortcutStartDir(known[s.name], s.start_dir);
      SteamClient.Apps.SetShortcutLaunchOptions(known[s.name], s.launch_options);
      continue;
    }
    const id: number = await SteamClient.Apps.AddShortcut(s.name, s.exe, s.start_dir, s.launch_options);
    SteamClient.Apps.SetShortcutName(id, s.name);
    SteamClient.Apps.SetShortcutLaunchOptions(id, s.launch_options);
    known[s.name] = id;
    try { await applyArtwork(id); } catch { /* cosmetic */ }
  }
  localStorage.setItem(SHORTCUT_KEY, JSON.stringify(known));
  return known;
}

function runShortcut(appid: number) {
  SteamClient.Apps.RunGame(((BigInt(appid) << 32n) | 0x02000000n).toString(), "", -1, 100);
}

async function addFortnite() {
  const e = await epicStatus();
  if (!e.ok || !e.data) { showText("Can't find the launcher", e.error.join(" ")); return null; }
  return (await ensureShortcuts(e.data.shortcuts))["Fortnite"] ?? null;
}

async function playFortnite() {
  const id = await addFortnite();
  if (id) runShortcut(id);
}

/** The shortcut ran `eacsteam play` and it refused: say why and offer the fix. */
function showPlayProblem(r: { code?: string; message?: string }) {
  const fix: Record<string, [string, () => void]> = {
    "not-eac": ["Restart and play", () => {
      localStorage.setItem(LAUNCH_KEY, String(Date.now()));
      bootTo("eac", "reboot");
    }],
    "no-fortnite": ["Switch to Desktop", () => { switchDesktop(); }],
  };
  const [label, run] = fix[r.code ?? ""] ?? ["Open eacsteam", () => Navigation.OpenQuickAccessMenu(QuickAccessTab.Decky)];
  showModal(
    <ConfirmModal strTitle="Fortnite didn't start" strOKButtonText={label} strCancelButtonText="Close" onOK={run}>
      {r.message}
    </ConfirmModal>,
  );
}

// --- panel -----------------------------------------------------------------------------------------

// One thing at a time: every control is disabled while an action runs, so a second press
// can't open a second dialog.
const Busy = createContext<{ busy: boolean; guard: (fn: () => Promise<unknown> | unknown) => () => void }>({
  busy: false, guard: (fn) => () => { fn(); },
});

function Btn(props: React.ComponentProps<typeof ButtonItem>) {
  const { busy, guard } = useContext(Busy);
  return <ButtonItem {...props} disabled={busy || props.disabled}
    onClick={props.onClick ? guard(props.onClick as () => unknown) : undefined} />;
}

function Pick(props: React.ComponentProps<typeof DropdownItem>) {
  const { busy, guard } = useContext(Busy);
  return <DropdownItem {...props} disabled={busy || props.disabled}
    onChange={(o) => guard(() => props.onChange?.(o))()} />;
}

function Content() {
  const [st, setSt] = useState<Status | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(true);
  const [checks, setChecks] = useState<CheckRow[] | null>(null);
  const [showChecks, setShowChecks] = useState(false);
  const [more, setMore] = useState(false);
  const [pinned, setPinned] = useState<{ id: string; title?: string }[]>([]);
  const [job, setJob] = useState<{ id: string; title: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const busyRef = useRef(false);
  const guard = (fn: () => Promise<unknown> | unknown) => async () => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setNote("");
    try { await fn(); } finally { busyRef.current = false; setBusy(false); }
  };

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
      // "Play" from another entry: start Fortnite once SteamOS + EAC is up
      const want = Number(localStorage.getItem(LAUNCH_KEY) ?? 0);
      if (s && want && s.booted === "eac" && Date.now() - want < 15 * 60 * 1000) {
        localStorage.removeItem(LAUNCH_KEY);
        playFortnite();
      }
    });
  }, []);
  useEffect(() => {
    if (more) kernelsAvailable().then((a) => a.ok && a.data && setPinned(a.data.pinned));
  }, [more]);

  const n = st?.next;
  const [hasShortcut, setHasShortcut] = useState(() => fortniteShortcut() !== null);
  const v = panelView(st ? { ...st, last_check: checks ? { time: 0, results: checks } : st.last_check } : null, { hasShortcut });

  const restart = async (target: string, play = false) => {
    if (play) localStorage.setItem(LAUNCH_KEY, String(Date.now()));
    setNote("Restarting…");
    const r = await bootTo(target, "reboot");
    if (!r.ok) { localStorage.removeItem(LAUNCH_KEY); setNote(""); showText("Couldn't restart", r.output); }
  };

  const bios = async (title: string, body: React.ReactNode) => {
    if (!(await explain(title, body, "Restart into the BIOS"))) return;
    const r = await bootTo("eac", "bios");
    if (!r.ok) showText("Couldn't restart into the BIOS", r.output);
  };

  const signIn = async () => {
    if (!(await explain("Sign in to Epic", <>
      The Epic launcher signs in through a web browser, which Game Mode doesn't have. It remembers you afterwards.
      <ol style={ol}>
        <li>Open Epic Games Launcher from the app menu and sign in</li>
        <li>Install Fortnite</li>
        <li>Return to Gaming Mode (icon on the desktop)</li>
      </ol>
    </>, "Switch to Desktop"))) return;
    const r = await switchDesktop();
    if (!r.ok) showText("Couldn't switch to Desktop", r.output);
  };

  const act = async (action: string, title: string, opts: { arg?: string; mok?: boolean } = {}) => {
    await runAction(action, title, opts);
    await refresh();
  };

  const doNext = async () => {
    if (!st || !n) return;
    switch (n.action) {
      case "setup":
        return act("setup", n.title, { mok: st.mok_enrolled === false && !st.mok_pending });
      case "repair":
        return act("repair", n.title);
      case "own-keys-clear":
        return bios("Clear the factory keys", <>
          Your keys are backed up first. In the BIOS:
          <ol style={ol}>
            <li>Advanced mode, Security, Secure Boot</li>
            <li>Secure Boot Mode: Custom, then Key Management: Clear Secure Boot keys</li>
            <li>Save and exit, then open this panel again</li>
          </ol>
        </>);
      case "reboot-bios":
        return bios("Turn Secure Boot on", <>
          <ol style={ol}>
            <li>Security, Secure Boot: Enabled</li>
            <li>Save and exit. It starts SteamOS + EAC</li>
            {st.mok_pending && <li>On the blue key screen: Enroll MOK, Continue, Yes, your password (USB keyboard), Reboot</li>}
          </ol>
        </>);
      case "reboot-eac":
        return restart("eac", !!n.fortnite_dir);
      case "switch-desktop":
        return signIn();
      case "check":
        setShowChecks(true);
        return;
      case "play":
        return playFortnite();
    }
  };

  if (loading) return <PanelSection><PanelSectionRow><div style={small}>Loading…</div></PanelSectionRow></PanelSection>;

  return (
    <Busy.Provider value={{ busy, guard }}>
      {(busy || note || err || job) && (
        <PanelSection>
          {(busy || note) && (
            <PanelSectionRow>
              <div style={{ ...small, display: "flex", alignItems: "center", gap: "8px", minHeight: "20px" }}>
                {busy && <Spinner style={{ width: "14px", height: "14px" }} />}
                {busy ? "Working…" : note}
              </div>
            </PanelSectionRow>
          )}
          {err && <PanelSectionRow><Field label="eacsteam isn't answering" description={err} /></PanelSectionRow>}
          {job && (
            <PanelSectionRow>
              <Btn layout="below" onClick={async () => { await showJob(job.id, job.title); await refresh(); }}>
                {job.title}: running, show
              </Btn>
            </PanelSectionRow>
          )}
        </PanelSection>
      )}

      {v.mode === "unsupported" && st && (
        <PanelSection>
          <PanelSectionRow><Field label={st.next.title} description={v.summary} /></PanelSectionRow>
        </PanelSection>
      )}

      {v.mode === "setup" && v.next && (
        <PanelSection title="Setup">
          {v.steps.map((p) => (
            <PanelSectionRow key={p.id}>
              <div style={{ display: "flex", gap: "8px", alignItems: "baseline", padding: "2px 0" }}>
                <span style={{ width: "12px", color: STATE_COLOR[p.state], fontWeight: 700 }}>
                  {p.state === "done" ? "✓" : p.state === "failed" ? "!" : p.state === "waiting" ? "…" : "○"}
                </span>
                <span style={{ fontSize: "13px", color: p.state === "done" ? MUTED : "#dcdedf" }}>
                  {p.title}
                  {p.state !== "done" && p.detail && <span style={{ ...small, display: "block" }}>{p.detail}</span>}
                </span>
              </div>
            </PanelSectionRow>
          ))}
          {v.failedRun && (
            <PanelSectionRow><div style={{ ...small, color: BAD }}>Last run stopped: {v.failedRun}</div></PanelSectionRow>
          )}
          <PanelSectionRow>
            <Btn layout="below" description={v.next.action === "setup" ? v.next.detail : undefined} onClick={doNext}>{v.next.label}</Btn>
          </PanelSectionRow>
        </PanelSection>
      )}

      {v.mode === "ready" && st && (
        <PanelSection>
          <PanelSectionRow>
            <Field label={LABEL[v.running]} focusable={v.running === "eac" && !!checks} highlightOnFocus={true}
              onActivate={() => setShowChecks(!showChecks)} description={v.summary} />
          </PanelSectionRow>
          {showChecks && checks?.map((c) => (
            <PanelSectionRow key={c.requirement}>
              <Field icon={<StatusIcon status={c.status} />} label={c.requirement} description={c.detail} bottomSeparator="none" />
            </PanelSectionRow>
          ))}
          {showChecks && (
            <PanelSectionRow>
              <Btn layout="below" onClick={async () => {
                const r = await runCheck();
                if (r.data) setChecks(r.data); else showText("Couldn't run the checks", r.error.join(" "));
              }}>Check again</Btn>
            </PanelSectionRow>
          )}
          {v.bootUpdate && (
            <PanelSectionRow><Btn layout="below" onClick={() => act("repair", "Update the boot files")}>Update boot files</Btn></PanelSectionRow>
          )}
          <PanelSectionRow>
            {v.play === "sign-in" ? (
              <Btn layout="below" onClick={signIn}>Sign in to Epic and install Fortnite</Btn>
            ) : v.play === "add-shortcut" ? (
              <Btn layout="below" description="Adds a Fortnite shortcut to your library"
                onClick={async () => { if (await addFortnite()) { setHasShortcut(true); setNote("Fortnite is in your library"); } }}>
                Add Fortnite to Steam
              </Btn>
            ) : v.play === "play" ? (
              <Btn layout="below" onClick={playFortnite}>Play Fortnite</Btn>
            ) : (
              <Btn layout="below" description="Restarts into SteamOS + EAC first" onClick={() => restart("eac", true)}>Play Fortnite</Btn>
            )}
          </PanelSectionRow>
        </PanelSection>
      )}

      {v.restart.length > 0 && st && (
        <PanelSection title="Restart into">
          {v.restart.map((e) => (
            <PanelSectionRow key={e.id}>
              {e.viaBios ? (
                <Btn layout="below" description="Needs Secure Boot off; opens the BIOS" onClick={() => bios("SteamOS needs Secure Boot off",
                  <ol style={ol}><li>Security, Secure Boot: Disabled</li><li>Save and exit</li></ol>)}>{e.label}</Btn>
              ) : (
                <Btn layout="below" onClick={() => restart(e.id)}>{e.label}</Btn>
              )}
            </PanelSectionRow>
          ))}
          <PanelSectionRow>
            <Pick label="Starts by default"
              rgOptions={v.defaults.map((d) => ({ data: d.id, label: d.label }))}
              selectedOption={v.defaultSelected}
              onChange={async (o) => {
                if (o.data === "other" || o.data === st.firmware_default) return;
                const r = await setDefault(o.data);
                if (r.ok) setNote(`${o.label} now starts by default`);
                else showText("Couldn't change the default", r.output);
                await refresh();
              }} />
          </PanelSectionRow>
        </PanelSection>
      )}

      {v.showMore && st && (
        <PanelSection>
          <PanelSectionRow>
            <ToggleField label="More" checked={more} onChange={setMore} />
          </PanelSectionRow>
        </PanelSection>
      )}

      {more && st && v.mode === "ready" && (
        <>
          <PanelSection title="Kernel">
            <PanelSectionRow>
              <Pick label="SteamOS + EAC kernel"
                rgOptions={[
                  ...st.kernels.map((k) => ({ data: `use:${k.id}`, label: k.title })),
                  ...pinned.filter((p) => !st.kernels.some((k) => k.id === p.id))
                    .map((p) => ({ data: `add:${p.id}`, label: `Download ${p.title ?? p.id}` })),
                ]}
                selectedOption={`use:${st.active_kernel}`}
                onChange={async (o) => {
                  const [op, id] = String(o.data).split(/:(.*)/);
                  if (op === "use" && id !== st.active_kernel) await act("kernel-select", `Use ${String(o.label)}`, { arg: id });
                  if (op === "add") await act("kernel-add", String(o.label), { arg: id });
                }} />
            </PanelSectionRow>
            {st.kernels.length > 1 && (
              <PanelSectionRow>
                <Pick label="Remove a kernel"
                  rgOptions={[{ data: "", label: "—" }, ...st.kernels.filter((k) => k.id !== st.active_kernel)
                    .map((k) => ({ data: k.id, label: k.title }))]}
                  selectedOption=""
                  onChange={async (o) => { if (o.data) await act("kernel-remove", `Remove ${o.label}`, { arg: String(o.data) }); }} />
              </PanelSectionRow>
            )}
          </PanelSection>

          <PanelSection title="Secure Boot keys">
            <PanelSectionRow>
              <Field label={n?.key_mode === "owner" ? "Your own keys" : "Factory keys"}
                description={n?.key_mode === "owner" ? "SteamOS (Secure Boot) is available"
                  : "SteamOS needs Secure Boot off. Your own keys add SteamOS (Secure Boot)."} />
            </PanelSectionRow>
            {n?.key_mode === "factory" && (
              <PanelSectionRow>
                <Btn layout="below" description="One key reset in the BIOS"
                  onClick={async () => { if (await runAction("own-keys", "Use your own keys")) await act("setup", "Set up your own keys"); }}>
                  Use my own keys
                </Btn>
              </PanelSectionRow>
            )}
            <PanelSectionRow>
              <Btn layout="below" onClick={() => act("sb-backup", "Back up the Secure Boot keys")}>Back up keys</Btn>
            </PanelSectionRow>
          </PanelSection>

          <PanelSection title="Epic and anti-cheat">
            <PanelSectionRow>
              <Btn layout="below" onClick={async () => {
                if (await addFortnite()) { setHasShortcut(true); setNote("Fortnite shortcut is up to date"); }
              }}>Add or fix the Fortnite shortcut</Btn>
            </PanelSectionRow>
            <PanelSectionRow>
              <Btn layout="below" onClick={() => act("epic-update", "Download the Epic launcher again")}>Download launcher again</Btn>
            </PanelSectionRow>
            <PanelSectionRow>
              <Btn layout="below" onClick={() => act(n?.eac_ready ? "eac-uninstall" : "eac-install",
                n?.eac_ready ? "Remove the anti-cheat service" : "Install the anti-cheat service")}>
                {n?.eac_ready ? "Remove anti-cheat service" : "Install anti-cheat service"}
              </Btn>
            </PanelSectionRow>
          </PanelSection>
        </>
      )}

      {more && st && (
        <PanelSection title={`eacsteam ${st.version}`}>
          <PanelSectionRow>
            <Btn layout="below" onClick={async () => {
              const c = await updateCheck("stable");
              if (!c.ok || !c.data) { showText("Couldn't check for updates", c.error.join(" ")); return; }
              if (!c.data.update_available) { setNote(`Up to date (${c.data.installed})`); return; }
              await act("self-update", `Update to ${c.data.version}`);
            }}>Check for updates</Btn>
          </PanelSectionRow>
          <PanelSectionRow>
            <Btn layout="below" onClick={() => act("self-rollback", "Go back to the previous version")}>Undo last update</Btn>
          </PanelSectionRow>
          <PanelSectionRow>
            <Btn layout="below" onClick={() => act("repair", "Repair")}>Repair</Btn>
          </PanelSectionRow>
          <PanelSectionRow>
            <Pick label="Uninstall"
              rgOptions={[{ data: "", label: "—" }, { data: "uninstall", label: "Boot entry only" },
                { data: "uninstall-purge", label: "Everything" }]}
              selectedOption=""
              onChange={async (o) => { if (o.data) await act(String(o.data), o.data === "uninstall" ? "Remove the boot entry" : "Remove everything eacsteam installed"); }} />
          </PanelSectionRow>
          {st.esp_free_mib !== null && (
            <PanelSectionRow><div style={{ ...small, fontSize: "11px" }}>{st.esp_free_mib} MiB free on the EFI partition</div></PanelSectionRow>
          )}
        </PanelSection>
      )}
    </Busy.Provider>
  );
}

export default definePlugin(() => {
  // the Fortnite shortcut runs `eacsteam play`; when it exits without starting the game, say why
  const lifetime = SteamClient.GameSessions.RegisterForAppLifetimeNotifications(
    async (n: { unAppID: number; bRunning: boolean }) => {
      if (n.bRunning || n.unAppID !== fortniteShortcut()) return;
      const r = await playResult();
      if (r && !r.ok) showPlayProblem(r);
    });
  // keep an existing shortcut pointed at `eacsteam play` (older versions started the launcher
  // directly); quietly, nothing is created here
  if (fortniteShortcut()) {
    epicStatus().then((e) => { if (e.ok && e.data) ensureShortcuts(e.data.shortcuts); }).catch(() => {});
  }
  return {
    name: "eacsteam",
    titleView: <div className={staticClasses.Title}>eacsteam</div>,
    content: <Content />,
    icon: <FaShieldAlt />,
    onDismount() { lifetime?.unregister?.(); },
  };
});
