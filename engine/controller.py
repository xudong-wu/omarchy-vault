"""Run a single local backup schedule and a narrow, owner-only control protocol."""

import asyncio
import contextlib
import json
import os
import re
import signal
import socket
import struct
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vault_config import DATA, LIB, RUN, load

SOCK = RUN / "control.sock"
STATE = DATA / "state.json"
STATUS = RUN / "status.json"
# Only this finite set of local preferences may cross the privilege boundary.
VALUES = {
    "enabled": (True, False),
    "hours": (1, 3, 6, 12, 24, 168),
    "cellular": (False, True),
    "acOnly": (False, True),
    "limit": (0, 1024, 2048, 5120, 10240),
    "alert": (0, 25, 50, 100, 250, 500, 1000),
}
DEFAULTS = dict(enabled=True, hours=6, cellular=False, acOnly=False, limit=0, alert=0)
WAIT = {"mobile", "offline", "metered", "power", "battery", "maintenance", "nas", "switching"}
PROGRESS = ("done", "total", "files", "fileTotal", "seconds", "added", "changed", "percent")
PHASES = {
    "preparing",
    "connecting",
    "capturing",
    "scanning",
    "uploading",
    "verifying",
    "checking",
    "measuring",
    "reconnecting",
    "cleaning",
}
REASONS = WAIT | {
    "cancelled",
    "interrupted",
    "config",
    "space",
    "layout",
    "credentials",
    "transfer",
    "restore",
    "integrity",
    "busy",
    "timeout",
    "cleanup",
    "disconnect",
    "unknown",
    "incomplete",
    "reconnect",
    "paused",
}


def now():
    return int(time.time())


def valid(key, value):
    return key in VALUES and type(value) is type(VALUES[key][0]) and value in VALUES[key]


def write_json(path, obj, group=None):
    blob = json.dumps(obj, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    if len(blob) > 30000:
        raise ValueError("Oversized status")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".new-")
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(blob + "\n")
            stream.flush()
            if group is not None:
                os.fchown(stream.fileno(), 0, group)
                os.fchmod(stream.fileno(), 0o640)
            else:
                os.fsync(stream.fileno())
        os.replace(tmp, path)
        if group is None:
            directory = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        Path(tmp).unlink(missing_ok=True)


def due_at(state):
    cfg = state["settings"]
    if not cfg["enabled"]:
        return 0
    anchor = max(state.get("finished", 0), state.get("deferred", 0))
    return anchor + cfg["hours"] * 3600 if anchor else 1


def retry_delay(reason, fails):
    if reason in WAIT:
        return 120 if reason != "nas" else 600
    return min(3600, 900 * (2 ** min(max(0, fails - 1), 2)))


def initial(last=None):
    return {
        "settings": DEFAULTS.copy(),
        "finished": last["end"] if last else 0,
        "deferred": 0,
        "last": last,
        "recent": [last] if last else [],
        "count": int(bool(last)),
        "stored": 0,
        "measured": 0,
        "checked": last.get("checked", 0) if last else 0,
        "failures": 0,
        "reason": "",
        "retry": 0,
        "attempt": 0,
        "inflight": False,
        "warning": "",
        "manual": False,
    }


# Only these fields cross into the group-readable status file.
PUBLIC_FIELDS = frozenset(initial())
SNAPSHOT_METRICS = ("start", "end", "size", "added", "files", "changed", "new", "unchanged", "samples")


def metric(value):
    return type(value) is int and 0 <= value <= 2**53 - 1


def snapshot_view(record):
    if (
        type(record) is not dict
        or type(record.get("id")) is not str
        or not re.fullmatch("[a-f0-9]{64}", record["id"])
    ):
        raise ValueError("Invalid snapshot ID")
    out = {"id": record["id"]}
    for key in SNAPSHOT_METRICS:
        value = record.get(key, 0)
        if not metric(value):
            raise ValueError("Invalid snapshot metric")
        out[key] = value
    if not (0 < out["start"] <= out["end"] and out["size"] and out["files"]):
        raise ValueError("Incomplete snapshot metrics")
    return out


def verified_result(result):
    # Never turn an incomplete worker message into a successful run.
    try:
        latest = snapshot_view(result.get("last"))
        count = result.get("count")
        recent = result.get("recent")
        if not (
            latest["samples"]
            and metric(count)
            and type(recent) is list
            and 1 <= len(recent) <= min(count, 10)
        ):
            return False
        history = [snapshot_view(row) for row in recent]
        if not any(row["id"] == latest["id"] for row in history):
            return False
        result.update(last=latest, recent=history)
        return all(metric(result.get(key, 0)) for key in ("stored", "checked"))
    except (ValueError, TypeError):
        return False


