"""eacsteam Decky backend (runs as root). A thin layer over the `eacsteam` CLI.

Rules it keeps:
  * Anything that writes the ESP, EFI variables or Secure Boot / MOK state goes
    through plan() first: the exact dry-run output is shown in a dialog, and only
    after the user accepts does start() run it with --apply.
  * Only allowlisted commands can be run.
  * On load it only repairs eacsteam's own files in /etc (never the ESP).
"""

import asyncio
import json
import os
import re
import time

import decky

STATE = "/home/.eacsteam"
CLEAN_ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root",
             "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "PYTHONUNBUFFERED": "1"}

# action -> argv (without --apply). Previewed with plan(), run with start().
ACTIONS = {
    "setup": ["setup", "--no-reboot"],
    "repair": ["repair"],
    "uninstall": ["uninstall"],
    "uninstall-purge": ["uninstall", "--everything"],
    "own-keys": ["keys", "own"],
    "sb-backup": ["keys", "backup"],
    "mok-enroll": ["keys", "mok"],
    "mok-cancel": ["keys", "mok-cancel"],
    "epic-install": ["launcher", "install"],
    "epic-update": ["launcher", "update"],
    "epic-uninstall": ["launcher", "remove"],
    "eac-install": ["anticheat", "install"],
    "eac-uninstall": ["anticheat", "remove"],
    "self-update": ["update"],
    "self-update-master": ["update", "--channel", "master"],
    "self-rollback": ["update", "--undo"],
    "default-eac": ["default", "eac"],
    "default-sb": ["default", "secure"],
    "default-stock": ["default", "steamos"],
}
KERNEL_OPS = ("add", "remove", "select")
KID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")


def bundled_tool():
    return os.path.join(decky.DECKY_PLUGIN_DIR, "eacsteam", "bin", "eacsteam")


def _version(bin_path):
    init = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(bin_path))), "lib", "eacsteam", "__init__.py")
    try:
        with open(init) as f:
            m = re.search(r'__version__ = "([^"]+)"', f.read())
    except OSError:
        return ()
    return tuple(int(x) if x.isdigit() else 0 for x in m.group(1).split(".")) if m else ()


def tool(argv=()):
    """The newer of the installed copy and the one bundled with the plugin (installed wins a tie:
    self-update may have put a newer build there). Rollback always uses the bundled copy, so a
    broken update can still be undone."""
    bundled = bundled_tool()
    if ("--undo" in argv or "--rollback" in argv) and os.path.exists(bundled):
        return bundled
    installed = os.path.join(STATE, "bin", "eacsteam")
    if not os.path.exists(installed):
        return bundled
    if os.path.exists(bundled) and _version(bundled) > _version(installed):
        return bundled
    return installed


def resolve(action, arg=""):
    if action in ACTIONS:
        return list(ACTIONS[action])
    if action.startswith("kernel-") and action[7:] in KERNEL_OPS and KID.match(arg or ""):
        return ["kernel", {"select": "use"}.get(action[7:], action[7:]), arg]
    return None


async def run(*args, env=None, timeout=600):
    e = dict(CLEAN_ENV, **(env or {}))
    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/python3", "-I", tool(args), *args, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=e)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return {"code": -1, "stdout": "", "stderr": "timed out"}
    decky.logger.info("eacsteam %s -> %s", " ".join(args), proc.returncode)
    return {"code": proc.returncode, "stdout": out.decode(errors="replace"), "stderr": err.decode(errors="replace")}


async def run_json(*args):
    r = await run("--json", *args)
    try:
        data = json.loads(r["stdout"]) if r["stdout"].strip() else None
    except ValueError:
        data = None
    return {"ok": r["code"] == 0 and data is not None, "data": data,
            "error": (r["stderr"].strip().splitlines() or ["no answer from eacsteam"])[-1:] if r["code"] else []}


def text(r):
    return {"ok": r["code"] == 0, "output": (r["stderr"] + r["stdout"]).strip()}


