"""Capture a read-only snapshot set and verify the upload with a separate restore."""

import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vault_config import CACHE, DATA, FILES, LIB, RUN, load

PROFILE = None
MOBILE = RUN / "mobile.json"
MARKER = DATA / "staging"
SOURCE = Path("/")
PACKAGE_LOCK = Path("/var/lib/pacman/db.lck")
STAGE = Path("/.omarchy-vault-staging")
ROOT = STAGE / "root"
META_NAME = Path("/.omarchy-vault-recovery")
META = META_NAME
GIB = 1024**3
DEVICE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}")
UUID = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
SID = re.compile(r"[a-f0-9]{64}")
SUBVOLS = (("home", "home"), ("var/lib/machines", "machines"), ("var/lib/portables", "portables"))
stopping = False


class Problem(Exception):
    pass


def require(test, code):
    if not test:
        raise Problem(code)


def emit(**event):
    print(json.dumps(event, separators=(",", ":")), flush=True)


def stopping_requested(*args):
    global stopping
    stopping = True


def cancelled():
    if stopping:
        raise Problem("cancelled")


def cmd(*args, timeout=45, code="unknown", okay=(0,)):
    try:
        result = subprocess.run(
            [str(x) for x in args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Problem(code) from None
    require(result.returncode in okay, code)
    return result.stdout.decode("utf-8", errors="replace")


def size(n):
    return int(n) if type(n) in (int, float) and 0 <= n <= 2**53 - 1 else 0


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def credential(name, dest):
    # Refuse symlinks even in intermediate user-owned directories. Only local copies in tmpfs.
    with contextlib.ExitStack() as opened:
        fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
        opened.callback(os.close, fd)
        for part in PROFILE.credentials.parts[1:]:
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            opened.callback(os.close, fd)
        directory = os.fstat(fd)
        require(directory.st_uid == PROFILE.uid and not directory.st_mode & 0o077, "credentials")
        f = opened.enter_context(
            os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb")
        )
        st = os.fstat(f.fileno())
        require(
            stat.S_ISREG(st.st_mode)
            and st.st_nlink == 1
            and st.st_uid == PROFILE.uid
            and not st.st_mode & 0o077
            and 0 < st.st_size < 16384,
            "credentials",
        )
        b = f.read(16384)
        require(len(b) == st.st_size, "credentials")
        if name == "known_hosts":
            require(hashlib.sha256(b).hexdigest() == PROFILE.known_hosts_sha256, "credentials")
        with (dest / name).open("xb") as out:
            out.write(b)


def power(ac_only, supplies=Path("/sys/class/power_supply")):
    batteries = []
    for supply in supplies.iterdir():
        kind = (supply / "type").read_text().strip()
        if (supply / "scope").exists() and (supply / "scope").read_text().strip() == "Device":
            continue
        if kind == "Battery":
            if (supply / "present").exists() and (supply / "present").read_text().strip() == "0":
                continue
            batteries.append(supply)
        elif (supply / "online").exists() and (supply / "online").read_text().strip() == "1":
            return
    if not batteries:
        return
    require(not ac_only, "power")
    for battery in batteries:
        require(
            (battery / "capacity").is_file() and int((battery / "capacity").read_text()) > 20, "battery"
        )


def network():
    routes = []
    for af in ("-4", "-6"):
        routes.extend(
            json.loads(cmd("ip", "-j", af, "route", "show", "default", timeout=5, code="offline"))
        )
    lines = cmd(
        "nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device", "status", timeout=6, code="offline"
    ).splitlines()
    devices = {}
    for line in lines:
        parts = line.split(":")
        if len(parts) == 3 and DEVICE.fullmatch(parts[0]):
            devices[parts[0]] = parts[1:]
    return routes, devices


def policy(routes, devices, allow, initial):
    """Permit only understood default routes. A GSM modem can use a different data interface."""
    devs = {x.get("dev", "") for x in routes}
    wifi = {d for d in devs if devices.get(d) == ["wifi", "connected"]}
    lan = {
        d for d in devs if devices.get(d) == ["ethernet", "connected"] and d.startswith(("en", "eth"))
    }
    modems = {
        d for d, (typ, state) in devices.items() if typ in ("gsm", "cdma") and state == "connected"
    }
    cell = {d for d in devs if d.startswith(("wwan", "rmnet", "ppp"))} | (modems & devs)
    require(devs and not devs - wifi - lan - cell, "offline")
    if not wifi and not lan:
        require(allow and cell, "mobile")
        return "mobile", False, set()
    if allow:
        return ("mixed" if cell or modems else "lan" if lan else "wifi"), False, wifi | lan
    if cell or modems:
        require(initial and len(modems) == 1, "mobile")
    return ("lan" if lan else "wifi"), next(iter(modems), False), wifi | lan


def permitted(cfg, initial=False):
    power(cfg["acOnly"])
    via, pause, devices = policy(*network(), cfg["cellular"], initial)
    if not cfg["cellular"]:
        for dev in devices:
            metered = cmd(
                "nmcli", "-g", "GENERAL.METERED", "device", "show", dev, timeout=5, code="offline"
            ).strip()
            require(metered in ("no", "no (guessed)"), "metered")
    return via, pause


def nas_route():
    if not PROFILE.tailscale:
        return
    route = json.loads(cmd("ip", "-j", "route", "get", PROFILE.server, timeout=5, code="nas"))
    require(len(route) == 1 and route[0].get("dev") == "tailscale0", "nas")


def nas_online():
    if not PROFILE.tailscale:
        return
    nas_route()
    status = json.loads(cmd("tailscale", "status", "--json", timeout=8, code="nas"))
    require(
        any(
            peer.get("Online") is True and PROFILE.server in (peer.get("TailscaleIPs") or [])
            for peer in (status.get("Peer") or {}).values()
        ),
        "nas",
    )


def mobile_id(device):
    require(DEVICE.fullmatch(device), "reconnect")
    return cmd(
        "nmcli", "-g", "GENERAL.CON-UUID", "device", "show", device, timeout=7, code="reconnect"
    ).strip()


def disconnect(device):
    identifier = mobile_id(device)
    require(UUID.fullmatch(identifier) and not MOBILE.exists(), "disconnect")
    with MOBILE.open("x") as f:
        json.dump({"uuid": identifier, "device": device}, f)
        f.flush()
        os.fsync(f.fileno())
    cmd("nmcli", "--wait", "20", "device", "disconnect", device, timeout=26, code="disconnect")
    emit(mobilePaused=True)


def reconnect():
    if not MOBILE.exists():
        return
    saved = json.loads(MOBILE.read_text())
    uid, device = saved["uuid"], saved["device"]
    require(UUID.fullmatch(uid) and DEVICE.fullmatch(device), "reconnect")
    current = mobile_id(device)
    # Respect a profile chosen manually during the backup.
    if not UUID.fullmatch(current):
        cmd(
            "nmcli",
            "--wait",
            "40",
            "connection",
            "up",
            "uuid",
            uid,
            "ifname",
            device,
            timeout=47,
            code="reconnect",
        )
        require(mobile_id(device) == uid, "reconnect")
    MOBILE.unlink()
    emit(mobilePaused=False)


def boot_disk():
    part = cmd("findmnt", "-nro", "SOURCE", "--mountpoint", "/boot", code="layout").strip()
    require(re.fullmatch(r"/dev/[a-zA-Z0-9_.-]+", part), "layout")
    parent = cmd("lsblk", "-dnpo", "PKNAME", part, code="layout").strip()
    require(re.fullmatch(r"/dev/[a-zA-Z0-9_.-]+", parent) and Path(parent).is_block_device(), "layout")
    return parent


def layout():
    roots = []
    for path in ("/", "/home"):
        fields = cmd(
            "findmnt", "-nro", "FSTYPE,FSROOT,UUID", "--mountpoint", path, code="layout"
        ).split()
        require(
            len(fields) == 3
            and fields[0] == "btrfs"
            and fields[1].startswith("/")
            and UUID.fullmatch(fields[2]),
            "layout",
        )
        roots.append(fields)
    require(roots[0][2] == roots[1][2] and roots[0][1] != roots[1][1], "layout")
    require(
        cmd("findmnt", "-nro", "FSTYPE,FSROOT", "--mountpoint", "/boot", code="layout").strip()
        == "vfat /",
        "layout",
    )
    require(PROFILE.home.is_dir() and PROFILE.home.resolve() == PROFILE.home, "layout")
    boot_disk()
    known = {
        "/",
        "/home",
        "/swap",
        "/.snapshots",
        "/var/cache/pacman/pkg",
        "/var/log",
        "/var/lib/machines",
        "/var/lib/portables",
    }
    for path in ("/", "/home"):
        found = set(
            cmd(
                "find",
                path,
                "-xdev",
                "-type",
                "d",
                "-inum",
                "256",
                "-print0",
                timeout=120,
                code="layout",
            ).split("\0")
        ) - {""}
        require(not found - known, "layout")
    require(not PACKAGE_LOCK.exists(), "maintenance")
    require(all(shutil.disk_usage(p).free > 5 * GIB for p in ("/", "/var/cache")), "space")
    require(os.readlink("/proc/self/ns/mnt") != os.readlink("/proc/1/ns/mnt"), "layout")


def tree_hash(directory):
    return {
        str(f.relative_to(directory)): digest(f) for f in sorted(directory.rglob("*")) if f.is_file()
    }


def metadata():
    commands = {
        "disk-layout.sfdisk": ["sfdisk", "--dump", boot_disk()],
        "devices.json": [
            "lsblk",
            "--json",
            "-b",
            "-o",
            "NAME,PATH,TYPE,PTTYPE,SIZE,FSTYPE,FSVER,UUID,PARTUUID,LOG-SEC,PHY-SEC,MOUNTPOINTS",
        ],
        "mounts.json": ["findmnt", "-J", "--real", "-o", "TARGET,SOURCE,FSROOT,FSTYPE,OPTIONS"],
        "subvolumes.txt": ["btrfs", "subvolume", "list", "-a", "/"],
        "boot-entries.txt": ["efibootmgr", "-v"],
        "kernel.txt": ["uname", "-r"],
        "packages.txt": ["pacman", "-Q"],
        "explicit.txt": ["pacman", "-Qqe"],
        "foreign.txt": ["pacman", "-Qqm"],
    }
    for name, args in commands.items():
        (META / name).write_text(
            cmd(*args, code="layout", okay=(0, 1) if name == "foreign.txt" else (0,))
        )
    (META / "README.txt").write_text((LIB / "rebuild.txt").read_text())


def clean_stage():
    # Delete only the fixed names reserved by this run. No recursive removal of snapshot roots.
    if not MARKER.exists():
        require(not STAGE.exists() and not META.exists(), "busy")
        return
    require(MARKER.read_text() == "omarchy-vault-v1\n", "cleanup")
    for path in (STAGE, META):
        if path.exists() or path.is_symlink():
            st = path.lstat()
            require(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o077, "cleanup")
    if STAGE.exists():
        for name in ("portables", "machines", "home", "root"):
            p = STAGE / name
            if p.exists():
                require(not p.is_symlink() and p.stat().st_ino == 256, "cleanup")
                require(
                    cmd("btrfs", "property", "get", "-ts", p, "ro", code="cleanup").strip() == "ro=true",
                    "cleanup",
                )
                cmd("btrfs", "subvolume", "delete", p, code="cleanup")
        for name in ("verify", "efi"):
            p = STAGE / name
            if p.exists():
                require(not p.is_symlink() and not os.path.ismount(p), "cleanup")
                shutil.rmtree(p)
        STAGE.rmdir()
    if META.exists():
        shutil.rmtree(META)
    MARKER.unlink()


def bind(src, dest, stack):
    require(dest.is_dir() and dest.resolve() == dest, "layout")
    cmd("mount", "--bind", src, dest, code="layout")
    stack.callback(cmd, "umount", dest, code="cleanup")
    cmd("mount", "-o", "remount,bind,ro", dest, code="layout")
    flags = cmd("findmnt", "-n", "-o", "OPTIONS", "--mountpoint", dest, code="layout").strip().split(",")
    require("ro" in flags, "layout")


def snap(src, dest):
    cmd("btrfs", "subvolume", "snapshot", "-r", src, dest, code="layout")
    require(
        cmd("btrfs", "property", "get", "-ts", dest, "ro", code="layout").strip() == "ro=true", "layout"
    )


def capture(stack):
    require(not STAGE.exists() and not META.exists() and not MARKER.exists(), "busy")
    with MARKER.open("x") as token:
        token.write("omarchy-vault-v1\n")
        token.flush()
        os.fsync(token.fileno())
    STAGE.mkdir(mode=0o700)
    META.mkdir(mode=0o700)
    metadata()
    cancelled()
    efi = STAGE / "efi"
    efi.mkdir()
    cmd("rsync", "-a", "/boot/", str(efi) + "/", code="layout", timeout=180)
    boot = tree_hash(efi)
    require(any(name.lower().endswith(".efi") for name in boot), "layout")
    (META / "boot-sha256.json").write_text(json.dumps(boot, sort_keys=True, indent=2))
    require(not PACKAGE_LOCK.exists(), "maintenance")
    snap("/", ROOT)
    volumes = []
    for path, name in SUBVOLS:
        source = SOURCE / path
        if name != "home" and (not source.exists() or source.lstat().st_ino != 256):
            continue
        require(source.is_dir() and source.resolve() == source and source.stat().st_ino == 256, "layout")
        volumes.append(path)
        snap("/" + path, STAGE / name)
        bind(STAGE / name, ROOT / path, stack)
    bind(efi, ROOT / "boot", stack)
    require(
        not PACKAGE_LOCK.exists()
        and tree_hash(SOURCE / "boot") == boot
        and cmd("pacman", "-Q") == (META / "packages.txt").read_text(),
        "maintenance",
    )

    return volumes


def client(run, cfg):
    try:
        for item in FILES:
            credential(item, run)
    except OSError:
        raise Problem("credentials") from None
    rules = (LIB / "excludes.txt").read_text().splitlines()
    rules.extend(str(path) for path in (PROFILE.credentials, *PROFILE.exclude))
    (run / "excludes").write_text(
        "".join((str(ROOT) if line.startswith("/") else "") + line + "\n" for line in rules)
    )
    ssh = (
        f"/usr/bin/ssh -F /dev/null -oBatchMode=yes -oStrictHostKeyChecking=yes "
        f"-oIdentitiesOnly=yes -oIdentityAgent=none -oControlPath=none -oPreferredAuthentications=publickey "
        f"-oGlobalKnownHostsFile=none -oUserKnownHostsFile={run}/known_hosts -oConnectTimeout=15 "
        f"-oServerAliveInterval=20 -oServerAliveCountMax=3 -i {run}/id_ed25519 -p {PROFILE.port} -s {PROFILE.user}@{PROFILE.server} sftp"
    )
    args = [
        "/usr/bin/restic",
        "-r",
        PROFILE.repository,
        "-o",
        "sftp.command=" + ssh,
        "-p",
        str(run / "repository.pass"),
        "--retry-lock",
        "45s",
        "--cache-dir",
        str(CACHE),
    ]
    if cfg["limit"]:
        args.extend(["--limit-upload", str(cfg["limit"])])
    return args


def end_process(proc):
    if proc.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        proc.send_signal(signal.SIGINT)
        try:
            proc.wait(timeout=16)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()


def exit_reason(rc, details, fallback):
    if b"no space left" in details or b"quota exceeded" in details:
        return "space"
    if rc == 12 or any(
        msg in details
        for msg in (b"permission denied", b"wrong password", b"host key verification failed")
    ):
        return "credentials"
    if rc == 11 or b"already locked" in details:
        return "busy"
    if rc == 10:
        return "config"
    if rc == 3 and fallback == "transfer":
        return "incomplete"
    return fallback


class Session:
    def __init__(self, cfg, run):
        self.cfg, self.run = cfg, run
        self.client = client(run, cfg)
        self.volumes = []
        self.network_check = 0
        self.via = ""

    def guard(self, force=False):
        cancelled()
        if force or time.monotonic() >= self.network_check:
            via, _ = permitted(self.cfg)
            nas_route()
            if via != self.via:
                self.via = via
                emit(via=via)
            self.network_check = time.monotonic() + 3

    def call(self, args, code, timeout=180, cwd=None, on_line=None, cap=4 * 1024 * 1024):
        self.guard(True)
        deadline = time.monotonic() + timeout
        # Drain both streams together. Only a bounded diagnostic fragment stays in memory.
        proc = subprocess.Popen(
            self.client + args,
            cwd=cwd,
            start_new_session=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
        )
        result = bytearray()
        details = bytearray()
        streams = {proc.stdout, proc.stderr}
        try:
            while streams:
                self.guard()
                left = deadline - time.monotonic()
                require(left > 0, "timeout")
                for pipe in select.select(list(streams), [], [], min(left, 0.55))[0]:
                    block = os.read(pipe.fileno(), 262144)
                    if not block:
                        streams.remove(pipe)
                        continue
                    if pipe is proc.stderr:
                        if len(details) < 16384:
                            details.extend(block[: 16384 - len(details)])
                        continue
                    result.extend(block)
                    if on_line:
                        lines = result.split(b"\n")
                        result = lines.pop()
                        for line in lines:
                            require(len(line) <= cap, code)
                            if line:
                                on_line(line)
                    require(len(result) <= cap, code)
            if on_line and result:
                on_line(bytes(result))
                result.clear()
            try:
                rc = proc.wait(timeout=min(10, max(0, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                raise Problem("timeout") from None
            if rc:
                raise Problem(exit_reason(rc, details.lower(), code))
            return bytes(result)
        finally:
            end_process(proc)
            proc.stdout.close()
            proc.stderr.close()

    def upload(self):
        summary = None

        def event(line):
            nonlocal summary
            row = json.loads(line)
            if row.get("message_type") == "status":
                total = size(row.get("total_bytes"))
                pct = min(99, int(100 * max(0, row.get("percent_done", 0))))
                emit(
                    phase="uploading" if total else "scanning",
                    total=total,
                    done=size(row.get("bytes_done")),
                    files=size(row.get("files_done")),
                    fileTotal=size(row.get("total_files")),
                    seconds=size(row.get("seconds_remaining")),
                    percent=pct,
                )
            elif row.get("message_type") == "summary":
                summary = row

        args = [
            "backup",
            "-x",
            "--host",
            PROFILE.host,
            "--tag",
            "full-system",
            "--group-by",
            "host,tags",
            "--exclude-file",
            str(self.run / "excludes"),
            "--json",
            "--compression",
            "auto",
            "--read-concurrency",
            "3",
            ".",
            "boot",
            *self.volumes,
        ]
        emit(phase="scanning")
        self.call(args, "transfer", timeout=5 * 3600, cwd=ROOT, on_line=event)
        require(summary and SID.fullmatch(summary.get("snapshot_id", "")), "incomplete")
        emit(
            phase="verifying",
            percent=100,
            total=size(summary["total_bytes_processed"]),
            done=size(summary["total_bytes_processed"]),
            files=size(summary["total_files_processed"]),
            added=size(summary["data_added_packed"]),
            changed=size(summary.get("files_changed")),
            seconds=0,
        )
        return summary["snapshot_id"]

    def verify(self, sid):
        home = PROFILE.home
        need = {
            "/etc/fstab",
            "/usr/bin/bash",
            str(home),
            "/boot",
            str(META_NAME / "disk-layout.sfdisk"),
            str(META_NAME / "packages.txt"),
        }
        for path in (*PROFILE.check_paths, home / ".config", home / "Documents"):
            if (ROOT / path.relative_to("/")).exists():
                need.add(str(path))
        need.update("/" + p for p in self.volumes)
        deny = {
            "/.snapshots",
            "/var/cache",
            "/var/log",
            "/swap/swapfile",
            str(home / ".cache"),
            str(PROFILE.credentials),
            "/etc/omarchy-vault",
            str(DATA),
            str(STAGE),
            *(str(path) for path in PROFILE.exclude),
        }

        excluded_prefixes = tuple(path + "/" for path in deny)

        def accept(line):
            path = json.loads(line).get("path")
            if path is None:  # The first JSON record describes the snapshot itself.
                return
            require(
                isinstance(path, str)
                and path.startswith("/")
                and path not in deny
                and not path.startswith(excluded_prefixes),
                "integrity",
            )
            need.discard(path)

        self.call(["ls", "--json", sid], "integrity", timeout=600, on_line=accept)
        require(not need, "integrity")
        # Read samples from remote storage, bypassing the local cache.
        paths = [str(META_NAME), "/etc/fstab", "/usr/bin/bash"]
        for p in (*PROFILE.sample_files, home / ".config/omarchy/shell.json"):
            f = ROOT / p.relative_to("/")
            if (
                f.is_file()
                and f.resolve() == f
                and f.stat().st_size < 8 * 1024**2
                and str(p) not in paths
            ):
                paths.append(str(p))
        efi = [
            p
            for p in (ROOT / "boot").rglob("*")
            if p.is_file() and p.suffix.lower() == ".efi" and not any(c in str(p) for c in "?[]*\\")
        ]
        if efi:
            paths.append("/" + str(min(efi, key=lambda p: p.stat().st_size).relative_to(ROOT)))
        dest = STAGE / "verify"
        dest.mkdir()
        self.call(
            ["--no-cache", "restore", "--verify", sid, "--target", str(dest)]
            + [v for p in paths for v in ("--include", p)],
            "restore",
            timeout=600,
        )
        require(tree_hash(dest / META_NAME.name) == tree_hash(META), "restore")
        for path in paths[1:]:
            original, restored = ROOT / path[1:], dest / path[1:]
            require(
                restored.is_file()
                and restored.resolve() == restored
                and digest(restored) == digest(original),
                "restore",
            )
        return len(tree_hash(dest))

    def run_backup(self):
        emit(phase="connecting")
        config = json.loads(self.call(["cat", "config"], "nas", timeout=100))
        require(config.get("id") == PROFILE.repository_id and config.get("version") == 2, "config")
        emit(phase="capturing")
        with contextlib.ExitStack() as mounts:
            self.volumes = capture(mounts)
            sid = self.upload()
            samples = self.verify(sid)
        emit(phase="cleaning")
        clean_stage()
        result = dict(checked=self.cfg["checked"], stored=0, warning="")
        if time.time() - self.cfg["checked"] >= 7 * 86400:
            emit(phase="checking")
            self.call(["check"], "integrity", timeout=2700, on_line=lambda line: None)
            result["checked"] = int(time.time())
        emit(phase="measuring")
        snapshots = json.loads(
            self.call(
                ["snapshots", "--host", PROFILE.host, "--tag", "full-system", "--json"],
                "integrity",
                timeout=240,
                cap=24 * 1024**2,
            )
        )
        entries = [
            entry(s)
            for s in snapshots
            if s.get("hostname") == PROFILE.host
            and "full-system" in s.get("tags", [])
            and s.get("summary")
            and SID.fullmatch(s.get("id", ""))
        ]
        entries.sort(key=lambda x: x["start"], reverse=True)
        last = next((s for s in entries if s["id"] == sid), None)
        require(last and last["files"] and last["size"], "integrity")
        last["samples"] = samples
        result.update(count=len(entries), recent=entries[:10], last=last)
        try:
            stat_result = json.loads(
                self.call(
                    [
                        "stats",
                        "--mode",
                        "raw-data",
                        "--host",
                        PROFILE.host,
                        "--tag",
                        "full-system",
                        "--json",
                    ],
                    "integrity",
                    timeout=900,
                )
            )
            result["stored"] = size(stat_result.get("total_size"))
            if not result["stored"]:
                result["warning"] = "stats"
        except (Problem, ValueError):
            # The snapshot and restore have already been verified.
            result["warning"] = "stats"
        return result


def entry(s):
    summary = s["summary"]
    start = int(datetime.datetime.fromisoformat(s["time"]).timestamp())
    end = int(datetime.datetime.fromisoformat(summary.get("backup_end") or s["time"]).timestamp())
    return dict(
        id=s["id"],
        start=start,
        end=end,
        size=size(summary["total_bytes_processed"]),
        added=size(summary["data_added_packed"]),
        files=size(summary["total_files_processed"]),
        changed=size(summary.get("files_changed")),
        new=size(summary.get("files_new")),
        unchanged=size(summary.get("files_unmodified")),
    )


def clear_abandoned_sessions():
    # After a hard stop, remove only our own tmpfs files. Never follow an unexpected link.
    for directory in RUN.glob("session-*"):
        require(re.fullmatch(r"session-[a-z0-9_]{8}", directory.name), "cleanup")
        st = directory.lstat()
        require(
            stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and not st.st_mode & 0o077, "cleanup"
        )
        files = list(directory.iterdir())
        for item in files:
            info = item.lstat()
            require(
                item.name in (*FILES, "excludes")
                and stat.S_ISREG(info.st_mode)
                and info.st_uid == os.geteuid(),
                "cleanup",
            )
        for item in files:
            item.unlink()
        directory.rmdir()


def recovery():
    failed = False
    try:
        clear_abandoned_sessions()
    except (OSError, Problem):
        failed = True
    for fn, flag in [(reconnect, MOBILE), (clean_stage, MARKER)]:
        if flag.exists():
            try:
                fn()
            except Exception:
                failed = True
    return int(failed)


def perform(cfg):
    result = dict(reason="", warning="")
    inhibitor = None
    try:
        require(not MOBILE.exists() and not MARKER.exists(), "cleanup")
        via, pause = permitted(cfg, initial=True)
        emit(phase="preparing", via=via)
        nas_online()
        layout()
        cancelled()
        with tempfile.TemporaryDirectory(dir=RUN, prefix="session-") as run:
            session = Session(cfg, Path(run))
            inhibitor = subprocess.Popen(
                [
                    "systemd-inhibit",
                    "--what=sleep:idle",
                    "--mode=block",
                    "--who=Omarchy Vault",
                    "--why=Saving files and verifying the backup",
                    "/usr/bin/cat",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if pause:
                disconnect(pause)
            for count in range(12):
                cancelled()
                try:
                    permitted(cfg)
                    nas_route()
                    break
                except Problem:
                    if count == 11:
                        raise
                    time.sleep(0.5)
            require(inhibitor.poll() is None, "unknown")
            result.update(session.run_backup())
    except Problem as exc:
        locations = [
            str(x.lineno) for x in traceback.extract_tb(exc.__traceback__) if x.filename == __file__
        ]
        print("Vault worker", str(exc), "at", ",".join(locations), file=sys.stderr)
        result["reason"] = str(exc)
    except OSError as exc:
        print(
            "Local operation failed",
            type(exc).__name__,
            exc.errno,
            [x.lineno for x in traceback.extract_tb(exc.__traceback__) if x.filename == __file__],
            file=sys.stderr,
        )
        result["reason"] = "space" if exc.errno in (28, 122) else "layout"
    except Exception as exc:
        print(
            "Worker failed",
            type(exc).__name__,
            [x.lineno for x in traceback.extract_tb(exc.__traceback__) if x.filename == __file__],
            file=sys.stderr,
        )
        result["reason"] = "unknown"
    finally:
        if MOBILE.exists():
            emit(phase="reconnecting")
            try:
                reconnect()
            except Exception:
                result["warning"] = "reconnect"
        if MARKER.exists():
            emit(phase="cleaning")
            try:
                clean_stage()
            except Exception:
                result["warning"] = "cleanup"
        if inhibitor:
            inhibitor.stdin.close()
            try:
                inhibitor.wait(timeout=5)
            except subprocess.TimeoutExpired:
                inhibitor.terminate()
    emit(final=True, **result)


def main():
    global PROFILE
    os.umask(0o077)
    os.environ.clear()
    os.environ.update(
        PATH="/usr/bin", HOME="/root", LC_ALL="C.UTF-8", GOMAXPROCS="4", RESTIC_PROGRESS_FPS="0.5"
    )
    require(os.geteuid() == 0, "config")
    if sys.argv[1] == "preflight":
        PROFILE = load()
        try:
            layout()
            with tempfile.TemporaryDirectory(dir="/run", prefix="vault-check-") as run:
                for item in FILES:
                    credential(item, Path(run))
        except Problem as exc:
            raise SystemExit("Preflight failed at " + str(exc)) from None
        print("Verified local filesystem layout, credential permissions and host key pin.")
        return 0
    if not RUN.is_dir() and sys.argv[1] == "recover":
        return 0
    with (RUN / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if sys.argv[1] == "recover":
            return recovery()
        PROFILE = load()
        signal.signal(signal.SIGTERM, stopping_requested)
        signal.signal(signal.SIGINT, stopping_requested)
        perform(json.loads(sys.argv[1]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
