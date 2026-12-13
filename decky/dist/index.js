const manifest = {"name":"eacsteam"};
const API_VERSION = 3;
const internalAPIConnection = window.__DECKY_SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED_deckyLoaderAPIInit;
if (!internalAPIConnection) {
    throw new Error('[@decky/api]: Failed to connect to the loader as as the loader API was not initialized. This is likely a bug in Decky Loader.');
}
let api;
try {
    api = internalAPIConnection.connect(API_VERSION, manifest.name);
}
catch {
    api = internalAPIConnection.connect(1, manifest.name);
    console.warn(`[@decky/api] Requested API version ${API_VERSION} but the running loader only supports version 1. Some features may not work.`);
}
if (api._version != API_VERSION) {
    console.warn(`[@decky/api] Requested API version ${API_VERSION} but the running loader only supports version ${api._version}. Some features may not work.`);
}
const callable = api.callable;
const toaster = api.toaster;
const definePlugin = (fn) => {
    return (...args) => {
        return fn(...args);
    };
};

var DefaultContext = {
  color: undefined,
  size: undefined,
  className: undefined,
  style: undefined,
  attr: undefined
};
var IconContext = SP_REACT.createContext && /*#__PURE__*/SP_REACT.createContext(DefaultContext);

var _excluded = ["attr", "size", "title"];
function _objectWithoutProperties(e, t) { if (null == e) return {}; var o, r, i = _objectWithoutPropertiesLoose(e, t); if (Object.getOwnPropertySymbols) { var n = Object.getOwnPropertySymbols(e); for (r = 0; r < n.length; r++) o = n[r], -1 === t.indexOf(o) && {}.propertyIsEnumerable.call(e, o) && (i[o] = e[o]); } return i; }
function _objectWithoutPropertiesLoose(r, e) { if (null == r) return {}; var t = {}; for (var n in r) if ({}.hasOwnProperty.call(r, n)) { if (-1 !== e.indexOf(n)) continue; t[n] = r[n]; } return t; }
function _extends() { return _extends = Object.assign ? Object.assign.bind() : function (n) { for (var e = 1; e < arguments.length; e++) { var t = arguments[e]; for (var r in t) ({}).hasOwnProperty.call(t, r) && (n[r] = t[r]); } return n; }, _extends.apply(null, arguments); }
function ownKeys(e, r) { var t = Object.keys(e); if (Object.getOwnPropertySymbols) { var o = Object.getOwnPropertySymbols(e); r && (o = o.filter(function (r) { return Object.getOwnPropertyDescriptor(e, r).enumerable; })), t.push.apply(t, o); } return t; }
function _objectSpread(e) { for (var r = 1; r < arguments.length; r++) { var t = null != arguments[r] ? arguments[r] : {}; r % 2 ? ownKeys(Object(t), true).forEach(function (r) { _defineProperty(e, r, t[r]); }) : Object.getOwnPropertyDescriptors ? Object.defineProperties(e, Object.getOwnPropertyDescriptors(t)) : ownKeys(Object(t)).forEach(function (r) { Object.defineProperty(e, r, Object.getOwnPropertyDescriptor(t, r)); }); } return e; }
function _defineProperty(e, r, t) { return (r = _toPropertyKey(r)) in e ? Object.defineProperty(e, r, { value: t, enumerable: true, configurable: true, writable: true }) : e[r] = t, e; }
function _toPropertyKey(t) { var i = _toPrimitive(t, "string"); return "symbol" == typeof i ? i : i + ""; }
function _toPrimitive(t, r) { if ("object" != typeof t || !t) return t; var e = t[Symbol.toPrimitive]; if (void 0 !== e) { var i = e.call(t, r); if ("object" != typeof i) return i; throw new TypeError("@@toPrimitive must return a primitive value."); } return ("string" === r ? String : Number)(t); }
function Tree2Element(tree) {
  return tree && tree.map((node, i) => /*#__PURE__*/SP_REACT.createElement(node.tag, _objectSpread({
    key: i
  }, node.attr), Tree2Element(node.child)));
}
function GenIcon(data) {
  return props => /*#__PURE__*/SP_REACT.createElement(IconBase, _extends({
    attr: _objectSpread({}, data.attr)
  }, props), Tree2Element(data.child));
}
function IconBase(props) {
  var elem = conf => {
    var attr = props.attr,
      size = props.size,
      title = props.title,
      svgProps = _objectWithoutProperties(props, _excluded);
    var computedSize = size || conf.size || "1em";
    var className;
    if (conf.className) className = conf.className;
    if (props.className) className = (className ? className + " " : "") + props.className;
    return /*#__PURE__*/SP_REACT.createElement("svg", _extends({
      stroke: "currentColor",
      fill: "currentColor",
      strokeWidth: "0"
    }, conf.attr, attr, svgProps, {
      className: className,
      style: _objectSpread(_objectSpread({
        color: props.color || conf.color
      }, conf.style), props.style),
      height: computedSize,
      width: computedSize,
      xmlns: "http://www.w3.org/2000/svg"
    }), title && /*#__PURE__*/SP_REACT.createElement("title", null, title), props.children);
  };
  return IconContext !== undefined ? /*#__PURE__*/SP_REACT.createElement(IconContext.Consumer, null, conf => elem(conf)) : elem(DefaultContext);
}

