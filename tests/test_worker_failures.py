"""Run synthetic Restic children and verify fail-closed behavior without root."""

import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import controller as c
import worker as w
from fixtures import profile


class Transfer(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.run_dir = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(w, "PROFILE", profile()))
        stack.enter_context(patch.object(w, "client", return_value=[sys.executable, "-I", "-B", "-c"]))
        self.session = w.Session(c.DEFAULTS, self.run_dir)
        self.session.guard = Mock()

    def call(self, program, **kwargs):
        return self.session.call([program], "transfer", timeout=kwargs.pop("timeout", 4), **kwargs)

    def test_restic_errors(self):
        for rc, diagnostic, expected in (
            (1, "write: no space left on device", "space"),
            (1, "Disk quota exceeded", "space"),
            (1, "Permission denied", "credentials"),
            (12, "", "credentials"),
            (1, "Host key verification failed.", "credentials"),
            (1, "wrong password", "credentials"),
            (1, "already locked by", "busy"),
            (11, "", "busy"),
            (10, "", "config"),
            (3, "", "incomplete"),
            (1, "", "transfer"),
        ):
            with self.subTest(code=rc, diagnostic=diagnostic):
                program = f"import sys; print({diagnostic!r},file=sys.stderr); sys.exit({rc})"
                with self.assertRaisesRegex(w.Problem, expected):
                    self.call(program)

    def test_diagnostics_drain_without_leaks_or_files(self):
        stderr = io.StringIO()
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            with self.assertRaisesRegex(w.Problem, "space"):
                self.call(
                    "import sys; sys.stderr.write('quota exceeded: '+ 'private detail '*150000); sys.exit(1)"
                )
        self.assertEqual(stdout.getvalue() + stderr.getvalue(), "")
        self.assertFalse(list(self.run_dir.iterdir()))

    def test_split_lines_and_unterminated_last_line(self):
        lines = []
        program = r"import os; os.write(1,b'part'); os.write(1,b' one\n\npart two\nlast')"
        self.assertEqual(self.call(program, on_line=lines.append), b"")
        self.assertEqual(lines, [b"part one", b"part two", b"last"])

    def test_bound_response_and_streamed_records(self):
        for callback in (None, lambda line: None):
            for suffix in ("", "\\n"):
                with (
                    self.subTest(stream=bool(callback), suffix=suffix),
                    self.assertRaisesRegex(w.Problem, "transfer"),
                ):
                    self.call(
                        f"import sys; sys.stdout.write('x'*4097+'{suffix}')", cap=4096, on_line=callback
                    )

    def test_deadline_reaps_child(self):
        before = time.monotonic()
        with self.assertRaisesRegex(w.Problem, "timeout"):
            self.call("import time; time.sleep(10)", timeout=0.1)
        self.assertLess(time.monotonic() - before, 4)

    def test_lost_wifi_reaps_child(self):
        pidfile = self.run_dir / "pid"

        def check(*args):
            if pidfile.exists() and pidfile.stat().st_size:
                raise w.Problem("mobile")

        self.session.guard.side_effect = check
        program = f"import os,time; open({str(pidfile)!r},'w').write(str(os.getpid())); print(1,flush=True); time.sleep(8)"
        with self.assertRaisesRegex(w.Problem, "mobile"):
            self.call(program)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(pidfile.read_text()), 0)

    def test_dont_report_100_until_summary(self):
        events = []

        def feed(*args, **kwargs):
            for item in (
                dict(message_type="status", percent_done=1, total_bytes=100, bytes_done=100),
                dict(
                    message_type="summary",
                    snapshot_id="a" * 64,
                    total_bytes_processed=100,
                    total_files_processed=2,
                    data_added_packed=33,
                ),
            ):
                kwargs["on_line"](json.dumps(item).encode())

        with (
            patch.object(self.session, "call", side_effect=feed),
            patch.object(w, "emit", side_effect=lambda **event: events.append(event)),
        ):
            self.assertEqual(self.session.upload(), "a" * 64)
        self.assertEqual(
            [(e["phase"], e.get("percent")) for e in events],
            [("scanning", None), ("uploading", 99), ("verifying", 100)],
        )

    def test_missing_summary_cannot_succeed(self):
        with (
            patch.object(self.session, "call"),
            patch.object(w, "emit"),
            self.assertRaisesRegex(w.Problem, "incomplete"),
        ):
            self.session.upload()

    def test_excluded_directory_descendant_blocks_verification(self):
        def feed(*args, **kw):
            kw["on_line"](json.dumps({"path": str(profile().credentials / "id_ed25519")}).encode())
            self.fail("Excluded credential reached the snapshot")

        with (
            patch.object(self.session, "call", side_effect=feed),
            self.assertRaisesRegex(w.Problem, "integrity"),
        ):
            self.session.verify("1" * 64)

    def test_missing_coverage_stops_before_restore(self):
        with (
            patch.object(self.session, "call") as command,
            self.assertRaisesRegex(w.Problem, "integrity"),
        ):
            self.session.verify("a" * 64)
        self.assertEqual(command.call_count, 1)
        self.assertEqual(command.call_args.args[0][0], "ls")

    def test_profile_rejects_old_repository_format(self):
        reply = json.dumps(dict(id=profile().repository_id, version=1)).encode()
        with (
            patch.object(self.session, "call", return_value=reply),
            patch.object(w, "emit"),
            patch.object(w, "capture") as capture,
        ):
            with self.assertRaisesRegex(w.Problem, "config"):
                self.session.run_backup()
            capture.assert_not_called()


