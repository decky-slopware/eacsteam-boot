"""Download, verify and unpack vendor artifacts into STATE/store.

Layout:
  STATE/store/chain/<id>/        shimx64.efi mmx64.efi grubx64.efi vendor_cert.der
  STATE/store/kernels/<id>/      kernel.json vmlinuz certs/*.der
                                 root/usr/lib/modules/<kver>/...   (+ root/lib -> usr/lib)
  STATE/tools/                   sbctl and the one library it needs (libpcsclite)

Vendor binaries are copied byte for byte: signatures stay intact. Unpacking
happens in a temporary directory that is renamed into place only when complete.
"""

import contextlib
import hashlib
import json
import os
import time
import sys
import re
import shutil
import tempfile
import urllib.request

from . import efi
from .common import STATE, REPO_DIR, Error, atomic_write, have, log, run, sha256_file, warn

PINS = os.path.join(REPO_DIR, "config", "artifacts.json")
UA = "eacsteam/1 (+https://github.com/decky-slopware/eacsteam-boot)"


def pins():
    with open(PINS) as f:
        return json.load(f)


def store(*parts):
    return os.path.join(STATE, "store", *parts)


# --- download ---------------------------------------------------------------------


class _Progress:
    """Download progress on stderr: a live line on a terminal, a line every
    ~10% otherwise (journal, Decky). Silent for small files."""

    def __init__(self, total):
        self.total, self.got, self.last = total, 0, -1
        self.tty = sys.stderr.isatty()
        self.t0 = time.monotonic()
        self.show = total == 0 or total > (8 << 20)

    def add(self, n):
        self.got += n
        if not self.show:
            return
        mib = self.got >> 20
        if self.total:
            pct = self.got * 100 // self.total
            step = pct if self.tty else pct // 10
            if step == self.last:
                return
            self.last = step
            rate = self.got / max(time.monotonic() - self.t0, 0.1) / (1 << 20)
            msg = f"  {mib} / {self.total >> 20} MiB ({pct}%, {rate:.1f} MiB/s)"
        else:
            if mib // 10 == self.last:
                return
            self.last = mib // 10
            msg = f"  {mib} MiB"
        print(("\r" + msg + "   ") if self.tty else msg, end="" if self.tty else "\n", file=sys.stderr, flush=True)

    def done(self):
        if self.show and self.tty:
            print(file=sys.stderr)


def download(url, sha256=None, headers=None):
    """Download into STATE/cache (resumes nothing; small enough). Verifies sha256.

    Without a pinned sha256 the caller must have opted in (see add_unpinned).
    """
    cache = os.path.join(STATE, "cache", "downloads")
    os.makedirs(cache, exist_ok=True)
    name = sha256 or hashlib.sha256(url.encode()).hexdigest()
    dst = os.path.join(cache, name)
    if sha256 and os.path.exists(dst) and sha256_file(dst) == sha256:
        return dst
    log(f"downloading {url}")
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    tmp = dst + ".part"
    h = hashlib.sha256()
    try:
        with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as out:
            total = int(r.headers.get("Content-Length") or 0)
            prog = _Progress(total)
            for chunk in iter(lambda: r.read(1 << 20), b""):
                h.update(chunk)
                out.write(chunk)
                prog.add(len(chunk))
            prog.done()
    except OSError as e:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise Error(f"download failed: {url}: {e}")
    if sha256 and h.hexdigest() != sha256:
        os.unlink(tmp)
        raise Error(f"checksum mismatch for {url}: expected {sha256}, got {h.hexdigest()}. "
                    "Nothing was installed.")
    os.replace(tmp, dst)
    return dst


def extract(archive, dest, members=None):
    """Unpack an rpm / tar / pkg.tar.zst with bsdtar (libarchive, part of SteamOS)."""
    if not have("bsdtar"):
        raise Error("bsdtar is missing (it is part of libarchive on SteamOS)")
    os.makedirs(dest, exist_ok=True)
    run(["bsdtar", "-x", "-f", archive, "-C", dest, "--no-same-owner", *(members or [])])


