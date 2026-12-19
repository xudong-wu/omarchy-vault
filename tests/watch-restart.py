"""Run a real Quickshell watcher through cold start, atomic writes and service restarts."""

import os
import subprocess
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        cfg = tmp / "qs"
        cfg.mkdir()
        for module in Path("/usr/share/omarchy/shell").iterdir():
            if module.name != "shell.qml":
                (cfg / module.name).symlink_to(module)
        runtime = tmp / "run"
        runtime.mkdir()
        status = runtime / "omarchy-vault/status.json"
        qml = r"""
import QtQuick
import Quickshell
ShellRoot {
    id: host
    property var object
    function changed() {
        console.log("WATCH-"+(object.text || "absent")+"-END")
        if (object.text==="finish") Qt.quit()
    }
    Component.onCompleted: {
        var component = Qt.createComponent("@COMPONENT@")
        if (component.status!==Component.Ready) { console.log("ERROR",component.errorString()); Qt.quit(); return }
        object=component.createObject(host, {path:"@STATUS@"})
        object.textChanged.connect(changed)
        Qt.callLater(changed)
    }
    Timer { interval: 20000; running: true; onTriggered: Qt.quit() }
}
""".replace("@COMPONENT@", (BASE / "StatusFile.qml").as_uri()).replace("@STATUS@", str(status))
        (cfg / "shell.qml").write_text(qml)
        log = tmp / "log"
        env = dict(
            os.environ,
            HOME=str(tmp),
            XDG_RUNTIME_DIR=str(tmp),
            XDG_STATE_HOME=str(tmp / ".local/state"),
            XDG_CONFIG_HOME=str(tmp / ".config"),
            XDG_CACHE_HOME=str(tmp / ".cache"),
            QT_QPA_PLATFORM="offscreen",
            QT_STYLE_OVERRIDE="",
            QT_QPA_PLATFORMTHEME="",
            QT_QUICK_BACKEND="software",
        )
        with log.open("wb") as stream:
            proc = subprocess.Popen(
                ["quickshell", "-p", str(cfg), "--no-color"],
                env=env,
                stdout=stream,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
            )

            def wait(value, occurrence=1):
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    text = log.read_text(errors="replace")
                    if text.count("WATCH-" + value + "-END") >= occurrence:
                        return
                    if proc.poll() is not None:
                        break
                    time.sleep(0.04)
                raise AssertionError("Missing " + value + "\n" + text[-2500:])

            def write(value):
                temp = status.with_name("next")
                temp.write_text(value)
                temp.replace(status)
                wait(value)

            try:
                wait("absent")
                status.parent.mkdir()
                time.sleep(0.2)
                write("first")
                write("second")
                status.unlink()
                status.parent.rmdir()
                wait("absent", 2)
                time.sleep(0.25)
                status.parent.mkdir()
                time.sleep(0.25)
                write("restarted")
                write("updated")
                status.unlink()
                wait("absent", 3)
                write("finish")
                if proc.wait(timeout=4):
                    raise AssertionError(log.read_text()[-1600:])
                text = log.read_text()
                if any(
                    word in text
                    for word in (
                        "ReferenceError",
                        "TypeError",
                        "Binding loop",
                        "Unable to assign",
                        "Cannot assign",
                    )
                ):
                    raise AssertionError(text[-2000:])
                print(
                    "Live Quickshell file watcher passed cold start, atomic replacement, directory recreation and reattachment."
                )
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=4)


if __name__ == "__main__":
    main()
