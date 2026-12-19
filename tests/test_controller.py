"""Test the controller at the worker, state-file and peer-credential boundaries."""

import asyncio
import contextlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import controller as c
from fixtures import profile, snapshot


class Child:
    """A worker producing actual stream-reader messages and an explicit exit status."""

    def __init__(self, events=(), status=0):
        self.stdout = asyncio.StreamReader()
        for event in events:
            line = event if isinstance(event, bytes) else json.dumps(event).encode()
            self.stdout.feed_data(line + b"\n")
        self.stdout.feed_eof()
        self.returncode = status
        self.terminate = Mock()
        self.kill = Mock()

    async def wait(self):
        return self.returncode


class Controller(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.stack = stack
        self.tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        for key, value in (
            ("RUN", self.tmp),
            ("DATA", self.tmp),
            ("STATUS", self.tmp / "view"),
            ("STATE", self.tmp / "state"),
        ):
            stack.enter_context(patch.object(c, key, value))
        stack.enter_context(patch.object(c.os, "fchown"))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.cfg = profile()
        self.app = c.Controller(self.cfg)
        self.app.publish(save=True)
        self.create = stack.enter_context(
            patch.object(c.asyncio, "create_subprocess_exec", new_callable=AsyncMock)
        )

    def view(self):
        return json.loads(c.STATUS.read_text())

    async def execute(self, *children):
        self.create.side_effect = list(children)
        self.app.start(True)
        first = self.app.task
        self.app.start(True)
        self.assertIs(self.app.task, first)
        await asyncio.wait_for(first, 2)
        self.assertFalse(self.app.busy or self.app.s["inflight"])
        return self.view()

    async def test_complete_run_publishes_only_bounded_data(self):
        event = {
            "phase": "uploading",
            "via": "wifi",
            "mobilePaused": True,
            "done": 12,
            "percent": 50,
            "files": True,
            "fileTotal": 2**54,
            "added": -1,
            "current_file": "/not/public",
        }
        self.app.record(event)
        self.assertEqual(self.view()["progress"], {"done": 12, "percent": 50})
        self.assertTrue(self.view()["mobilePaused"])
        self.assertNotIn("/not/public", c.STATUS.read_text())
        self.app.record({"via": "other", "phase": "shell", "percent": 101})
        self.assertEqual(self.view()["via"], "")
        self.assertEqual(self.view()["progress"]["percent"], 100)
        receipt = dict(snapshot(), private_note="never publish")
        reply = dict(
            final=True,
            last=receipt,
            count=1,
            recent=[receipt],
            stored=500,
            checked=receipt["end"],
            reason="",
        )
        view = await self.execute(Child([event, reply]))
        self.assertEqual(view["last"]["id"], receipt["id"])
        self.assertEqual(view["stored"], 500)
        self.assertEqual(view["next"], receipt["end"] + 6 * 3600)
        self.assertEqual(view["checked"], receipt["end"])
        self.assertNotIn("never publish", c.STATUS.read_text())
        self.assertFalse(view["reason"])
        self.assertEqual(self.create.await_count, 1)
        args = self.create.await_args.args
        self.assertEqual(args[:4], ("/usr/bin/unshare", "--mount", "--propagation", "private"))
        self.assertFalse(json.loads(args[-1])["cellular"])

    async def test_malformed_or_missing_result_recovers(self):
        for events, exit_code in (
            ([], 9),
            ([b"not JSON"], 0),
            ([[]], 0),
            ([{"final": True, "reason": ""}, {}], 0),
        ):
            with self.subTest(events=events):
                view = await self.execute(Child(events, exit_code), Child())
                self.assertEqual(view["reason"], "interrupted")
                self.assertIsNone(view["last"])
                self.assertGreater(view["retry"], c.now())
        self.assertIn("recover", self.create.await_args_list[1].args)

    async def test_nonzero_worker_cannot_claim_success(self):
        reply = dict(final=True, last=snapshot(), count=1, recent=[snapshot()], reason="")
        view = await self.execute(Child([reply], 9), Child())
        self.assertEqual(view["reason"], "interrupted")
        self.assertFalse(view["last"])

    async def test_timeouts_and_recovery_failure(self):
        self.create.side_effect = [TimeoutError, OSError]
        await self.app.execute(c.DEFAULTS)
        self.assertEqual(self.view()["reason"], "timeout")
        self.assertEqual(self.view()["warning"], "cleanup")
        self.assertIn("recover", self.create.await_args.args)

    async def test_interrupted_mobile_recovery_is_visible(self):
        (self.tmp / "mobile.json").touch()
        view = await self.execute(Child([{"final": True, "reason": "transfer"}]), Child(status=1))
        self.assertEqual(view["reason"], "transfer")
        self.assertEqual(view["warning"], "reconnect")

    async def test_invalid_result_never_overwrites_previous_success(self):
        previous = snapshot()
        self.app.finish("", dict(last=previous, count=1, recent=[previous]))
        for bad in ({}, dict(samples=0), dict(files=False), dict(id="bad"), dict(end=10), dict(size=-5)):
            with self.subTest(change=bad):
                record = dict(snapshot(previous["end"] + 100), **bad) if bad else {}
                view = await self.execute(
                    Child([dict(final=True, last=record, recent=[record], count=1, reason="")])
                )
                self.assertEqual(view["reason"], "incomplete")
                self.assertEqual(view["last"]["end"], previous["end"])

    async def test_invalid_reason_and_warning_never_enter_status(self):
        view = await self.execute(Child([{"final": True, "reason": "/private", "warning": "<img>"}]))
        self.assertEqual(view["reason"], "unknown")
        self.assertEqual(view["warning"], "unknown")
        self.assertNotIn("/private", c.STATUS.read_text())

    async def test_cancel_before_child_spawn(self):
        child = Child([{"final": True, "reason": "cancelled"}])
        child.returncode = None

        async def stop():
            child.returncode = 0
            return 0

        child.wait = stop
        self.create.return_value = child
        self.app.start(False)
        self.app.stop()
        self.assertEqual(self.app.phase, "stopping")
        await self.app.task
        child.terminate.assert_called_once()
        self.assertEqual(self.app.s["reason"], "cancelled")
        self.assertGreater(c.due_at(self.app.s), c.now())

    async def test_tightening_network_or_power_policy_stops_worker(self):
        for key, old, new in (
            ("cellular", True, False),
            ("acOnly", False, True),
            ("enabled", True, False),
        ):
            with self.subTest(key=key):
                app = c.Controller(self.cfg)
                app.s["settings"][key] = old
                app.busy = True
                app.child = Child(status=None)
                self.assertEqual(app.command(dict(op="set", key=key, value=new)), "ok")
                self.assertEqual(app.cancel_reason, "paused" if key == "enabled" else "switching")
                app.child.terminate.assert_called_once()
                app.stop()
                app.child.terminate.assert_called_once()
                app.record(dict(phase="uploading"))
                self.assertEqual(app.phase, "stopping")
                app.record(dict(phase="reconnecting"))
                self.assertEqual(app.phase, "reconnecting")

    async def test_protocol_ignores_nonowners_and_bad_frames(self):
        for uid, packet in (
            (self.cfg.uid + 1, b'{"op":"start"}\n'),
            (self.cfg.uid, b"x" * 244 + b"\n"),
            (self.cfg.uid, b'{"op":"status"}'),
            (self.cfg.uid, b"garbage\n"),
            (self.cfg.uid, b"\xff\n"),
        ):
            with self.subTest(uid=uid, packet=packet):
                reader = asyncio.StreamReader()
                reader.feed_data(packet)
                reader.feed_eof()
                writer = Mock()
                writer.get_extra_info.return_value.getsockopt.return_value = struct.pack(
                    "3i", 1234, uid, 456
                )
                await self.app.client(reader, writer)
                writer.close.assert_called_once()
                writer.write.assert_not_called()
                self.create.assert_not_awaited()

    def test_unknown_settings_rejected_and_failure_backoff_capped(self):
        state = self.app.s
        state["settings"]["hours"] = 0
        c.write_json(c.STATE, state)
        with self.assertRaisesRegex(ValueError, "Invalid settings"):
            c.Controller(self.cfg)
        self.assertEqual([c.retry_delay("transfer", n) for n in (1, 2, 3, 10)], [900, 1800, 3600, 3600])
        self.assertEqual(c.retry_delay("nas", 7), 600)

    def test_disk_error_preserves_last_valid_state(self):
        before = c.STATE.read_bytes()
        with patch.object(os, "replace", side_effect=OSError(28, "No space left")):
            with self.assertRaises(OSError):
                self.app.command(dict(op="set", key="hours", value=12))
        self.assertEqual(c.STATE.read_bytes(), before)
        self.assertTrue(self.app.quit.is_set() and self.app.wake.is_set())
        self.assertEqual(self.app.command(dict(op="start")), "busy")
        self.assertFalse(list(self.tmp.glob(".new-*")))
        with self.assertRaisesRegex(ValueError, "Oversized"):
            c.write_json(c.STATE, {"data": "x" * 30001})
        self.assertEqual(c.STATE.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