@contextlib.contextmanager
def staging(final):
    """A temp dir next to `final`; renamed to `final` if the block succeeds."""
    parent = os.path.dirname(final)
    os.makedirs(parent, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=".tmp-", dir=parent)
    try:
        yield tmp
        if os.path.exists(final):
            old = final + ".old"
            shutil.rmtree(old, ignore_errors=True)
            os.replace(final, old)
            os.replace(tmp, final)
            shutil.rmtree(old, ignore_errors=True)
        else:
            os.replace(tmp, final)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


# --- boot chain ---------------------------------------------------------------------


def chain_dir():
    return store("chain", pins()["chain"]["id"])


def fetch_chain():
    p = pins()["chain"]
    final = chain_dir()
    if os.path.exists(os.path.join(final, "grubx64.efi")):
        return final
    with staging(final) as tmp, tempfile.TemporaryDirectory(dir=STATE) as work:
        for part in ("shim", "grub"):
            a = download(p[part]["url"], p[part]["sha256"])
            extract(a, work)
            for f in p[part]["files"]:
                shutil.copyfile(os.path.join(work, p[part]["dir"], f), os.path.join(tmp, f))
        _check_signed(os.path.join(tmp, "shimx64.efi"), "Microsoft")
        _check_signed(os.path.join(tmp, "grubx64.efi"), "Fedora")
        atomic_write(os.path.join(tmp, "vendor_cert.der"),
                     efi.shim_vendor_cert(os.path.join(tmp, "shimx64.efi")))
    log(f"boot chain ready: {final}")
    return final


def _check_signed(path, who):
    signers = efi.pe_signers(path)
    if not signers or not any(who in s for s in signers):
        raise Error(f"{os.path.basename(path)} isn't signed by {who} (signers: {signers}); refusing")


# --- kernels ------------------------------------------------------------------------


def kernel_dir(kid):
    return store("kernels", kid)


def installed_kernels():
    d = store("kernels")
    out = []
    if os.path.isdir(d):
        for kid in sorted(os.listdir(d)):
            meta = os.path.join(d, kid, "kernel.json")
            if os.path.exists(meta):
                with open(meta) as f:
                    out.append(json.load(f))
    return out


def kernel_meta(kid):
    with open(os.path.join(kernel_dir(kid), "kernel.json")) as f:
        return json.load(f)


def kernel_by_release(release):
    for k in installed_kernels():
        if k["kver"] == release:
            return k
    return None


def fetch_kernel(kid, spec=None, extra_kmods=()):
    """Download and unpack a kernel. `spec` defaults to the pinned entry."""
    spec = spec or pins()["kernels"].get(kid)
    if spec is None:
        raise Error(f"unknown kernel {kid!r}; see `eacsteam kernels available`")
    final = kernel_dir(kid)
    if os.path.exists(os.path.join(final, "kernel.json")):
        log(f"kernel {kid} is already installed")
        return kernel_meta(kid)
    with staging(final) as tmp, tempfile.TemporaryDirectory(dir=STATE) as work:
        archive = download(spec["url"], spec.get("sha256"), spec.get("headers"))
        root = os.path.join(tmp, "root")
        log(f"verified; unpacking {spec.get('title', kid)} (kernel + modules, can take a minute)")
        if spec["vendor"] == "bazzite":
            meta = _unpack_bazzite(archive, work, root, tmp, spec, extra_kmods)
        elif spec["vendor"] == "cachyos":
            meta = _unpack_cachyos(archive, work, root, tmp, spec)
        else:
            raise Error(f"unknown vendor {spec['vendor']}")
        _normalise(root, spec["kver"])
        log("indexing kernel modules (depmod)")
        run(["depmod", "-b", root, spec["kver"]])
        meta.update({"id": kid, "vendor": spec["vendor"], "title": spec.get("title", kid),
                     "kver": spec["kver"], "trust": spec["trust"],
                     "pinned": bool(spec.get("sha256")), "source": spec["url"],
                     "vmlinuz_sha256": sha256_file(os.path.join(tmp, "vmlinuz"))})
        atomic_write(os.path.join(tmp, "kernel.json"), json.dumps(meta, indent=2) + "\n")
    log(f"kernel {kid} ready: {final}")
    return meta


