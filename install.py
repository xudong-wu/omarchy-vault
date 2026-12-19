"""Offline installation and update of the Omarchy Vault system service."""

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import ModuleType

TARGET = Path("/usr/local/lib/omarchy-vault")
CONFIG = Path("/etc/omarchy-vault/profile.json")
UNIT = Path("/etc/systemd/system/omarchy-vault.service")
STATUS = Path("/run/omarchy-vault/status.json")
STAMP = TARGET / ".vault-install"
VERSION = "omarchy-vault-v1\n"
SCRIPTS = ("vault_config.py", "controller.py", "worker.py", "ctl")
EXPECTED = {*SCRIPTS, "excludes.txt", "rebuild.txt", UNIT.name, "RECOVERY.md"}


def sources(base):
    # Deliberately separate the deployable source from logs, private settings and previews.
    return {
        name: (base / name if name == "RECOVERY.md" else base / "engine" / name).read_text()
        for name in sorted(EXPECTED)
    }


def validate(files, doc):
    if set(files) != EXPECTED:
        raise ValueError("Unexpected installer contents")
    for name in SCRIPTS:
        compile(files[name], name, "exec")
    config = ModuleType("vault_config")
    sys.modules[config.__name__] = config
    exec(compile(files["vault_config.py"], "vault_config.py", "exec"), config.__dict__)
    profile = config.parse(doc)
    tools = [
        "restic",
        "rsync",
        "unshare",
        "ssh",
        "sfdisk",
        "lsblk",
        "nmcli",
        "ip",
        "btrfs",
        "efibootmgr",
        "systemd-inhibit",
        "systemd-analyze",
        "systemctl",
        "pacman",
        "findmnt",
        "find",
        "mount",
        "umount",
    ]
    if profile.tailscale:
        tools.append("tailscale")
    for tool in tools:
        if not shutil.which(tool):
            raise RuntimeError("Missing " + tool)
    return profile


def safe_dir(path):
    for directory in [path, *path.parents]:
        st = directory.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
            raise RuntimeError("Unsafe installation directory " + str(directory))


def install_file(path, raw, mode):
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        os.replace(temp, path)
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        Path(temp).unlink(missing_ok=True)
    if path.read_bytes() != raw:
        raise RuntimeError("Install verification failed for " + str(path))


def run(*args):
    subprocess.run(args, check=True, stdin=subprocess.DEVNULL)


def system_state(op):
    return subprocess.run(["systemctl", op, "--quiet", UNIT.name], check=False).returncode == 0


def wait_ready(profile):
    for _ in range(120):
        if STATUS.with_name("control.sock").is_socket() and STATUS.is_file():
            doc = json.loads(STATUS.read_text())
            if doc.get("source") == profile.source and doc.get("destination") == profile.destination:
                run("systemctl", "is-enabled", UNIT.name)
                run("systemctl", "is-active", UNIT.name)
                return doc
        time.sleep(0.15)
    raise RuntimeError("Check the service journal for startup errors")


