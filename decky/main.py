"""eacsteam Decky backend (runs as root). A thin layer over the `eacsteam` CLI.

Rules it keeps:
  * Anything that writes the ESP, EFI variables or Secure Boot / MOK state goes
    through plan() first: the exact dry-run output is shown in a dialog, and only
    after the user accepts does apply() run it with --apply.
  * Only allowlisted commands can be run.
  * On load it only repairs eacsteam's own files in /etc (never the ESP).
"""

import asyncio
import json
import os

import decky

STATE = "/home/.eacsteam"
CLEAN_ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root",
             "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}

# action -> argv (without --apply). Every write action is previewed with plan() first.
ACTIONS = {
    "setup": ["setup"],
    "repair": ["repair"],
    "uninstall": ["uninstall"],
    "uninstall-purge": ["uninstall", "--purge"],
    "create-keys": ["sb", "create-keys"],
    "sb-enroll": ["sb", "enroll"],
    "sb-enroll-cachyos": ["sb", "enroll", "--with-cachyos-ca"],
    "mok-enroll": ["sb", "mok-enroll"],
    "mok-cancel": ["sb", "mok-cancel"],
    "epic-install": ["epic", "install"],
    "epic-update": ["epic", "update"],
    "epic-uninstall": ["epic", "uninstall"],
    "eac-install": ["eac", "install"],
    "eac-uninstall": ["eac", "uninstall"],
    "eac-cancel": ["eac", "cancel"],
    "self-update": ["self-update"],
    "self-update-master": ["self-update", "--channel", "master"],
    "self-rollback": ["self-update", "--rollback"],
}


def bundled_tool():
    return os.path.join(decky.DECKY_PLUGIN_DIR, "eacsteam", "bin", "eacsteam")


def tool(action=None):
    """The installed copy (survives plugin updates) or the one bundled with the plugin.
    Rollback always uses the bundled copy, so a broken update can still be undone."""
    if action == "self-rollback" and os.path.exists(bundled_tool()):
        return bundled_tool()
    installed = os.path.join(STATE, "bin", "eacsteam")
    if os.path.exists(installed):
        return installed
    return bundled_tool()


async def run(*args, env=None, timeout=3600, action=None):
    e = dict(CLEAN_ENV)
    e.update(env or {})
    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/python3", "-I", tool(action), *args, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=e)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return {"code": -1, "stdout": "", "stderr": "timed out"}
    res = {"code": proc.returncode, "stdout": out.decode(errors="replace"), "stderr": err.decode(errors="replace")}
    decky.logger.info("eacsteam %s -> %s", " ".join(args), proc.returncode)
    return res


async def run_json(*args):
    r = await run("--json", *args)
    try:
        data = json.loads(r["stdout"]) if r["stdout"].strip() else None
    except ValueError:
        data = None
    return {"ok": r["code"] == 0, "data": data, "error": r["stderr"].strip().splitlines()[-1:] if r["code"] else []}


class Plugin:
    async def status(self):
        return await run_json("status")

    async def check(self):
        return await run_json("check")

    async def kernels(self):
        return await run_json("kernels", "list")

    async def kernels_available(self):
        return await run_json("kernels", "available")

    async def eac_status(self):
        return await run_json("eac")

    async def eac_start(self):
        r = await run("eac", "start", "--apply")
        return {"ok": r["code"] == 0, "output": r["stderr"] + r["stdout"]}

    async def update_check(self):
        return await run_json("self-update", "--check")

    async def epic_status(self):
        return await run_json("epic", "status")

    async def boot(self, target: str, reboot: bool = True):
        if target not in ("eac", "sb", "stock"):
            return {"ok": False, "error": ["unknown target"]}
        args = ["boot", target] + (["--reboot"] if reboot else [])
        r = await run(*args)
        return {"ok": r["code"] == 0, "output": r["stderr"] + r["stdout"]}

    async def set_default(self, entry: str):
        if entry not in ("eac", "sb"):
            return {"ok": False, "output": "unknown entry"}
        r = await run("default", entry)
        return {"ok": r["code"] == 0, "output": r["stderr"] + r["stdout"]}

    async def kernel(self, op: str, kid: str):
        if op not in ("add", "remove", "select") or not kid or not kid.replace("-", "").replace(".", "").replace("_", "").isalnum():
            return {"ok": False, "output": "bad request"}
        r = await run("kernels", op, kid)
        return {"ok": r["code"] == 0, "output": r["stderr"] + r["stdout"]}

    async def plan(self, action: str):
        """Dry run: exactly what `action` would do. Shown to the user before apply()."""
        if action not in ACTIONS:
            return {"ok": False, "output": "unknown action"}
        r = await run(*ACTIONS[action], action=action)
        return {"ok": r["code"] == 0, "output": (r["stderr"] + r["stdout"]).strip()}

    async def apply(self, action: str, mok_password: str = ""):
        """Run `action` for real. Only called after the user accepted plan()'s output."""
        if action not in ACTIONS:
            return {"ok": False, "output": "unknown action"}
        env = {"EACSTEAM_CONFIRMED": "1"}
        if mok_password:
            env["EACSTEAM_MOK_PASSWORD"] = mok_password
        r = await run(*ACTIONS[action], "--apply", "--yes", env=env, action=action)
        return {"ok": r["code"] == 0, "output": (r["stderr"] + r["stdout"]).strip()}

    async def _main(self):
        # Self-heal eacsteam's units after a SteamOS update, if it is installed at all.
        if os.path.exists(os.path.join(STATE, "manifest.json")):
            r = await run("repair", "--etc-only", "--apply")
            if r["code"] != 0:
                decky.logger.warning("repair --etc-only failed: %s", r["stderr"])

    async def _unload(self):
        pass

    async def _uninstall(self):
        # Removing the plugin never touches the boot setup; use the plugin's
        # Uninstall button (or `eacsteam uninstall --apply`) for that.
        pass