class Cleanup(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        for name, path in (
            ("RUN", self.tmp),
            ("MOBILE", self.tmp / "mobile.json"),
            ("MARKER", self.tmp / "marker"),
            ("META", self.tmp / "notes"),
            ("STAGE", self.tmp / "stage"),
            ("ROOT", self.tmp / "stage/root"),
        ):
            self.stack.enter_context(patch.object(w, name, path))
        self.emit = self.stack.enter_context(patch.object(w, "emit"))
        self.stack.enter_context(contextlib.redirect_stderr(io.StringIO()))

    def test_aborted_job_releases_inhibitor_and_reconnects(self):
        for reason in ("space", "cancelled", "timeout", "restore", "integrity", "transfer"):
            with (
                self.subTest(reason=reason),
                patch.object(w, "permitted", side_effect=[("wifi", "cell-a"), ("wifi", False)]),
                patch.object(w, "nas_online"),
                patch.object(w, "nas_route"),
                patch.object(w, "layout"),
                patch.object(w, "Session") as session,
                patch.object(w.subprocess, "Popen") as launcher,
                patch.object(w, "disconnect", side_effect=lambda d: w.MOBILE.write_text("1")),
                patch.object(w, "reconnect", side_effect=lambda: w.MOBILE.unlink()) as reconnect,
                patch.object(w, "clean_stage", side_effect=lambda: w.MARKER.unlink()) as clean,
            ):
                launcher.return_value.poll.return_value = None

                def fail():
                    w.MARKER.write_text("injected")
                    raise w.Problem(reason)

                session.return_value.run_backup.side_effect = fail
                w.perform(c.DEFAULTS)
                self.assertEqual(self.emit.call_args.kwargs["reason"], reason)
                self.assertEqual(self.emit.call_args.kwargs["warning"], "")
                clean.assert_called_once()
                reconnect.assert_called_once()
                launcher.return_value.stdin.close.assert_called_once()
                launcher.return_value.wait.assert_called_once()
                self.assertFalse(w.MOBILE.exists() or w.MARKER.exists())

    def test_cannot_open_inhibitor(self):
        with (
            patch.object(w, "permitted", return_value=("wifi", False)),
            patch.object(w, "nas_online"),
            patch.object(w, "nas_route"),
            patch.object(w, "layout"),
            patch.object(w, "Session") as session,
            patch.object(w.subprocess, "Popen") as launcher,
        ):
            launcher.return_value.poll.return_value = 1
            w.perform(c.DEFAULTS)
            session.return_value.run_backup.assert_not_called()
            self.assertTrue(self.emit.call_args.kwargs["reason"])

    def test_unrecognized_marker_cannot_remove_files(self):
        w.MARKER.write_text("unrecognized")
        w.STAGE.mkdir()
        keep = w.STAGE / "keep"
        keep.write_text("intact")
        with patch.object(w, "cmd") as call, self.assertRaisesRegex(w.Problem, "cleanup"):
            w.clean_stage()
        call.assert_not_called()
        self.assertEqual(keep.read_text(), "intact")

    def test_resume_runs_both_cleanup_steps(self):
        w.MARKER.touch()
        w.MOBILE.touch()
        with (
            patch.object(w, "reconnect", side_effect=w.Problem("reconnect")),
            patch.object(w, "clean_stage") as clean,
        ):
            self.assertEqual(w.recovery(), 1)
            clean.assert_called_once()

    def test_reject_bad_reconnect_metadata(self):
        w.MOBILE.write_text(
            json.dumps({"device": "--bad", "uuid": "12345678-1234-1234-1234-123456789abc"})
        )
        with patch.object(w, "cmd") as call, self.assertRaisesRegex(w.Problem, "reconnect"):
            w.reconnect()
        call.assert_not_called()

    def test_no_capture_when_offline(self):
        for reason in ("offline", "battery", "power", "mobile", "metered"):
            with (
                self.subTest(reason=reason),
                patch.object(w, "permitted", side_effect=w.Problem(reason)),
                patch.object(w, "Session") as session,
            ):
                w.perform(c.DEFAULTS)
                session.assert_not_called()
                self.assertEqual(self.emit.call_args.kwargs["reason"], reason)


if __name__ == "__main__":
    unittest.main()
