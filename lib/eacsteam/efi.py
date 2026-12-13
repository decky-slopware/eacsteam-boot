"""EFI variables, signature lists, certificates, PE signatures, boot entries.

Reading is done straight from efivarfs. Creating or changing boot entries goes
through efibootmgr (present on SteamOS), never by writing Boot#### ourselves.
"""

import os
import re
import struct
import uuid

from .common import Error, have, run

EFIVARS = os.environ.get("EACSTEAM_EFIVARS", "/sys/firmware/efi/efivars")
EFI_GLOBAL = "8be4df61-93ca-11d2-aa0d-00e098032b8c"
EFI_IMAGE_SECURITY_DB = "d719b2cb-3d3a-4596-a3bc-dad00e67656f"   # db, dbx
SHIM_GUID = "605dab50-e046-4300-abb6-3dd810dd8b23"
LOADER_GUID = "4a67b082-0a4c-41cf-b6c7-440b29bb8c4f"
MOK_VARIABLES = "/sys/firmware/efi/mok-variables"
X509_GUID = uuid.UUID("a5c059a1-94e4-4aa7-87b5-ab155c2bf072")
SHA256_GUID = uuid.UUID("c1c41626-504c-4092-aca9-41f936934328")


def efivar(name, guid=EFI_GLOBAL):
    """(attributes, data) of an EFI variable, or None."""
    try:
        with open(f"{EFIVARS}/{name}-{guid}", "rb") as f:
            raw = f.read()
    except (FileNotFoundError, PermissionError, OSError):
        return None
    if len(raw) < 4:
        return None
    return struct.unpack_from("<I", raw)[0], raw[4:]


def efivar_data(name, guid=EFI_GLOBAL):
    v = efivar(name, guid)
    return None if v is None else v[1]


def is_uefi():
    return os.path.isdir("/sys/firmware/efi")


def secure_boot_state():
    sb = efivar_data("SecureBoot")
    setup = efivar_data("SetupMode")
    return {
        "secure_boot": None if sb is None else sb[:1] == b"\x01",
        "setup_mode": None if setup is None else setup[:1] == b"\x01",
    }


def utf16z(data):
    return data.decode("utf-16le", errors="replace").split("\0", 1)[0]


# --- signature lists / certificates -------------------------------------------


def signature_lists(data):
    """[(type_uuid, owner_uuid, payload)] for every entry in EFI_SIGNATURE_LISTs."""
    out, off = [], 0
    while data and off + 28 <= len(data):
        stype = uuid.UUID(bytes_le=data[off:off + 16])
        list_size, header_size, sig_size = struct.unpack_from("<III", data, off + 16)
        if list_size < 28 or sig_size <= 16 or off + list_size > len(data):
            break
        p = off + 28 + header_size
        while p + sig_size <= off + list_size:
            owner = uuid.UUID(bytes_le=data[p:p + 16])
            out.append((stype, owner, data[p + 16:p + sig_size]))
            p += sig_size
        off += list_size
    return out


def certs_in(data):
    return [payload for t, _, payload in signature_lists(data or b"") if t == X509_GUID]


def make_signature_list(cert_der, owner=SHIM_GUID):
    """One EFI_SIGNATURE_LIST holding one X.509 certificate (as mokutil builds it)."""
    sig_size = 16 + len(cert_der)
    header = X509_GUID.bytes_le + struct.pack("<III", 28 + sig_size, 0, sig_size)
    return header + uuid.UUID(owner).bytes_le + cert_der


NAME_ATTRS = {3: "CN", 10: "O", 11: "OU"}


def names(der):
    """Every CN/O/OU string in DER data (subjects and issuers alike)."""
    found = []
    for m in re.finditer(rb"\x06\x03\x55\x04([\x03\x0a\x0b])([\x0c\x13\x14\x16])(.)", der, re.DOTALL):
        length = m.group(3)[0]
        found.append(der[m.end():m.end() + length].decode("utf-8", errors="replace"))
    return found


def common_name(der):
    cns = []
    for m in re.finditer(rb"\x06\x03\x55\x04\x03([\x0c\x13\x14\x16])(.)", der, re.DOTALL):
        length = m.group(2)[0]
        cns.append(der[m.end():m.end() + length].decode("utf-8", errors="replace"))
    return cns[-1] if cns else "?"


# Authorities on Epic's published well-known list (as Bazzite's check-anticheat
# matches them), plus CachyOS's EAC CA, which Epic lists as tested (Dec 2026)
# but which wasn't on the October list. See docs/design.md.
WELL_KNOWN = re.compile(
    r"Canonical Ltd\. Master Certificate Authority|Fedora Secure Boot CA|Universal Blue|ublue kernel"
    r"|Debian Secure Boot CA|openSUSE Secure Boot CA|SUSE Linux Enterprise Secure Boot CA"
    r"|Rocky Linux Secure Boot Root CA|AlmaLinux|Microsoft (Corporation )?UEFI CA|CachyOS EAC CA"
)


def well_known(der):
    for n in names(der):
        if WELL_KNOWN.search(n):
            return n
    return None


MICROSOFT_DB_NEEDED = ("Microsoft Corporation UEFI CA 2011",)
MICROSOFT_DB_ANY = ("Microsoft UEFI CA 2023", "Microsoft Corporation UEFI CA 2011")
MICROSOFT_KEK_ANY = ("Microsoft Corporation KEK CA 2011", "Microsoft Corporation KEK 2K CA 2023")


