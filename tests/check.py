"""Run offline pre-release checks and optional read-only live checks."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
PYTHON = (sys.executable, "-I", "-B")


def check(ok, message):
    if not ok:
        raise SystemExit("Check failed: " + message)


def command(*argv, capture=False, timeout=180):
    result = subprocess.run(
        argv,
        cwd=BASE,
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if capture else None,
        timeout=timeout,
        text=True,
    )
    return result.stdout.strip() if capture else ""


def installed():
    """Compare the active service, widget and IPC with this checkout without changing a setting."""
    manifest = json.loads((BASE / "manifest.json").read_text())
    widget = manifest["id"]
    directory = Path.home() / ".config/omarchy/plugins" / widget
    lib = Path("/usr/local/lib/omarchy-vault")
    for path in (
        "manifest.json",
        "PanelEntry.qml",
        "StatusFile.qml",
        "BackupCard.qml",
        "Model.js",
        "i18n/en.json",
        "i18n/ja.json",
        "i18n/zh-CN.json",
    ):
        check(
            (directory / path).read_bytes() == (BASE / path).read_bytes(), "widget mismatch in " + path
        )
    for path in ("controller.py", "worker.py", "vault_config.py", "ctl", "rebuild.txt", "excludes.txt"):
        check(
            (lib / path).read_bytes() == (BASE / "engine" / path).read_bytes(),
            "service mismatch in " + path,
        )
    check(
        (lib / "RECOVERY.md").read_bytes() == (BASE / "RECOVERY.md").read_bytes(),
        "installed recovery guide",
    )
    unit = "omarchy-vault.service"
    check(
        (Path("/etc/systemd/system") / unit).read_bytes() == (BASE / "engine" / unit).read_bytes(),
        "installed unit",
    )
    for state in ("is-active", "is-enabled"):
        command("systemctl", state, "--quiet", unit, timeout=10)
    # The desktop can briefly be one file-watch notification behind the controller.
    for _ in range(32):
        status = json.loads(command(lib / "ctl", "status", capture=True, timeout=8))
        ui = json.loads(command("omarchy-shell", widget, "status", capture=True, timeout=8))
        if (
            all(status["settings"][key] == ui.get(key) for key in ("enabled", "hours", "cellular"))
            and ui.get("snapshot") == ((status.get("last") or {}).get("id") or "")[:8]
            and ui.get("status") != "unavailable"
            and abs(ui.get("updated", 0) - status["updated"]) <= (3 if status["running"] else 0)
        ):
            break
        time.sleep(0.15)
    else:
        raise SystemExit("The live panel does not agree with the service")
    check(ui.get("version") == manifest["version"], "a previous widget version is still loaded")
    check("identity" not in status and "repository_id" not in status, "private fields in status")
    check(status["version"] == 1, "status protocol")
    if status["settings"]["enabled"] and status["last"]:
        due = max(status["finished"], status["deferred"]) + status["settings"]["hours"] * 3600
        check(status["next"] == due, "schedule")
    if not status["settings"]["enabled"]:
        check(status["next"] == 0, "disabled schedule")
    check(not status.get("warning"), "service reported a warning")
    check(ui.get("status") != "failed", "service reported a failed run")
    print(
        "Live plugin, service files, control socket and schedule agree. No backup started or settings changed."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--render", action="store_true", help="Exercise Quickshell controls at two widths and palettes"
    )
    parser.add_argument(
        "--installed", action="store_true", help="Read-only verification of the active installation only"
    )
    args = parser.parse_args()
    check(os.geteuid() != 0, "run these tests as a regular desktop user")
    if args.installed:
        installed()
        return
    for tool in ("node", "restic", "omarchy", "systemd-analyze"):
        check(shutil.which(tool), "missing " + tool)
    check(
        any(Path(p).is_file() for p in ("/usr/lib/ssh/sftp-server", "/usr/lib/openssh/sftp-server")),
        "install the OpenSSH SFTP server binary for local protocol tests",
    )
    command("omarchy", "plugin", "validate", str(BASE))
    command("systemd-analyze", "verify", str(BASE / "engine/omarchy-vault.service"))
    command("node", "tests/model-test.js")
    command("node", "tests/ui-contract.js")
    command(*PYTHON, "-m", "unittest", "discover", "-s", "tests")
    if args.render:
        check(shutil.which("quickshell"), "missing quickshell")
        command(*PYTHON, "tests/watch-restart.py", timeout=30)
        for options in ([], ["--theme", "tokyo-night", "--compact"]):
            command(*PYTHON, "tests/render.py", *options, "en", "ja", "zh-CN")
    print("Offline checks passed.")


if __name__ == "__main__":
    main()