def _normalise(root, kver):
    """Modules at root/usr/lib/modules/<kver>, lib -> usr/lib, no install leftovers."""
    lib_mod = os.path.join(root, "lib", "modules")
    usr_mod = os.path.join(root, "usr", "lib", "modules")
    if os.path.isdir(lib_mod) and not os.path.islink(os.path.join(root, "lib")):
        os.makedirs(usr_mod, exist_ok=True)
        for k in os.listdir(lib_mod):
            src, dst = os.path.join(lib_mod, k), os.path.join(usr_mod, k)
            if os.path.exists(dst):
                shutil.copytree(src, dst, dirs_exist_ok=True, symlinks=True)
                shutil.rmtree(src)
            else:
                os.replace(src, dst)
        shutil.rmtree(os.path.join(root, "lib"))
    if not os.path.lexists(os.path.join(root, "lib")):
        os.symlink("usr/lib", os.path.join(root, "lib"))
    m = os.path.join(usr_mod, kver)
    if not os.path.isdir(os.path.join(m, "kernel")):
        raise Error(f"unpacked kernel has no modules in {m}")
    for junk in (".vmlinuz.hmac", "build", "source", "updates", "weak-updates", "systemtap"):
        p = os.path.join(m, junk)
        if os.path.islink(p) or os.path.isfile(p):
            os.unlink(p)
        elif os.path.isdir(p) and not os.listdir(p):
            os.rmdir(p)
    for top in ("etc", "usr/share", "usr/src", "boot"):
        shutil.rmtree(os.path.join(root, top), ignore_errors=True)


def _unpack_bazzite(layer, work, root, out, spec, extra_kmods):
    kver = spec["kver"]
    extract(layer, work)
    rpms = [os.path.join(work, "kernel-rpms", f"{p}-{kver}.rpm") for p in ("kernel-core", "kernel-modules")]
    for r in rpms:
        if not os.path.exists(r):
            raise Error(f"{os.path.basename(r)} isn't in the akmods image")
        extract(r, root)
    kmods_dir = os.path.join(work, "rpms", "kmods")
    added = []
    for name in extra_kmods:
        found = [f for f in os.listdir(kmods_dir) if f.startswith(f"kmod-{name}-{kver}-")] \
            if os.path.isdir(kmods_dir) else []
        if not found:
            warn(f"Universal Blue kmod {name} isn't available for {kver}; skipped")
            continue
        extract(os.path.join(kmods_dir, found[0]), root)
        added.append(name)
    addons = [f for f in os.listdir(os.path.join(work, "rpms", "ublue-os"))
              if f.startswith("ublue-os-akmods-addons-")]
    if not addons:
        raise Error("Universal Blue's certificate package isn't in the akmods image")
    certwork = os.path.join(work, "addons")
    extract(os.path.join(work, "rpms", "ublue-os", addons[0]), certwork)
    der = os.path.join(certwork, "etc", "pki", "akmods", "certs", "akmods-ublue.der")
    os.makedirs(os.path.join(out, "certs"), exist_ok=True)
    shutil.copyfile(der, os.path.join(out, "certs", "mok.der"))

    vmlinuz = os.path.join(root, "lib", "modules", kver, "vmlinuz")
    os.replace(vmlinuz, os.path.join(out, "vmlinuz"))
    with open(der, "rb") as f:
        cert = f.read()
    _check_kernel_signer(os.path.join(out, "vmlinuz"), cert, ("ublue", "Universal Blue"),
                         strict=not spec.get("sha256"))
    cfg = os.path.join(root, "lib", "modules", kver, "config")
    lsm = None
    if os.path.exists(cfg):
        with open(cfg) as f:
            m = re.search(r'^CONFIG_LSM="([^"]*)"', f.read(), re.M)
            lsm = m.group(1) if m else None
    return {"kmods": added, "trust_cert": "certs/mok.der", "trust_cert_name": efi.common_name(cert),
            "config_lsm": lsm}