def cert_cns(var_data):
    return [common_name(c) for c in certs_in(var_data)]


# --- PE / Authenticode ------------------------------------------------------------


def authenticode_blobs(data):
    """PKCS#7 blobs in a PE image's certificate table, or None if not a PE."""
    if data is None or data[:2] != b"MZ":
        return None
    off = struct.unpack_from("<I", data, 0x3C)[0]
    if data[off:off + 4] != b"PE\0\0":
        return None
    opt = off + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    dirs = opt + (112 if magic == 0x20B else 96)
    start, size = struct.unpack_from("<II", data, dirs + 4 * 8)
    blobs, pos = [], start
    while size and pos + 8 <= start + size:
        length = struct.unpack_from("<I", data, pos)[0]
        if length < 8:
            break
        blobs.append(data[pos + 8:pos + length])
        pos += (length + 7) & ~7
    return blobs


def pe_signers(path):
    """Names (CN/O/OU) in a PE file's signatures; [] if unsigned; None if not PE."""
    with open(path, "rb") as f:
        blobs = authenticode_blobs(f.read())
    if blobs is None:
        return None
    return sorted({n for b in blobs for n in names(b)})


def pe_section(data, wanted):
    """Raw bytes of a named PE section (handles long names via the string table)."""
    off = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, off + 6)[0]
    optsize = struct.unpack_from("<H", data, off + 20)[0]
    symtab, nsyms = struct.unpack_from("<II", data, off + 12)
    strtab = symtab + 18 * nsyms
    for i in range(nsec):
        sec = off + 24 + optsize + 40 * i
        raw = data[sec:sec + 8].rstrip(b"\0")
        if raw.startswith(b"/"):
            start = strtab + int(raw[1:])
            raw = data[start:data.index(b"\0", start)]
        if raw == wanted:
            vsize, _va, rsize, rptr = struct.unpack_from("<IIII", data, sec + 8)
            return data[rptr:rptr + min(vsize, rsize) if vsize else rptr + rsize]
    return None


def shim_vendor_cert(shim_path):
    """The certificate a shim trusts for grub/kernel (its .vendor_cert section)."""
    with open(shim_path, "rb") as f:
        data = f.read()
    sec = pe_section(data, b".vendor_cert")
    if sec is None:
        raise Error(f"{shim_path} has no .vendor_cert section")
    size, _dbx_size, cert_off, _dbx_off = struct.unpack_from("<IIII", sec, 0)
    return sec[cert_off:cert_off + size]


# --- device paths / boot entries ----------------------------------------------------


def file_paths(device_path):
    paths, off = [], 0
    while off + 4 <= len(device_path):
        typ, sub, length = struct.unpack_from("<BBH", device_path, off)
        if length < 4:
            break
        if typ == 0x04 and sub == 0x04:
            paths.append(utf16z(device_path[off + 4:off + length]))
        if typ == 0x7F and sub == 0xFF:
            break
        off += length
    return "".join(paths)


def hd_partuuid(device_path):
    """PARTUUID from the HD media node of a device path, if any."""
    off = 0
    while off + 4 <= len(device_path):
        typ, sub, length = struct.unpack_from("<BBH", device_path, off)
        if length < 4:
            break
        if typ == 0x04 and sub == 0x01 and length >= 42:
            sig = device_path[off + 24:off + 40]
            if device_path[off + 41] == 0x02:  # GPT signature type
                return str(uuid.UUID(bytes_le=sig))
        off += length
    return None


def boot_option(number):
    data = efivar_data(f"Boot{number:04X}")
    if data is None or len(data) < 6:
        return None
    attrs, path_len = struct.unpack_from("<IH", data, 0)
    end = 6
    while end + 1 < len(data) and data[end:end + 2] != b"\0\0":
        end += 2
    desc = data[6:end].decode("utf-16le", errors="replace")
    dp = data[end + 2:end + 2 + path_len]
    return {"num": number, "label": desc, "path": file_paths(dp), "partuuid": hd_partuuid(dp),
            "active": bool(attrs & 1)}


def boot_order():
    d = efivar_data("BootOrder")
    return list(struct.unpack(f"<{len(d) // 2}H", d)) if d else []


def boot_entries():
    out = []
    if not os.path.isdir(EFIVARS):
        return out
    for name in os.listdir(EFIVARS):
        m = re.match(r"^Boot([0-9A-Fa-f]{4})-" + EFI_GLOBAL + "$", name)
        if m:
            e = boot_option(int(m.group(1), 16))
            if e:
                out.append(e)
    return sorted(out, key=lambda e: e["num"])


def boot_current():
    d = efivar_data("BootCurrent")
    return struct.unpack("<H", d[:2])[0] if d else None


def find_entries(loader_path=None, label=None):
    res = []
    for e in boot_entries():
        if loader_path and e["path"].lower() != loader_path.lower():
            continue
        if label and e["label"] != label:
            continue
        res.append(e)
    return res


def efibootmgr(*args):
    if not have("efibootmgr"):
        raise Error("efibootmgr is missing")
    return run(["efibootmgr", *args]).stdout
