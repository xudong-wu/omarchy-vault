"""Parse the administrator's fixed profile. No commands or secrets are accepted here."""

import json
import os
import pwd
import re
import stat
from dataclasses import dataclass
from ipaddress import IPv4Address
from pathlib import Path

CONFIG = Path("/etc/omarchy-vault/profile.json")
LIB = Path("/usr/local/lib/omarchy-vault")
RUN = Path("/run/omarchy-vault")
DATA = Path("/var/lib/omarchy-vault")
CACHE = Path("/var/cache/omarchy-vault")
HEX = re.compile("[0-9a-f]{64}")
ACCOUNT = re.compile(r"[a-zA-Z_][a-zA-Z0-9_.-]{0,62}")
DNS = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
FILES = ("known_hosts", "id_ed25519", "repository.pass")


def check(condition, field):
    if not condition:
        raise ValueError("Invalid profile field " + field)


def absolute(value, key):
    check(
        isinstance(value, str)
        and 1 < len(value) <= 512
        and re.fullmatch(r"(/[a-zA-Z0-9_.+-]+)+", value) is not None
        and all(part not in (".", "..") for part in value.split("/")[1:]),
        key,
    )
    return Path(value)


def paths(values, key):
    check(isinstance(values, list) and len(values) <= 64, key)
    return tuple(absolute(v, key) for v in values)


def hostname(value, key):
    check(
        isinstance(value, str)
        and 1 <= len(value) <= 253
        and all(DNS.fullmatch(part) for part in value.split(".")),
        key,
    )
    return value


@dataclass(frozen=True)
class Profile:
    uid: int
    gid: int
    home: Path
    credentials: Path
    host: str
    source: str
    destination: str
    server: str
    user: str
    port: int
    path: Path
    tailscale: bool
    repository_id: str
    known_hosts_sha256: str
    exclude: tuple
    check_paths: tuple
    sample_files: tuple

    @property
    def repository(self):
        return f"sftp:{self.user}@{self.server}:{self.path}"


def parse(doc, lookup=pwd.getpwnam):
    required = {
        "owner",
        "credentials",
        "host",
        "source",
        "destination",
        "server",
        "user",
        "port",
        "path",
        "tailscale",
        "repository_id",
        "known_hosts_sha256",
    }
    optional = {"exclude", "check_paths", "sample_files"}
    check(type(doc) is dict and required <= doc.keys() <= required | optional, "keys")
    for key in ("owner", "user"):
        check(isinstance(doc[key], str) and ACCOUNT.fullmatch(doc[key]), key)
    owner = lookup(doc["owner"])
    home = absolute(owner.pw_dir, "home")
    check(owner.pw_uid > 0 and owner.pw_gid > 0 and home.parent == Path("/home"), "owner")
    credentials = absolute(doc["credentials"], "credentials")
    check(home in credentials.parents and len(credentials.parts) >= len(home.parts) + 2, "credentials")
    for key in ("source", "destination"):
        label = doc[key]
        check(
            isinstance(label, str)
            and label.strip() == label
            and 1 <= len(label) <= 24
            and all(c.isalnum() or c in " ._-" for c in label),
            key,
        )
    for key in ("repository_id", "known_hosts_sha256"):
        check(isinstance(doc[key], str) and HEX.fullmatch(doc[key]), key)
    check(type(doc["port"]) is int and 1 <= doc["port"] <= 65535, "port")
    check(type(doc["tailscale"]) is bool, "tailscale")
    hostname(doc["host"], "host")
    hostname(doc["server"], "server")
    if doc["tailscale"]:
        IPv4Address(doc["server"])
    excluded = paths(doc.get("exclude", []), "exclude")
    required_paths = paths(doc.get("check_paths", []), "check_paths")
    samples = paths(doc.get("sample_files", []), "sample_files")
    check(len(samples) <= 12, "sample_files")
    for path in (
        home,
        Path("/boot"),
        Path("/etc/fstab"),
        Path("/usr/bin/bash"),
        Path("/.omarchy-vault-recovery"),
        *required_paths,
        *samples,
    ):
        check(
            all(path != item and item not in path.parents for item in (credentials, *excluded)),
            "exclude",
        )
    return Profile(
        owner.pw_uid,
        owner.pw_gid,
        home,
        credentials,
        doc["host"],
        doc["source"],
        doc["destination"],
        doc["server"],
        doc["user"],
        doc["port"],
        absolute(doc["path"], "path"),
        doc["tailscale"],
        doc["repository_id"],
        doc["known_hosts_sha256"],
        excluded,
        required_paths,
        samples,
    )


def load():
    fd = os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        st = os.fstat(fd)
        check(
            stat.S_ISREG(st.st_mode)
            and st.st_uid == 0
            and st.st_mode & 0o077 == 0
            and st.st_size <= 32768,
            "profile permissions or size",
        )
        return parse(json.loads(file.read(32769)))
