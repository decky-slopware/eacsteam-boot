import {
  ButtonItem,
  ConfirmModal,
  DropdownItem,
  Field,
  PanelSection,
  PanelSectionRow,
  TextField,
  showModal,
  staticClasses,
} from "@decky/ui";
import { callable, definePlugin, toaster } from "@decky/api";
import { useEffect, useState } from "react";
import { FaShieldAlt } from "react-icons/fa";

// --- backend calls -------------------------------------------------------------------------------

type JsonResult<T> = { ok: boolean; data: T | null; error: string[] };
type TextResult = { ok: boolean; output: string };

interface Status {
  version: string;
  booted: string | null;
  secure_boot: boolean | null;
  setup_mode: boolean | null;
  sb_keys_created: boolean;
  esp_installed: boolean;
  boot_entry: { num: string; in_order: boolean }[];
  kernels: { id: string; kver: string; trust: string; title: string }[];
  active_kernel: string | null;
  last_sync: { ok: boolean | null; message?: string; slot?: string; entries?: string[] } | null;
  next_boot: string;
  mok_pending: boolean;
  mok_enrolled: boolean | null; // null: unknown from this boot (no shim) or not a MOK kernel
  etc_problems: string[] | null;
}
interface CheckRow { requirement: string; status: string; detail: string }
interface EacUnit { unit: string; enabled: string; active: string }
interface EacStatus {
  booted_eac: boolean;
  unit_dir_writable: boolean;
  units: EacUnit[];
  approval_window_open: boolean;
  launcher_installed: boolean;
  ready: boolean;
}

const getStatus = callable<[], JsonResult<Status>>("status");
const runCheck = callable<[], JsonResult<CheckRow[]>>("check");
const eacStatus = callable<[], JsonResult<EacStatus>>("eac_status");
const eacStart = callable<[], TextResult>("eac_start");
const bootTo = callable<[target: string, reboot: boolean], TextResult>("boot");
const setDefault = callable<[entry: string], TextResult>("set_default");
const kernelOp = callable<[op: string, kid: string], TextResult>("kernel");
const kernelsAvailable = callable<[], JsonResult<{ pinned: { id: string; title?: string }[] }>>("kernels_available");
interface EpicStatus {
  installed: boolean;
  wrapper: boolean;
  url_handler: boolean;
  fuse: boolean;
  shortcuts: { name: string; exe: string; start_dir: string; launch_options: string }[];
}
const updateCheck = callable<[], JsonResult<{ installed: string; version: string; update_available: boolean }>>("update_check");
const epicStatus = callable<[], JsonResult<EpicStatus>>("epic_status");
const plan = callable<[action: string], TextResult>("plan");
const apply = callable<[action: string, mokPassword: string], TextResult>("apply");

// --- helpers ---------------------------------------------------------------------------------------

const Output = ({ text }: { text: string }) => (
  <div style={{ maxHeight: "50vh", overflowY: "auto", whiteSpace: "pre-wrap", fontFamily: "monospace", fontSize: "11px" }}>
    {text}
  </div>
);

function showText(title: string, text: string) {
  showModal(<ConfirmModal strTitle={title} strOKButtonText="OK" bAlertDialog={true}><Output text={text} /></ConfirmModal>);
}

