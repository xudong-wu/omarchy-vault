"""Prepare a local Omarchy Vault profile for an existing Restic SFTP repository."""

import hashlib
import json
import os
import pwd
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "engine"))
import vault_config as config

BASE = Path(__file__).resolve().parent


def ask(label, default=""):
    suffix = f" [{default}]" if default else ""
    return input(label + suffix + "  ").strip() or default


def main():
    os.umask(0o077)
    if os.getuid() == 0:
        raise SystemExit("Run as your desktop user.")
    owner = pwd.getpwuid(os.getuid())
    home = Path(owner.pw_dir)
    target = home / ".local/state/omarchy-vault/profile.json"
    if target.exists() or target.is_symlink():
        raise SystemExit(f"Profile already exists. Edit {target} to make changes.")
    print("Create a private profile for an existing SFTP repository.")
    print("This step is offline. Never enter an SSH key or a repository password here.")
    host = ask("Snapshot hostname", socket.gethostname().split(".")[0])
    server = ask("Server name or IP")
    use_tail = ask(
        "Require a Tailscale route and online peer? Use its IPv4 address above. [y/n]", "n"
    ).lower()
    if use_tail not in ("y", "yes", "no", "n"):
        raise SystemExit("Enter y or n.")
    user = ask("SFTP username")
    port = int(ask("SSH port", "22"))
    path = ask("Absolute repository path in the SFTP view", "/backups/" + host)
    directory = Path(
        ask("Private credential directory", str(home / ".local/share/omarchy-vault"))
    ).expanduser()
    if directory.resolve() != directory or home not in directory.parents:
        raise SystemExit("Use a real directory under your home directory.")
    for item in [directory, *(directory / name for name in config.FILES)]:
        if (
            item.is_symlink()
            or not (item.is_dir() if item == directory else item.is_file())
            or item.stat().st_uid != owner.pw_uid
            or (item != directory and (item.stat().st_nlink != 1 or not 0 < item.stat().st_size < 16384))
            or item.stat().st_mode & 0o077
        ):
            raise SystemExit(f"Check ownership, permissions and file type for {item}")
    known = directory / "known_hosts"
    if not 0 < known.stat().st_size < 16384:
        raise SystemExit("Use a dedicated known_hosts file for this server.")
    if ask("Have you verified the server fingerprint independently? [y/n]", "n").lower() not in (
        "yes",
        "y",
    ):
        raise SystemExit("Verify the host fingerprint first.")
    doc = dict(
        owner=owner.pw_name,
        credentials=str(directory),
        host=host,
        source=ask("Computer label", host[:24]),
        destination=ask("Storage label", "NAS"),
        server=server,
        user=user,
        port=port,
        path=path,
        tailscale=use_tail in ("y", "yes"),
        repository_id=ask("Full repository ID from restic cat config"),
        known_hosts_sha256=hashlib.sha256(known.read_bytes()).hexdigest(),
        exclude=[],
        check_paths=[],
        sample_files=[],
    )
    config.parse(doc)
    if target.resolve().is_relative_to(BASE):
        raise SystemExit("Keep this profile outside the checkout.")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with target.open("x") as stream:
        json.dump(doc, stream, indent=2)
        stream.write("\n")
    print(f"Private profile saved to {target}")
    print("Next, run the offline checks from the setup guide.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        raise SystemExit(str(error)) from None
    except (KeyboardInterrupt, EOFError):
        raise SystemExit("Setup cancelled.") from None