def _unpack_cachyos(pkg, work, root, out, spec):
    kver = spec["kver"]
    extract(pkg, root, [f"usr/lib/modules/{kver}"])
    keypkg = download(spec["key_pkg"]["url"], spec["key_pkg"].get("sha256"))
    kw = os.path.join(work, "key")
    extract(keypkg, kw)
    der = os.path.join(kw, "usr", "share", "cachyos-eac", "cachyos-eac-ca.der")
    with open(der, "rb") as f:
        cert = f.read()
    fp = hashlib.sha256(cert).hexdigest().upper()
    want = pins().get("cachyos_ca_sha256_fingerprint")
    if want and fp != want:
        raise Error(f"CachyOS EAC CA fingerprint {fp} doesn't match the pinned {want}; refusing")
    os.makedirs(os.path.join(out, "certs"), exist_ok=True)
    shutil.copyfile(der, os.path.join(out, "certs", "db-ca.der"))
    os.replace(os.path.join(root, "usr", "lib", "modules", kver, "vmlinuz"), os.path.join(out, "vmlinuz"))
    _check_kernel_signer(os.path.join(out, "vmlinuz"), None, ("CachyOS EAC",), strict=True)
    return {"kmods": [], "trust_cert": "certs/db-ca.der", "trust_cert_name": efi.common_name(cert),
            "config_lsm": None}


def _check_kernel_signer(vmlinuz, cert, names, strict):
    with open(vmlinuz, "rb") as f:
        blobs = efi.authenticode_blobs(f.read())
    if not blobs:
        raise Error(f"{vmlinuz} isn't signed; refusing")
    found = {n for b in blobs for n in efi.names(b)}
    if not any(want in n for n in found for want in names):
        raise Error(f"the kernel is signed by {sorted(found)}, not {names}; refusing")
    if cert and not any(cert in b for b in blobs):
        msg = "the kernel's signature doesn't embed the vendor certificate byte for byte"
        if strict:
            raise Error(msg + "; refusing an unpinned kernel")
        log(msg + " (pinned by checksum, so it's fine)")


def remove_kernel(kid):
    d = kernel_dir(kid)
    if os.path.isdir(d):
        shutil.rmtree(d)


# --- discovery of newer kernels (not pinned) ----------------------------------------


def discover():
    """Newer kernels than the pins, from the vendors' own servers. Not pinned:
    adding one needs --allow-unpinned, and the signature checks become strict."""
    out = []
    try:
        out += _discover_bazzite()
    except (OSError, ValueError, KeyError) as e:
        warn(f"couldn't list Bazzite kernels: {e}")
    try:
        out += _discover_cachyos()
    except (OSError, ValueError) as e:
        warn(f"couldn't list CachyOS kernels: {e}")
    return out