/** Dry run first; the user reads exactly what will happen, then confirms. */
async function planThenApply(action: string, title: string, after: () => void, needsMokPassword = false) {
  const p = await plan(action);
  if (!p.ok) {
    showText(`${title}: can't continue`, p.output);
    return;
  }
  let password = "";
  const Body = () => {
    const [pw, setPw] = useState("");
    return (
      <div>
        <Output text={p.output} />
        {needsMokPassword && (
          <div style={{ marginTop: "8px" }}>
            <div>One-time password for the blue MokManager screen on the next boot (short, easy to type):</div>
            <TextField value={pw} bIsPassword={true} onChange={(e) => { setPw(e.target.value); password = e.target.value; }} />
          </div>
        )}
      </div>
    );
  };
  showModal(
    <ConfirmModal
      strTitle={title}
      strDescription="This is exactly what will be done. Nothing has changed yet."
      strOKButtonText="Do it"
      strCancelButtonText="Cancel"
      onOK={async () => {
        if (needsMokPassword && password.length < 1) {
          toaster.toast({ title: "eacsteam", body: "A one-time password is needed" });
          return;
        }
        toaster.toast({ title: "eacsteam", body: `${title}…` });
        const r = await apply(action, password);
        showText(r.ok ? `${title}: done` : `${title}: stopped`, r.output);
        after();
      }}
    >
      <Body />
    </ConfirmModal>,
  );
}

// Steam shortcuts for the launcher and Fortnite (Steam's own client API, as other plugins use it).
declare const SteamClient: any;
declare const appStore: any;
const SHORTCUT_KEY = "eacsteam.shortcuts";

async function addShortcuts(specs: EpicStatus["shortcuts"]) {
  const known: Record<string, number> = JSON.parse(localStorage.getItem(SHORTCUT_KEY) ?? "{}");
  const added: string[] = [];
  for (const s of specs) {
    const existing = known[s.name];
    if (existing && appStore?.GetAppOverviewByAppID?.(existing)) continue; // already there
    const id: number = await SteamClient.Apps.AddShortcut(s.name, s.exe, s.start_dir, s.launch_options);
    SteamClient.Apps.SetShortcutName(id, s.name);
    SteamClient.Apps.SetShortcutLaunchOptions(id, s.launch_options);
    known[s.name] = id;
    added.push(s.name);
  }
  localStorage.setItem(SHORTCUT_KEY, JSON.stringify(known));
  return added;
}

const yesNo = (v: boolean | null) => (v === null ? "unknown" : v ? "on" : "off");
const ICON: Record<string, string> = { pass: "✓", warn: "!", fail: "✗", unknown: "?" };

// --- panel -----------------------------------------------------------------------------------------