// THIS FILE IS AUTO GENERATED
function FaShieldAlt (props) {
  return GenIcon({"attr":{"viewBox":"0 0 512 512"},"child":[{"tag":"path","attr":{"d":"M466.5 83.7l-192-80a48.15 48.15 0 0 0-36.9 0l-192 80C27.7 91.1 16 108.6 16 128c0 198.5 114.5 335.7 221.5 380.3 11.8 4.9 25.1 4.9 36.9 0C360.1 472.6 496 349.3 496 128c0-19.4-11.7-36.9-29.5-44.3zM256.1 446.3l-.1-381 175.9 73.3c-3.3 151.4-82.1 261.1-175.8 307.7z"},"child":[]}]})(props);
}

const getStatus = callable("status");
const runCheck = callable("check");
const eacStatus = callable("eac_status");
const eacStart = callable("eac_start");
const bootTo = callable("boot");
const setDefault = callable("set_default");
const kernelOp = callable("kernel");
const kernelsAvailable = callable("kernels_available");
const updateCheck = callable("update_check");
const epicStatus = callable("epic_status");
const plan = callable("plan");
const apply = callable("apply");
// --- helpers ---------------------------------------------------------------------------------------
const Output = ({ text }) => (window.SP_REACT.createElement("div", { style: { maxHeight: "50vh", overflowY: "auto", whiteSpace: "pre-wrap", fontFamily: "monospace", fontSize: "11px" } }, text));
function showText(title, text) {
    DFL.showModal(window.SP_REACT.createElement(DFL.ConfirmModal, { strTitle: title, strOKButtonText: "OK", bAlertDialog: true },
        window.SP_REACT.createElement(Output, { text: text })));
}
/** Dry run first; the user reads exactly what will happen, then confirms. */
async function planThenApply(action, title, after, needsMokPassword = false) {
    const p = await plan(action);
    if (!p.ok) {
        showText(`${title}: can't continue`, p.output);
        return;
    }
    let password = "";
    const Body = () => {
        const [pw, setPw] = SP_REACT.useState("");
        return (window.SP_REACT.createElement("div", null,
            window.SP_REACT.createElement(Output, { text: p.output }),
            needsMokPassword && (window.SP_REACT.createElement("div", { style: { marginTop: "8px" } },
                window.SP_REACT.createElement("div", null, "One-time password for the blue MokManager screen on the next boot (short, easy to type):"),
                window.SP_REACT.createElement(DFL.TextField, { value: pw, bIsPassword: true, onChange: (e) => { setPw(e.target.value); password = e.target.value; } })))));
    };
    DFL.showModal(window.SP_REACT.createElement(DFL.ConfirmModal, { strTitle: title, strDescription: "This is exactly what will be done. Nothing has changed yet.", strOKButtonText: "Do it", strCancelButtonText: "Cancel", onOK: async () => {
            if (needsMokPassword && password.length < 1) {
                toaster.toast({ title: "eacsteam", body: "A one-time password is needed" });
                return;
            }
            toaster.toast({ title: "eacsteam", body: `${title}…` });
            const r = await apply(action, password);
            showText(r.ok ? `${title}: done` : `${title}: stopped`, r.output);
            after();
        } },
        window.SP_REACT.createElement(Body, null)));
}
const SHORTCUT_KEY = "eacsteam.shortcuts";
async function addShortcuts(specs) {
    const known = JSON.parse(localStorage.getItem(SHORTCUT_KEY) ?? "{}");
    const added = [];
    for (const s of specs) {
        const existing = known[s.name];
        if (existing && appStore?.GetAppOverviewByAppID?.(existing))
            continue; // already there
        const id = await SteamClient.Apps.AddShortcut(s.name, s.exe, s.start_dir, s.launch_options);
        SteamClient.Apps.SetShortcutName(id, s.name);
        SteamClient.Apps.SetShortcutLaunchOptions(id, s.launch_options);
        known[s.name] = id;
        added.push(s.name);
    }
    localStorage.setItem(SHORTCUT_KEY, JSON.stringify(known));
    return added;
}
const yesNo = (v) => (v === null ? "unknown" : v ? "on" : "off");
const ICON = { pass: "✓", warn: "!", fail: "✗", unknown: "?" };
// --- panel -----------------------------------------------------------------------------------------
function Content() {
    const [st, setSt] = SP_REACT.useState(null);
    const [err, setErr] = SP_REACT.useState("");
    const [checks, setChecks] = SP_REACT.useState(null);
    const [eac, setEac] = SP_REACT.useState(null);
    const [pinned, setPinned] = SP_REACT.useState([]);
    const [epic, setEpic] = SP_REACT.useState(null);
    const refresh = async () => {
        const r = await getStatus();
        if (r.ok && r.data) {
            setSt(r.data);
            setErr("");
        }
        else
            setErr(r.error.join(" ") || "eacsteam isn't responding");
        const u = await eacStatus();
        if (u.ok)
            setEac(u.data);
        const e = await epicStatus();
        if (e.ok)
            setEpic(e.data);
        const a = await kernelsAvailable();
        if (a.ok && a.data)
            setPinned(a.data.pinned);
    };
    SP_REACT.useEffect(() => { refresh(); }, []);
    const installed = !!st && st.esp_installed && st.boot_entry.length > 0;
    const entries = st?.last_sync?.entries ?? [];
    const reboot = (target, label) => DFL.showModal(window.SP_REACT.createElement(DFL.ConfirmModal, { strTitle: `Restart into ${label}?`, strOKButtonText: "Restart", onOK: async () => {
            const r = await bootTo(target, true);
            if (!r.ok)
                showText("Can't restart there", r.output);
        } }, "This boot only; afterwards the normal default applies again."));
    return (window.SP_REACT.createElement(window.SP_REACT.Fragment, null,
        window.SP_REACT.createElement(DFL.PanelSection, { title: "Status" },
            err && window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.Field, { label: "Error" }, err)),
            st && (window.SP_REACT.createElement(window.SP_REACT.Fragment, null,
                window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                    window.SP_REACT.createElement(DFL.Field, { label: "Running" }, st.booted === "eac" ? "EAC entry" : st.booted === "sb" ? "Valve kernel (Secure Boot)" : "Stock SteamOS")),
                window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                    window.SP_REACT.createElement(DFL.Field, { label: "Secure Boot" },
                        yesNo(st.secure_boot),
                        st.setup_mode ? " (Setup Mode)" : "")),
                window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                    window.SP_REACT.createElement(DFL.Field, { label: "Boot menu" }, st.last_sync ? (st.last_sync.ok ? `image ${st.last_sync.slot}` : st.last_sync.ok === null ? "update running" : "needs attention") : "not set up")),
                st.mok_pending && window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                    window.SP_REACT.createElement(DFL.Field, { label: "MOK" }, "waiting for the blue screen on next boot")))),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", onClick: () => planThenApply("setup", "Set up / continue setup", refresh, !!st && st.kernels.some((k) => k.trust === "mok") && !st.mok_pending) }, installed ? "Continue setup" : "Set up eacsteam"))),
        installed && (window.SP_REACT.createElement(DFL.PanelSection, { title: "Restart into" },
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", disabled: !entries.includes("eac"), onClick: () => reboot("eac", "SteamOS EAC") }, "SteamOS EAC (anti-cheat games)")),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", disabled: !entries.includes("sb"), onClick: () => reboot("sb", "Valve kernel with Secure Boot") }, "Valve kernel (Secure Boot)")),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", disabled: !!st?.secure_boot, onClick: () => reboot("stock", "stock SteamOS") },
                    "Stock SteamOS",
                    st?.secure_boot ? " (needs Secure Boot off)" : "")),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.DropdownItem, { label: "Default in eacsteam's menu", rgOptions: [{ data: "eac", label: "SteamOS EAC" }, { data: "sb", label: "Valve kernel (SB)" }], selectedOption: entries[0] === "sb" ? "sb" : "eac", onChange: async (o) => { const r = await setDefault(o.data); if (!r.ok)
                        showText("Couldn't change", r.output); refresh(); } })))),
        st && st.kernels.length > 0 && (window.SP_REACT.createElement(DFL.PanelSection, { title: "EAC kernel" },
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.DropdownItem, { label: "Active", rgOptions: st.kernels.map((k) => ({ data: k.id, label: k.title })), selectedOption: st.active_kernel, onChange: async (o) => { const r = await kernelOp("select", o.data); if (!r.ok)
                        showText("Couldn't switch", r.output); refresh(); } })),
            pinned.filter((p) => !st.kernels.some((k) => k.id === p.id)).map((p) => (window.SP_REACT.createElement(DFL.PanelSectionRow, { key: p.id },
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", onClick: async () => {
                        toaster.toast({ title: "eacsteam", body: `Downloading ${p.title ?? p.id}…` });
                        const r = await kernelOp("add", p.id);
                        showText(r.ok ? "Kernel added" : "Couldn't add kernel", r.output);
                        refresh();
                    } },
                    "Add ",
                    p.title ?? p.id)))))),
        window.SP_REACT.createElement(DFL.PanelSection, { title: "Anti-cheat readiness" },
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", onClick: async () => { const r = await runCheck(); setChecks(r.data); } }, "Check now")),
            checks?.map((c) => (window.SP_REACT.createElement(DFL.PanelSectionRow, { key: c.requirement },
                window.SP_REACT.createElement(DFL.Field, { label: `${ICON[c.status] ?? "?"} ${c.requirement}`, description: c.detail })))),
            eac && (window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.Field, { label: "Easy Anti-Cheat" },
                    eac.units.length ? eac.units.map((u) => `${u.unit}: ${u.active}`).join(", ") : "not installed yet",
                    eac.approval_window_open ? " (installing…)" : ""))),
            eac && eac.booted_eac && eac.units.some((u) => u.active !== "active") && (window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", onClick: async () => { const r = await eacStart(); if (!r.ok)
                        showText("Couldn't start it", r.output); refresh(); } }, "Start Easy Anti-Cheat")))),
        window.SP_REACT.createElement(DFL.PanelSection, { title: "Epic Games / Fortnite" },
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.Field, { label: "Epic Games Launcher" }, epic ? (epic.installed ? "installed" : "not installed") : "…")),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", onClick: () => planThenApply(epic?.installed ? "epic-update" : "epic-install", epic?.installed ? "Re-download the launcher" : "Install the Epic Games Launcher", refresh) }, epic?.installed ? "Re-download launcher" : "Install launcher")),
            epic?.installed && (window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", onClick: async () => {
                        try {
                            const added = await addShortcuts(epic.shortcuts);
                            toaster.toast({ title: "eacsteam", body: added.length ? `Added to Steam: ${added.join(", ")}` : "Already in your library" });
                        }
                        catch (e) {
                            showText("Couldn't add shortcuts", String(e));
                        }
                    } }, "Add launcher and Fortnite to Steam"))),
            epic?.installed && eac && eac.units.length === 0 && (window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", onClick: () => {
                        if (!eac.booted_eac) {
                            reboot("eac", "SteamOS EAC (Easy Anti-Cheat installs from there)");
                            return;
                        }
                        planThenApply("eac-install", "Install Easy Anti-Cheat", async () => {
                            // Start Fortnite through Steam so it shows in Game Mode; the launcher's
                            // bootstrapper installs EAC while eacsteam's approval window is open.
                            const added = await addShortcuts(epic.shortcuts).catch(() => []);
                            const known = JSON.parse(localStorage.getItem(SHORTCUT_KEY) ?? "{}");
                            const id = known["Fortnite"];
                            if (id)
                                SteamClient.Apps.RunGame(((BigInt(id) << 32n) | 0x02000000n).toString(), "", -1, 100);
                            toaster.toast({ title: "eacsteam", body: `${added.length ? "Added to Steam. " : ""}Sign in and start Fortnite; EAC installs without a password for 15 minutes.` });
                            refresh();
                        });
                    } }, "Install Easy Anti-Cheat")))),
        installed && (window.SP_REACT.createElement(DFL.PanelSection, { title: "Maintenance" },
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", onClick: () => planThenApply("repair", "Repair", refresh) }, "Repair")),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", onClick: async () => {
                        const c = await updateCheck();
                        if (!c.ok || !c.data) {
                            showText("Update check failed", c.error.join(" "));
                            return;
                        }
                        if (!c.data.update_available) {
                            toaster.toast({ title: "eacsteam", body: `Up to date (${c.data.installed})` });
                            return;
                        }
                        planThenApply("self-update", `Update to ${c.data.version}`, refresh);
                    } }, "Check for updates")),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", onClick: () => planThenApply("self-rollback", "Go back to the previous version", refresh) }, "Undo last update")),
            st?.mok_pending && window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", onClick: () => planThenApply("mok-cancel", "Cancel MOK request", refresh) }, "Cancel MOK request")),
            window.SP_REACT.createElement(DFL.PanelSectionRow, null,
                window.SP_REACT.createElement(DFL.ButtonItem, { layout: "below", onClick: () => planThenApply("uninstall", "Uninstall eacsteam's boot entry", refresh) }, "Uninstall boot entry"))))));
}
var index = definePlugin(() => ({
    name: "eacsteam",
    titleView: window.SP_REACT.createElement("div", { className: DFL.staticClasses.Title }, "eacsteam"),
    content: window.SP_REACT.createElement(Content, null),
    icon: window.SP_REACT.createElement(FaShieldAlt, null),
    onDismount() { },
}));

export { index as default };
//# sourceMappingURL=index.js.map
