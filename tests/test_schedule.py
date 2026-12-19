"""Exercise the real local control loop with a simulated clock and a harmless worker."""

import asyncio
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import controller as c
from fixtures import profile, snapshot

engine = Path(__file__).resolve().parents[1] / "engine"


class Cadence(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        sandbox = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        run = sandbox / "run"
        for k, v in [
            ("RUN", run),
            ("SOCK", run / "control.sock"),
            ("STATUS", run / "status.json"),
            ("STATE", sandbox / "state.json"),
            ("LIB", engine),
        ]:
            self.stack.enter_context(patch.object(c, k, v))
        self.stack.enter_context(patch.object(c.os, "chown"))
        self.stack.enter_context(patch.object(c.os, "fchown"))
        self.clock = 1735689600
        c.write_json(c.STATE, c.initial(snapshot(self.clock)))
        self.stack.enter_context(patch.object(c, "now", lambda: self.clock))
        self.calls = []
        self.outcome = ""
        self.app = c.Controller(profile())
        self.app.execute = self.work
        self.server = asyncio.create_task(self.app.serve())
        for _ in range(40):
            if c.STATUS.exists():
                break
            await asyncio.sleep(0.005)
        if self.server.done():
            await self.server
        self.assertTrue(c.STATUS.exists())

    async def asyncTearDown(self):
        self.app.shutdown()
        await asyncio.wait_for(self.server, timeout=3)

    async def work(self, cfg):
        self.calls.append((self.clock, cfg))
        record = dict(self.app.s["last"], start=self.clock - 5, end=self.clock)
        self.app.finish(self.outcome, dict(last=record, count=len(self.calls) + 1, recent=[record]))

    async def send(self, op, **kw):
        rd, wr = await asyncio.open_unix_connection(str(c.SOCK))
        try:
            wr.write(json.dumps(dict(op=op, **kw)).encode() + b"\n")
            await wr.drain()
            return (await asyncio.wait_for(rd.readline(), 1)).decode().strip()
        finally:
            wr.close()
            await wr.wait_closed()

    async def advance(self, seconds):
        self.clock += seconds
        self.app.wake.set()
        await asyncio.sleep(0.04)

    async def cli(self, *args):
        # Run the unmodified client against this test's temporary socket.
        program = (
            "import sys,runpy,pathlib; "
            "module=runpy.run_path(sys.argv[1]); "
            "module['main'].__globals__['RUN']=pathlib.Path(sys.argv[2]); "
            "sys.argv=['ctl',*sys.argv[3:]]; sys.exit(module['main']())"
        )
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-B",
            "-c",
            program,
            str(engine / "ctl"),
            str(c.RUN),
            *args,
            stdout=asyncio.subprocess.PIPE,
        )
        raw, _ = await asyncio.wait_for(child.communicate(), 5)
        return child.returncode, raw.decode().strip()

    async def test_real_cli_round_trip(self):
        code, raw = await self.cli("status")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(raw)["settings"], c.DEFAULTS)
        self.assertEqual(await self.cli("set", "hours", "12"), (0, "ok"))
        self.assertEqual(await self.cli("set", "cellular", "true"), (0, "ok"))
        self.assertEqual(await self.cli("set", "limit", "2048"), (0, "ok"))
        self.assertEqual(await self.cli("set", "alert", "50"), (0, "ok"))
        self.assertEqual(await self.cli("set", "acOnly", "true"), (0, "ok"))
        self.assertEqual(
            json.loads((await self.cli())[1])["settings"],
            dict(c.DEFAULTS, hours=12, cellular=True, limit=2048, alert=50, acOnly=True),
        )
        self.assertEqual(await self.cli("set", "hours", "2"), (2, "invalid"))
        for args in (
            ("set", "hours", "-1"),
            ("set", "cellular", "1"),
            ("set", "alert", "00300000"),
            ("run", "other"),
        ):
            self.assertEqual((await self.cli(*args))[0], 1)
        self.assertEqual(await self.cli("start"), (0, "ok"))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(await self.cli("cancel"), (0, "ok"))
        self.assertEqual(len(self.calls), 1)

    async def test_recurs_and_coalesces(self):
        await self.advance(21599)
        self.assertEqual(self.calls, [])
        await self.advance(1)
        self.assertEqual(len(self.calls), 1)
        await self.advance(21600)
        self.assertEqual(len(self.calls), 2)
        await self.advance(7 * 86400)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(json.loads(c.STATUS.read_text())["next"], self.clock + 21600)

    async def test_mobile_deferral(self):
        self.outcome = "mobile"
        await self.advance(21600)
        self.assertEqual(self.app.s["reason"], "mobile")
        self.assertFalse(self.calls[-1][1]["cellular"])
        await self.advance(119)
        self.assertEqual(len(self.calls), 1)
        self.outcome = ""
        await self.advance(1)
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(self.app.s["reason"])

    async def test_mobile_opt_in_applies_to_waiting_backup(self):
        self.outcome = "mobile"
        await self.advance(21600)
        self.outcome = ""
        self.assertEqual(await self.send("set", key="cellular", value=True), "ok")
        await self.advance(0)
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(self.calls[-1][1]["cellular"])
        self.assertEqual(await self.send("set", key="cellular", value=False), "ok")
        self.assertFalse(json.loads(c.STATE.read_text())["settings"]["cellular"])

    async def test_disable_change_resume(self):
        self.assertEqual(await self.send("set", key="enabled", value=False), "ok")
        await self.advance(86400)
        self.assertFalse(self.calls)
        self.assertEqual(await self.send("set", key="hours", value=12), "ok")
        self.assertEqual(await self.send("set", key="enabled", value=True), "ok")
        await self.advance(0)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[-1][1]["hours"], 12)
        await self.advance(21601)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(await self.send("set", key="hours", value=6), "ok")
        await self.advance(0)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(c.Controller(profile()).s["settings"], c.DEFAULTS)

    async def test_manual_launch_while_disabled(self):
        self.assertEqual(await self.send("set", key="enabled", value=False), "ok")
        self.assertEqual(await self.send("start"), "ok")
        await self.advance(86400)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(json.loads(c.STATUS.read_text())["next"], 0)
        self.assertEqual(await self.send("set", key="hours", value="0; invalid"), "invalid")
        self.assertEqual(await self.send("set", key="command", value="anything"), "invalid")
        self.assertEqual(await self.send("invalid"), "invalid")
        self.assertEqual(await self.send("status"), "ok")


if __name__ == "__main__":
    unittest.main()