def deploy(files, doc, before_start=None, after_start=None):
    if os.geteuid() != 0:
        raise SystemExit("Run --check as the owner first. Installation requires root.")
    os.environ.clear()
    os.environ.update(PATH="/usr/bin", LANG="C.UTF-8", HOME="/root")
    os.chdir("/")
    os.umask(0o077)
    profile = validate(files, doc)
    encoded = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode()
    if len(encoded) > 32768:
        raise ValueError("Profile too large")
    for parent in (TARGET.parent, UNIT.parent, CONFIG.parent.parent):
        safe_dir(parent)
    updating = TARGET.exists() or UNIT.exists() or UNIT.is_symlink()
    if updating:
        safe_dir(TARGET)
        if not STAMP.is_file() or STAMP.read_text() != VERSION:
            raise RuntimeError("Refusing to replace an unrelated installation")
        if STATUS.exists() and json.loads(STATUS.read_text()).get("running"):
            raise RuntimeError("Wait for the active backup to finish before updating")
    if not updating and (CONFIG.exists() or CONFIG.is_symlink()):
        raise RuntimeError("A profile already exists outside a managed installation")
    for path, mode in [(TARGET, 0o755), (CONFIG.parent, 0o700)]:
        if not path.exists():
            path.mkdir(mode=mode)
            path.chmod(mode)
        safe_dir(path)
    output = {
        TARGET / name: (value.encode(), 0o755 if name == "ctl" else 0o644)
        for name, value in files.items()
        if name != UNIT.name
    }
    output.update(
        {
            STAMP: (VERSION.encode(), 0o644),
            CONFIG: (encoded, 0o600),
            UNIT: (files[UNIT.name].encode(), 0o644),
        }
    )
    previous = {}
    for path in output:
        if path.exists() or path.is_symlink():
            st = path.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
                raise RuntimeError("Unsafe installation file " + str(path))
            previous[path] = (path.read_bytes(), stat.S_IMODE(st.st_mode))
    active = updating and system_state("is-active")
    enabled = updating and system_state("is-enabled")
    touched = []
    starting = False
    try:
        if active:
            run("systemctl", "stop", UNIT.name)
        for path, (raw, mode) in output.items():
            touched.append(path)
            install_file(path, raw, mode)
        run("systemd-analyze", "verify", str(UNIT))
        run(
            "/usr/bin/unshare",
            "--mount",
            "--propagation",
            "private",
            "/usr/bin/python3",
            "-I",
            "-B",
            str(TARGET / "worker.py"),
            "preflight",
        )
        run("systemctl", "daemon-reload")
        if before_start:
            before_start(profile)
        starting = True
        run("systemctl", "enable", "--now", UNIT.name)
        status = wait_ready(profile)
        if after_start:
            after_start(status)
        print("Omarchy Vault installed and responding.", flush=True)
    except BaseException:
        # Restore the exact prior code, profile and unit. Never remove backup data.
        if starting:
            run("systemctl", "stop", UNIT.name)
            if not enabled:
                run("systemctl", "disable", UNIT.name)
        for path in reversed(touched):
            if path in previous:
                install_file(path, *previous[path])
            else:
                path.unlink(missing_ok=True)
        if not updating and not any(TARGET.iterdir()):
            TARGET.rmdir()
        run("systemctl", "daemon-reload")
        if active:
            run("systemctl", "start", UNIT.name)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Validate source, dependencies and local profile only"
    )
    parser.add_argument("profile", type=Path, help="Path to a private profile outside the checkout")
    args = parser.parse_args()
    base = Path(__file__).resolve().parent
    if args.profile.resolve().is_relative_to(base):
        parser.error("Store the profile outside this checkout")
    st = args.profile.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_size > 32768 or st.st_mode & 0o077:
        parser.error("Use a regular, private profile file (chmod 600)")
    files = sources(base)
    doc = json.loads(args.profile.read_text())
    if args.check:
        profile = validate(files, doc)
        if os.getuid() != profile.uid:
            parser.error("Run --check as the backup owner")
        for path in (
            profile.credentials,
            *(profile.credentials / name for name in ("known_hosts", "repository.pass", "id_ed25519")),
        ):
            st = path.lstat()
            expected = stat.S_ISDIR if path == profile.credentials else stat.S_ISREG
            if (
                not expected(st.st_mode)
                or st.st_uid != profile.uid
                or (path != profile.credentials and (st.st_nlink != 1 or not 0 < st.st_size < 16384))
                or st.st_mode & 0o077
                or path.resolve() != path
            ):
                parser.error("Check credential permissions and symlinks")
        if (
            hashlib.sha256((profile.credentials / "known_hosts").read_bytes()).hexdigest()
            != profile.known_hosts_sha256
        ):
            parser.error("The known_hosts pin changed")
        print(
            "Local source, dependencies, profile and credential permissions passed. No connection made."
        )
    else:
        deploy(files, doc)


if __name__ == "__main__":
    main()