function Content() {
  const [st, setSt] = useState<Status | null>(null);
  const [err, setErr] = useState<string>("");
  const [checks, setChecks] = useState<CheckRow[] | null>(null);
  const [eac, setEac] = useState<EacStatus | null>(null);
  const [pinned, setPinned] = useState<{ id: string; title?: string }[]>([]);
  const [epic, setEpic] = useState<EpicStatus | null>(null);

  const refresh = async () => {
    const r = await getStatus();
    if (r.ok && r.data) {
      setSt(r.data);
      setErr("");
    } else setErr(r.error.join(" ") || "eacsteam isn't responding");
    const u = await eacStatus();
    if (u.ok) setEac(u.data);
    const e = await epicStatus();
    if (e.ok) setEpic(e.data);
    const a = await kernelsAvailable();
    if (a.ok && a.data) setPinned(a.data.pinned);
  };
  useEffect(() => { refresh(); }, []);

  const installed = !!st && st.esp_installed && st.boot_entry.length > 0;
  const entries = st?.last_sync?.entries ?? [];

  const reboot = (target: string, label: string) =>
    showModal(
      <ConfirmModal strTitle={`Restart into ${label}?`} strOKButtonText="Restart"
        onOK={async () => {
          const r = await bootTo(target, true);
          if (!r.ok) showText("Can't restart there", r.output);
        }}>
        This boot only; afterwards the normal default applies again.
      </ConfirmModal>,
    );

  return (
    <>
      <PanelSection title="Status">
        {err && <PanelSectionRow><Field label="Error">{err}</Field></PanelSectionRow>}
        {st && (
          <>
            <PanelSectionRow><Field label="Running">{st.booted === "eac" ? "EAC entry" : st.booted === "sb" ? "Valve kernel (Secure Boot)" : "Stock SteamOS"}</Field></PanelSectionRow>
            <PanelSectionRow><Field label="Secure Boot">{yesNo(st.secure_boot)}{st.setup_mode ? " (Setup Mode)" : ""}</Field></PanelSectionRow>
            <PanelSectionRow><Field label="Boot menu">{st.last_sync ? (st.last_sync.ok ? `image ${st.last_sync.slot}` : st.last_sync.ok === null ? "update running" : "needs attention") : "not set up"}</Field></PanelSectionRow>
            {st.mok_pending && <PanelSectionRow><Field label="MOK">waiting for the blue screen on next boot</Field></PanelSectionRow>}
          </>
        )}
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={() => planThenApply("setup", "Set up / continue setup", refresh, !!st && st.mok_enrolled === false && !st.mok_pending)}>
            {installed ? "Continue setup" : "Set up eacsteam"}
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>

      {installed && (
        <PanelSection title="Restart into">
          <PanelSectionRow>
            <ButtonItem layout="below" disabled={!entries.includes("eac")} onClick={() => reboot("eac", "SteamOS EAC")}>SteamOS EAC (anti-cheat games)</ButtonItem>
          </PanelSectionRow>
          <PanelSectionRow>
            <ButtonItem layout="below" disabled={!entries.includes("sb")} onClick={() => reboot("sb", "Valve kernel with Secure Boot")}>Valve kernel (Secure Boot)</ButtonItem>
          </PanelSectionRow>
          <PanelSectionRow>
            <ButtonItem layout="below" disabled={!!st?.secure_boot} onClick={() => reboot("stock", "stock SteamOS")}>
              Stock SteamOS{st?.secure_boot ? " (needs Secure Boot off)" : ""}
            </ButtonItem>
          </PanelSectionRow>
          <PanelSectionRow>
            <DropdownItem label="Default in eacsteam's menu" rgOptions={[{ data: "eac", label: "SteamOS EAC" }, { data: "sb", label: "Valve kernel (SB)" }]}
              selectedOption={entries[0] === "sb" ? "sb" : "eac"}
              onChange={async (o) => { const r = await setDefault(o.data); if (!r.ok) showText("Couldn't change", r.output); refresh(); }} />
          </PanelSectionRow>
        </PanelSection>
      )}

      {st && st.kernels.length > 0 && (
        <PanelSection title="EAC kernel">
          <PanelSectionRow>
            <DropdownItem label="Active" rgOptions={st.kernels.map((k) => ({ data: k.id, label: k.title }))}
              selectedOption={st.active_kernel}
              onChange={async (o) => { const r = await kernelOp("select", o.data); if (!r.ok) showText("Couldn't switch", r.output); refresh(); }} />
          </PanelSectionRow>
          {pinned.filter((p) => !st.kernels.some((k) => k.id === p.id)).map((p) => (
            <PanelSectionRow key={p.id}>
              <ButtonItem layout="below" onClick={async () => {
                toaster.toast({ title: "eacsteam", body: `Downloading ${p.title ?? p.id}…` });
                const r = await kernelOp("add", p.id);
                showText(r.ok ? "Kernel added" : "Couldn't add kernel", r.output);
                refresh();
              }}>Add {p.title ?? p.id}</ButtonItem>
            </PanelSectionRow>
          ))}
        </PanelSection>
      )}

      <PanelSection title="Anti-cheat readiness">
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={async () => { const r = await runCheck(); setChecks(r.data); }}>Check now</ButtonItem>
        </PanelSectionRow>
        {checks?.map((c) => (
          <PanelSectionRow key={c.requirement}>
            <Field label={`${ICON[c.status] ?? "?"} ${c.requirement}`} description={c.detail} />
          </PanelSectionRow>
        ))}
        {eac && (
          <PanelSectionRow>
            <Field label="Easy Anti-Cheat">
              {eac.units.length ? eac.units.map((u) => `${u.unit}: ${u.active}`).join(", ") : "not installed yet"}
              {eac.approval_window_open ? " (installing…)" : ""}
            </Field>
          </PanelSectionRow>
        )}
        {eac && eac.booted_eac && eac.units.some((u) => u.active !== "active") && (
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={async () => { const r = await eacStart(); if (!r.ok) showText("Couldn't start it", r.output); refresh(); }}>Start Easy Anti-Cheat</ButtonItem>
          </PanelSectionRow>
        )}
      </PanelSection>

      <PanelSection title="Epic Games / Fortnite">
        <PanelSectionRow>
          <Field label="Epic Games Launcher">{epic ? (epic.installed ? "installed" : "not installed") : "…"}</Field>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={() => planThenApply(epic?.installed ? "epic-update" : "epic-install", epic?.installed ? "Re-download the launcher" : "Install the Epic Games Launcher", refresh)}>
            {epic?.installed ? "Re-download launcher" : "Install launcher"}
          </ButtonItem>
        </PanelSectionRow>
        {epic?.installed && (
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={async () => {
              try {
                const added = await addShortcuts(epic.shortcuts);
                toaster.toast({ title: "eacsteam", body: added.length ? `Added to Steam: ${added.join(", ")}` : "Already in your library" });
              } catch (e) {
                showText("Couldn't add shortcuts", String(e));
              }
            }}>Add launcher and Fortnite to Steam</ButtonItem>
          </PanelSectionRow>
        )}
        {epic?.installed && eac && eac.units.length === 0 && (
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={() => {
              if (!eac.booted_eac) {
                reboot("eac", "SteamOS EAC (Easy Anti-Cheat installs from there)");
                return;
              }
              planThenApply("eac-install", "Install Easy Anti-Cheat", async () => {
                // Start Fortnite through Steam so it shows in Game Mode; the launcher's
                // bootstrapper installs EAC while eacsteam's approval window is open.
                const added = await addShortcuts(epic.shortcuts).catch(() => []);
                const known: Record<string, number> = JSON.parse(localStorage.getItem(SHORTCUT_KEY) ?? "{}");
                const id = known["Fortnite"];
                if (id) SteamClient.Apps.RunGame(((BigInt(id) << 32n) | 0x02000000n).toString(), "", -1, 100);
                toaster.toast({ title: "eacsteam", body: `${added.length ? "Added to Steam. " : ""}Sign in and start Fortnite; EAC installs without a password for 15 minutes.` });
                refresh();
              });
            }}>Install Easy Anti-Cheat</ButtonItem>
          </PanelSectionRow>
        )}
      </PanelSection>

      {installed && (
        <PanelSection title="Maintenance">
          <PanelSectionRow><ButtonItem layout="below" onClick={() => planThenApply("repair", "Repair", refresh)}>Repair</ButtonItem></PanelSectionRow>
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={async () => {
              const c = await updateCheck();
              if (!c.ok || !c.data) { showText("Update check failed", c.error.join(" ")); return; }
              if (!c.data.update_available) { toaster.toast({ title: "eacsteam", body: `Up to date (${c.data.installed})` }); return; }
              planThenApply("self-update", `Update to ${c.data.version}`, refresh);
            }}>Check for updates</ButtonItem>
          </PanelSectionRow>
          <PanelSectionRow><ButtonItem layout="below" onClick={() => planThenApply("self-rollback", "Go back to the previous version", refresh)}>Undo last update</ButtonItem></PanelSectionRow>
          {st?.mok_pending && <PanelSectionRow><ButtonItem layout="below" onClick={() => planThenApply("mok-cancel", "Cancel MOK request", refresh)}>Cancel MOK request</ButtonItem></PanelSectionRow>}
          <PanelSectionRow><ButtonItem layout="below" onClick={() => planThenApply("uninstall", "Uninstall eacsteam's boot entry", refresh)}>Uninstall boot entry</ButtonItem></PanelSectionRow>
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
