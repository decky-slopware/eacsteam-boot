"""Machine Owner Keys: queue Universal Blue's kernel certificate for enrollment.

Bazzite's kernel is signed by Universal Blue; shim accepts it once that
certificate is a MOK. Epic requires every MOK to be well-known, and Universal
Blue's is on Epic's list. eacsteam never enrolls a key it generated itself as a
MOK (own keys go only into db).

Enrolling is a request: eacsteam writes MokNew/MokAuth, and on the next boot
through eacsteam's entry shim starts MokManager, where you confirm with the
one-time password. Nothing is trusted until you do, and cancelling there
changes nothing. If `mokutil` exists it's used; otherwise eacsteam writes the
request itself in the format `mokutil --import --simple-hash` uses (MokAuth =
SHA-256 of MokNew followed by the password in UCS-2), which shim's MokManager
verifies.
"""

import getpass
import hashlib
import os
import subprocess

from . import efi
from .common import Error, have, log, run

ATTRS = 0x7  # non-volatile | boot service | runtime


def enrolled_certs():
    data = None
    for path in (f"{efi.MOK_VARIABLES}/MokListRT", None):
        if path and os.path.exists(path):
            with open(path, "rb") as f:
                data = f.read()
            break
    if data is None:
        data = efi.efivar_data("MokListRT", efi.SHIM_GUID)
    return efi.certs_in(data or b"")


def list_visible():
    """MokListRT only exists when this boot went through shim (shim mirrors the
    boot-time-only MokList into it). Booted via Valve's loader, the enrolled MOKs
    can't be read at all."""
    return (os.path.exists(f"{efi.MOK_VARIABLES}/MokListRT")
            or efi.efivar("MokListRT", efi.SHIM_GUID) is not None)


def is_enrolled(cert):
    """True/False, or None when it can't be known from this boot (no shim)."""
    if cert in enrolled_certs():
        return True
    return False if list_visible() else None


def pending():
    return efi.efivar("MokNew", efi.SHIM_GUID) is not None


def _write_var(name, data):
    path = f"{efi.EFIVARS}/{name}-{efi.SHIM_GUID}"
    if os.path.exists(path):
        subprocess.run(["chattr", "-i", path], capture_output=True)
        os.unlink(path)
    with open(path, "wb") as f:
        f.write(ATTRS.to_bytes(4, "little") + data)


def request_enroll(cert_path, actions):
    with open(cert_path, "rb") as f:
        cert = f.read()
    name = efi.common_name(cert)
    if is_enrolled(cert):
        log(f"{name} is already enrolled as a MOK")
        return False
    preset = os.environ.get("EACSTEAM_MOK_PASSWORD")  # from the Decky plugin's password dialog
    if have("mokutil") and preset is None:
        actions.cmd(["mokutil", "--import", cert_path],
                    f"queue {name} for MOK enrollment with mokutil (it asks for a one-time password)")
        return True
    if not actions.apply:
        actions.do(f"queue {name} for MOK enrollment (MokNew + MokAuth EFI variables)", lambda: None)
        return True
    pw = preset
    if pw is not None and not 1 <= len(pw) <= 256:
        raise Error("the MOK password must be 1 to 256 characters")
    if pw is None:
        print("Choose a one-time password. You'll type it once in the blue MokManager screen\n"
              "on the next boot. That screen has no on-screen keyboard: plug in a USB(-C) keyboard\n"
              "before rebooting, and pick something short (letters/digits).")
    while pw is None:
        pw = getpass.getpass("One-time password: ")
        if not 1 <= len(pw) <= 256:
            print("1 to 256 characters, please.")
            pw = None
            continue
        if getpass.getpass("Again: ") != pw:
            print("They didn't match; try again.")
            pw = None
    mok_new = efi.make_signature_list(cert, efi.SHIM_GUID)
    auth = hashlib.sha256(mok_new + pw.encode("utf-16-le")).digest()
    _write_var("MokNew", mok_new)
    _write_var("MokAuth", auth)
    log(f"queued {name}; MokManager will ask for it on the next boot through the eacsteam entry")
    return True


def cancel_request(actions):
    for name in ("MokNew", "MokAuth"):
        path = f"{efi.EFIVARS}/{name}-{efi.SHIM_GUID}"
        if os.path.exists(path):
            actions.do(f"delete the pending {name} request", _delete, path)


def _delete(path):
    run(["chattr", "-i", path], check=False)
    os.unlink(path)