class Task:
    """One long-running --apply run whose output the frontend polls."""

    def __init__(self, title, argv, env):
        self.id = str(int(time.time() * 1000))
        self.title, self.argv, self.env = title, argv, env
        self.lines, self.progress, self.code, self.done = [], "", None, False

    async def run(self):
        e = dict(CLEAN_ENV, **self.env)
        try:
            proc = await asyncio.create_subprocess_exec(
                "/usr/bin/python3", "-I", tool(self.argv), *self.argv, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=e)
            buf = b""
            while True:
                chunk = await proc.stdout.read(4096)
                if not chunk:
                    break
                buf += chunk
                *parts, buf = re.split(rb"(\r|\n)", buf)
                pending = b""
                for p in parts:
                    if p == b"\n":
                        self._line(pending, final=True)
                        pending = b""
                    elif p == b"\r":
                        self._line(pending, final=False)
                        pending = b""
                    else:
                        pending += p
                buf = pending + buf
            if buf:
                self._line(buf, final=True)
            self.code = await proc.wait()
        except Exception as ex:  # surfaced in the dialog instead of a silent hang
            self.lines.append(f"eacsteam couldn't run: {ex}")
            self.code = -1
        self.progress = ""
        self.done = True
        decky.logger.info("task %s %s -> %s", self.title, " ".join(self.argv), self.code)

    def _line(self, raw, final):
        s = raw.decode(errors="replace").rstrip()
        if not s:
            return
        if final:
            self.lines.append(s)
            self.progress = ""
        else:
            self.progress = s.strip()


TASKS = {}


class Plugin:
    async def status(self):
        return await run_json("status")

    async def check(self):
        return await run_json("check")

    async def kernels_available(self):
        return await run_json("kernel", "available")

    async def eac_status(self):
        return await run_json("anticheat")

    async def epic_status(self):
        return await run_json("launcher", "status")

    async def sb_status(self):
        return await run_json("keys", "status")

    async def update_check(self, channel: str = "stable"):
        if channel not in ("stable", "master"):
            channel = "stable"
        return await run_json("update", "--check", "--channel", channel)

    async def boot(self, target: str, how: str = "reboot"):
        """how: reboot | bios | later"""
        if target not in ("eac", "sb", "stock") or how not in ("reboot", "bios", "later"):
            return {"ok": False, "output": "bad request"}
        extra = {"reboot": [], "bios": ["--bios"], "later": ["--later"]}[how]
        return text(await run("restart", {"sb": "secure", "stock": "steamos"}.get(target, target), *extra))

    async def set_default(self, entry: str):
        """The user's pick in the plugin is the confirmation: BootOrder/menu default only."""
        if entry not in ("eac", "sb", "stock"):
            return {"ok": False, "output": "unknown entry"}
        return text(await run("default", {"sb": "secure", "stock": "steamos"}.get(entry, entry), "--apply"))

    async def switch_desktop(self):
        return text(await run("desktop"))

    async def plan(self, action: str, arg: str = ""):
        """Dry run: exactly what `action` would do. Shown to the user before start()."""
        argv = resolve(action, arg)
        if argv is None:
            return {"ok": False, "output": "unknown action"}
        return text(await run(*argv, timeout=300))

    async def start(self, action: str, arg: str = "", mok_password: str = "", title: str = ""):
        """Run `action` for real, in the background. Only called after the user accepted plan()."""
        argv = resolve(action, arg)
        if argv is None:
            return {"ok": False, "output": "unknown action"}
        if any(not t.done for t in TASKS.values()):
            return {"ok": False, "output": "another eacsteam job is still running"}
        env = {"EACSTEAM_CONFIRMED": "1"}
        if mok_password:
            env["EACSTEAM_MOK_PASSWORD"] = mok_password
        t = Task(title or action, argv + ["--apply", "--yes"], env)
        TASKS.clear()
        TASKS[t.id] = t
        asyncio.get_event_loop().create_task(t.run())
        return {"ok": True, "id": t.id}

    async def poll(self, task_id: str, since: int = 0):
        t = TASKS.get(task_id)
        if t is None:
            return {"ok": False, "done": True, "code": -1, "lines": ["that job is gone (Decky restarted?)"],
                    "next": since, "progress": ""}
        return {"ok": True, "done": t.done, "code": t.code, "lines": t.lines[since:], "next": len(t.lines),
                "progress": t.progress, "title": t.title}

    async def current_task(self):
        for t in TASKS.values():
            if not t.done:
                return {"id": t.id, "title": t.title}
        return None

    async def _main(self):
        # Self-heal eacsteam's units after a SteamOS update, if it is installed at all.
        if os.path.exists(os.path.join(STATE, "manifest.json")):
            r = await run("repair", "--etc-only", "--apply")
            if r["code"] != 0:
                decky.logger.warning("repair --etc-only failed: %s", r["stderr"])
            # the menu is the one ESP file eacsteam keeps current by itself
            r = await run("sync")
            if r["code"] != 0:
                decky.logger.warning("sync failed: %s", r["stderr"])

    async def _unload(self):
        pass

    async def _uninstall(self):
        # Removing the plugin never touches the boot setup; use the plugin's
        # Uninstall button (or `eacsteam uninstall --apply`) for that.
        pass