class Controller:
    def __init__(self, profile):
        self.profile = profile
        if STATE.exists():
            self.s = json.loads(STATE.read_text())
        else:
            self.s = initial()
        identity = [profile.uid, profile.host, profile.repository_id]
        if self.s.get("identity", identity) != identity:
            raise ValueError("Local history belongs to a different profile")
        self.s["identity"] = identity
        if set(self.s["settings"]) != set(VALUES) or not all(
            valid(k, v) for k, v in self.s["settings"].items()
        ):
            raise ValueError("Invalid settings in protected state")
        if self.s.get("inflight"):
            self.s.update(inflight=False, reason="interrupted", retry=now() + 120)
        self.busy = False
        self.phase = ""
        self.mobile_paused = False
        self.via = ""
        self.progress = {}
        self.child = self.task = None
        self.cancel_reason = ""
        self.persistence_error = False
        self.wake = asyncio.Event()
        self.quit = asyncio.Event()

    def publish(self, save=False):
        try:
            self._publish(save)
        except (OSError, ValueError):
            # Exit through the normal shutdown path. systemd restarts us from the last atomic write.
            self.persistence_error = True
            self.quit.set()
            self.wake.set()
            raise

    def _publish(self, save):
        if save:
            write_json(STATE, self.s)
        s = self.s
        view = dict(
            {field: s[field] for field in PUBLIC_FIELDS},
            version=1,
            updated=now(),
            next=due_at(s),
            phase=self.phase,
            running=self.busy,
            mobilePaused=self.mobile_paused,
            via=self.via,
            progress=self.progress,
        )
        view["last"] = snapshot_view(s["last"]) if s["last"] else None
        view["recent"] = [snapshot_view(row) for row in s["recent"][:10]]
        view.update(source=self.profile.source, destination=self.profile.destination)
        write_json(STATUS, view, group=self.profile.gid)

    def stop(self, why="cancelled"):
        if not self.busy or self.cancel_reason:
            return
        self.cancel_reason = why
        self.phase = "stopping"
        self.publish()
        if self.child and self.child.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.child.terminate()

    def command(self, req):
        if self.quit.is_set():
            return "busy"
        if type(req) is not dict:
            return "invalid"
        if req == {"op": "status"}:
            return "ok"
        if req == {"op": "start"}:
            if self.busy:
                return "busy"
            self.start(True)
            return "ok"
        if req == {"op": "cancel"}:
            self.stop()
            return "ok"
        if set(req) != {"op", "key", "value"} or req["op"] != "set":
            return "invalid"
        k, v = req["key"], req["value"]
        if type(k) is not str or not valid(k, v):
            return "invalid"
        if self.s["settings"][k] == v:
            return "ok"
        self.s["settings"][k] = v
        if self.busy:
            if (k == "cellular" and not v) or (k == "acOnly" and v):
                self.stop("switching")
            if k == "enabled" and not v and not self.s["manual"]:
                self.stop("paused")
        elif k in ("enabled", "hours", "cellular", "acOnly"):
            self.s.update(retry=0, deferred=0)
            if self.s["reason"] in WAIT | {"paused", "cancelled"}:
                self.s.update(reason="")
        self.publish(save=True)
        self.wake.set()
        return "ok"

    async def client(self, reader, writer):
        try:
            raw = writer.get_extra_info("socket").getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            if struct.unpack("3i", raw)[1] not in (self.profile.uid, 0):
                return
            data = await asyncio.wait_for(reader.readline(), 1.5)
            if len(data) > 240 or not data.endswith(b"\n"):
                return
            result = self.command(json.loads(data))
            writer.write((result + "\n").encode("ascii"))
            await writer.drain()
        except (ValueError, ConnectionError, TimeoutError, UnicodeError):
            pass
        finally:
            writer.close()

    def start(self, manual):
        if self.busy:
            return
        self.busy, self.cancel_reason, self.phase = True, "", "preparing"
        self.progress, self.via, self.mobile_paused = {}, "", False
        self.s.update(inflight=True, reason="", retry=0, attempt=now(), manual=manual)
        self.publish(save=True)
        self.task = asyncio.create_task(self.execute(dict(self.s["settings"])))

    def record(self, event):
        if event.get("phase") in PHASES and (
            not self.cancel_reason or event["phase"] in ("reconnecting", "cleaning")
        ):
            self.phase = event["phase"]
        if "via" in event:
            self.via = event["via"] if event["via"] in ("wifi", "lan", "mobile", "mixed") else ""
        if "mobilePaused" in event:
            self.mobile_paused = event["mobilePaused"] is True
        for k in PROGRESS:
            n = event.get(k)
            if metric(n):
                self.progress[k] = min(100, n) if k == "percent" else n
        self.publish()

    async def execute(self, cfg):
        result, reason = None, "interrupted"
        try:
            args = [
                "/usr/bin/unshare",
                "--mount",
                "--propagation",
                "private",
                "/usr/bin/python3",
                "-I",
                "-B",
                "-u",
                str(LIB / "worker.py"),
                json.dumps(
                    dict(
                        cellular=cfg["cellular"],
                        acOnly=cfg["acOnly"],
                        limit=cfg["limit"],
                        checked=self.s.get("checked", 0),
                    )
                ),
            ]
            self.child = await asyncio.create_subprocess_exec(
                *args, stdout=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.DEVNULL, limit=32768
            )
            if self.cancel_reason:
                self.child.terminate()
            async with asyncio.timeout(6 * 3600):
                async for line in self.child.stdout:
                    update = json.loads(line)
                    if type(update) is not dict or result is not None:
                        raise ValueError("Unexpected worker stream")
                    if update.get("final") is True:
                        result = update
                    else:
                        self.record(update)
                rc = await self.child.wait()
            if result and rc == 0:
                reason = result.get("reason", "unknown")
                if type(reason) is not str or (reason and reason not in REASONS):
                    reason = "unknown"
            elif not self.cancel_reason:
                print("Vault worker ended without a result, exit", rc)
        except TimeoutError:
            reason = "timeout"
        except Exception as exc:
            print("Vault worker error", type(exc).__name__)
        finally:
            if self.child and self.child.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    self.child.terminate()
                try:
                    await asyncio.wait_for(self.child.wait(), 55)
                except TimeoutError:
                    self.child.kill()
                    await self.child.wait()
            self.child = None
            if not result or (RUN / "mobile.json").exists() or (DATA / "staging").exists():
                try:
                    recovery = await asyncio.create_subprocess_exec(
                        "/usr/bin/python3",
                        "-I",
                        "-B",
                        str(LIB / "worker.py"),
                        "recover",
                        stdout=asyncio.subprocess.DEVNULL,
                    )
                    if await recovery.wait():
                        self.s["warning"] = "reconnect" if (RUN / "mobile.json").exists() else "cleanup"
                except OSError:
                    self.s["warning"] = "cleanup"
            if self.cancel_reason and reason and reason not in ("cleanup", "reconnect"):
                reason = self.cancel_reason
            self.finish(reason, result or {})

    def finish(self, reason, result):
        s = self.s
        if result.get("warning") not in (None, "", "stats", "cleanup", "reconnect"):
            result["warning"] = "unknown"
        if not reason and not verified_result(result):
            reason = "incomplete"
        if not reason:
            record = result["last"]
            checked_samples = {
                entry["id"]: entry["samples"] for entry in s["recent"] if entry.get("samples")
            }
            for entry in result["recent"]:
                if not entry.get("samples") and entry["id"] in checked_samples:
                    entry["samples"] = checked_samples[entry["id"]]
            s.update(
                last=record,
                finished=record["end"],
                deferred=0,
                reason="",
                retry=0,
                failures=0,
                warning=result.get("warning", ""),
                count=result["count"],
                recent=result["recent"][:10],
            )
            if result.get("stored", 0) > 0:
                s.update(stored=result["stored"], measured=now())
            if result.get("checked"):
                s["checked"] = result["checked"]
        elif reason in ("paused", "cancelled"):
            s.update(reason=reason, retry=0)
            if reason == "cancelled" and due_at(s) <= now():
                s["deferred"] = now()
        else:
            if reason not in WAIT:
                s["failures"] = min(10, s["failures"] + 1)
            s.update(reason=reason, retry=now() + retry_delay(reason, s["failures"]))
        if result.get("warning"):
            s["warning"] = result["warning"]
        if (RUN / "mobile.json").exists():
            s["warning"] = "reconnect"
        self.busy, self.phase, self.progress, self.via = False, "", {}, ""
        self.mobile_paused = False
        s.update(inflight=False)
        print(
            "Vault",
            "manual" if s["manual"] else "scheduled",
            reason or "verified",
            s["last"]["id"][:8] if s["last"] else "no-snapshot",
        )
        self.publish(save=True)
        self.wake.set()

    def shutdown(self):
        self.quit.set()
        self.wake.set()
        self.stop("interrupted")

    async def serve(self):
        RUN.mkdir(mode=0o750, exist_ok=True)
        os.chown(RUN, 0, self.profile.gid)
        os.chmod(RUN, 0o750)
        SOCK.unlink(missing_ok=True)
        server = await asyncio.start_unix_server(self.client, path=SOCK, limit=256, backlog=8)
        os.chown(SOCK, 0, self.profile.gid)
        os.chmod(SOCK, 0o660)
        self.publish(save=True)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, self.shutdown)
        async with server:
            while not self.quit.is_set():
                self.wake.clear()
                due = due_at(self.s)
                attempt = max(due, self.s["retry"])
                if not self.busy and due and attempt <= now():
                    self.start(False)
                # Re-evaluate wall time after suspend or a clock change. No wake alarm.
                wait = max(1, min(45, attempt - now())) if due and not self.busy else None
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.wake.wait(), wait)
        if self.task:
            await self.task
        STATUS.unlink(missing_ok=True)
        if self.persistence_error:
            raise RuntimeError("Could not persist backup state")


if __name__ == "__main__":
    os.umask(0o077)
    if os.geteuid() != 0:
        raise SystemExit("Install as the local Vault system service.")
    asyncio.run(Controller(load()).serve())