def _get(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    return urllib.request.urlopen(req, timeout=30)


def _discover_bazzite(release="44", flavor="ogc"):
    auth = {"Authorization": "Bearer QQ=="}
    url, tags = "https://ghcr.io/v2/ublue-os/akmods/tags/list?n=1000", []
    while url:
        r = _get(url, auth)
        tags += json.load(r)["tags"]
        link = r.headers.get("Link")
        m = re.search(r"<([^>]+)>", link or "")
        url = ("https://ghcr.io" + m.group(1)) if m else None
    pat = re.compile(rf"^{flavor}-{release}-(\d+\.\d+\.\d+)-(ogc[\d.]+)\.fc{release}\.x86_64$")
    found = []
    for t in tags:
        m = pat.match(t)
        if m:
            found.append((tuple(int(x) for x in m.group(1).split(".")), m.group(2), t))
    found.sort()
    out = []
    for _v, _r, tag in found[-3:]:
        kver = tag[len(f"{flavor}-{release}-"):]
        out.append({"id": f"bazzite-{kver.removesuffix('.x86_64')}", "vendor": "bazzite",
                    "title": f"Bazzite {kver.removesuffix('.x86_64')}", "kver": kver, "trust": "mok",
                    "tag": f"ghcr.io/ublue-os/akmods:{tag}", "headers": auth})
    return out


def resolve_bazzite_tag(spec):
    """Fill url/sha256 from the image manifest (content-addressed by ghcr)."""
    tag = spec["tag"].split(":", 1)[1]
    r = _get(f"https://ghcr.io/v2/ublue-os/akmods/manifests/{tag}",
             {**spec["headers"], "Accept": "application/vnd.oci.image.manifest.v1+json,"
                                           "application/vnd.docker.distribution.manifest.v2+json"})
    man = json.load(r)
    layers = man.get("layers") or []
    if len(layers) != 1:
        raise Error(f"{spec['tag']} has {len(layers)} layers; expected 1")
    digest = layers[0]["digest"].split(":", 1)[1]
    return {**spec, "url": f"https://ghcr.io/v2/ublue-os/akmods/blobs/sha256:{digest}", "sha256": digest}


def _discover_cachyos():
    base = "https://mirror.cachyos.org/repo/x86_64/cachyos/"
    html = _get(base).read().decode(errors="replace")
    pkgs = sorted(set(re.findall(r'href="(linux-cachyos-eac-(\d[^"/]*?)-x86_64\.pkg\.tar\.zst)"', html)))
    keys = sorted(set(re.findall(r'href="(cachyos-eac-signing-key-[^"/]*?-any\.pkg\.tar\.zst)"', html)))
    out = []
    for fn, ver in pkgs:
        if "-headers-" in fn or not re.match(r"^\d+\.\d+\.\d+-\d+$", ver):
            continue
        out.append({"id": f"cachyos-eac-{ver}", "vendor": "cachyos", "title": f"CachyOS EAC {ver}",
                    "kver": f"{ver}-cachyos-eac", "trust": "db", "url": base + fn,
                    "key_pkg": {"url": base + keys[-1]} if keys else None})
    return [o for o in out if o["key_pkg"]]


# --- tools --------------------------------------------------------------------------


def tools_dir():
    return os.path.join(STATE, "tools")


def fetch_plan(kernel_id=None):
    """What do_install would download (for dry runs); nothing is fetched."""
    p = pins()
    out = []
    if not os.path.exists(os.path.join(chain_dir(), "grubx64.efi")):
        for part in ("shim", "grub"):
            out.append(f"download {p['chain'][part]['url'].rsplit('/', 1)[-1]} (sha256 {p['chain'][part]['sha256'][:12]}…)"
                       f" -> {', '.join(p['chain'][part]['files'])}")
    if not os.path.exists(os.path.join(tools_dir(), "usr", "bin", "sbctl")):
        out.append("download sbctl + libpcsclite (Arch packages, checksummed) to " + tools_dir())
    if kernel_id:
        k = p["kernels"][kernel_id]
        out.append(f"download kernel {k['title']} ({k['vendor']}, sha256 {k['sha256'][:12]}…) to {kernel_dir(kernel_id)}")
    return out or ["everything is downloaded already"]


def fetch_tools():
    """sbctl (+ libpcsclite) into STATE/tools. SteamOS has no sbctl, and its
    rootfs stays untouched: the tools run from /home."""
    final = tools_dir()
    if os.path.exists(os.path.join(final, "usr", "bin", "sbctl")):
        return final
    t = pins()["tools"]
    with staging(final) as tmp:
        for name in ("sbctl", "pcsclite"):
            extract(download(t[name]["url"], t[name]["sha256"]), tmp)
        for junk in ("usr/share", "etc", "usr/include", "usr/lib/pkgconfig", "usr/lib/systemd"):
            shutil.rmtree(os.path.join(tmp, junk), ignore_errors=True)
    return final


def sbctl_cmd():
    """argv prefix and env for running eacsteam's private sbctl."""
    from .common import have as _have
    sb = os.path.join(tools_dir(), "usr", "bin", "sbctl")
    if not os.path.exists(sb):
        if _have("sbctl"):
            sb = shutil.which("sbctl")
        else:
            raise Error("sbctl isn't installed yet: run `eacsteam setup` (or `eacsteam fetch`)")
    env = dict(os.environ)
    libdir = os.path.join(tools_dir(), "usr", "lib")
    if os.path.isdir(libdir):
        env["LD_LIBRARY_PATH"] = libdir + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    conf = os.path.join(STATE, "sbctl", "sbctl.conf")
    return [sb, "--config", conf, "--disable-landlock"], env
