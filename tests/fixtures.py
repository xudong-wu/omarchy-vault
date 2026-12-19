"""Non-personal settings and invented history. No host or repository reads."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from vault_config import parse

DOC = {
    "owner": "demo",
    "credentials": "/home/demo/.local/share/omarchy-vault",
    "host": "laptop",
    "source": "Laptop",
    "destination": "Home NAS",
    "server": "backup.example.org",
    "user": "backup",
    "port": 2222,
    "path": "/backups/laptop",
    "tailscale": False,
    "repository_id": "a" * 64,
    "known_hosts_sha256": "b" * 64,
}


def profile(**changes):
    account = SimpleNamespace(
        pw_dir="/home/demo", pw_uid=os.getuid() or 4242, pw_gid=os.getgid() or 4242
    )
    return parse({**DOC, **changes}, lookup=lambda user: account)


def snapshot(end=1735689600):
    return dict(
        id="ab12cd34" * 8,
        start=end - 116,
        end=end,
        size=48 * 1024**3,
        added=19 * 1024**3,
        new=340012,
        files=340012,
        unchanged=0,
        changed=0,
        checked=end + 35,
        samples=16,
    )
