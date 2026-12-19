#!/usr/bin/python3
"""Render only the plugin body, with no connection to the real control socket."""

import json
import os
import pathlib
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "engine"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import controller as c
from fixtures import snapshot

p = pathlib.Path
base = p(__file__).resolve().parents[1]
out = base / "preview"
out.mkdir(exist_ok=True)

s = c.initial(snapshot(c.now() - 21900))
s.update(
    source="Laptop",
    destination="Home NAS",
    version=1,
    updated=c.now(),
    next=c.now() + 21300,
    phase="",
    running=False,
    mobilePaused=False,
    via="",
    progress={},
)
s.update(measured=c.now(), stored=19 * 1024**3 + 92 * 1024**2, count=2)
s["recent"].insert(
    0,
    dict(
        s["last"],
        id="42fe90ab" * 8,
        start=c.now() - 372,
        end=c.now() - 300,
        added=92 * 1024**2,
        new=23,
        changed=53,
        unchanged=339936,
    ),
)
s["last"] = s["recent"][0]
progress = dict(
    percent=62, done=round(48 * 0.62 * 1024**3), total=48 * 1024**3, seconds=69, files=208000
)
samples = [
    ("overview", 0, s),
    (
        "progress",
        0,
        dict(
            s,
            running=True,
            phase="uploading",
            progress=progress,
            via="wifi",
            mobilePaused=True,
            attempt=c.now() - 125,
        ),
    ),
    ("settings", 2, s),
    ("history", 1, s),
    ("waiting", 0, dict(s, reason="mobile", retry=c.now() + 120, next=c.now() - 500)),
    ("error", 0, dict(s, reason="restore", retry=c.now() + 901, next=c.now() - 550)),
    ("empty", 0, dict(s, last=None, recent=[], count=0, checked=0, stored=0, next=1)),
    ("down", 0, None),
]
for lang in [opt for opt in sys.argv[1:] if not opt.startswith("--")] or ["en"]:
    if lang not in ("ja", "en", "zh-CN"):
        raise ValueError("Unsupported preview language")
    with tempfile.TemporaryDirectory() as scratch:
        cfg = p(scratch) / "qs"
        cfg.mkdir()
        for item in p("/usr/share/omarchy/shell").iterdir():
            if item.name != "shell.qml":
                (cfg / item.name).symlink_to(item)
        (cfg / "lang").write_text(lang)
        qml = (
            r"""
import QtQuick
import Quickshell
import qs.Commons
import qs.Commons as Commons
import "@PLUGIN@/Model.js" as Model
ShellRoot {
    id: host
    property var samples: @DATA@
    property var card
    property int i: 0
    property var sent: []
    function exercise() {
        // Only the visual component is instantiated. There is no process or service connection.
        var v=host.card
        v.dataModel=Model.parse(JSON.stringify(host.samples[0][2]))
        v.request.connect(function(op,key,value) { host.sent.push(Model.args(op,key,value).join(" ")) })
        v.reset()
        v.moveCursor(0,1); v.activate()
        v.moveCursor(0,1); v.moveCursor(1,0)
        v.moveCursor(0,1); v.activate()
        v.moveCursor(0,1); v.activate()
        v.shortcut("2")
        v.moveCursor(0,1); v.activate()
        if (v.page!==1 || v.expanded!==0 || !v.goBack()) { console.log("LOADERROR history action"); return }
        v.shortcut("3")
        v.moveCursor(0,1); v.activate()
        v.moveCursor(0,1); v.moveCursor(1,0)
        v.moveCursor(0,1); v.moveCursor(1,0)
        v.shortcut("1")
        v.dataModel=Model.parse(JSON.stringify(host.samples[1][2]))
        v.action()
        if (!v.confirming || !v.goBack() || v.confirming) { console.log("LOADERROR stop confirmation"); return }
        v.action(); v.action()
        var expected=["set enabled false","set hours 12","set cellular true","start","set acOnly true","set limit 1024","set alert 25","cancel"]
        if (JSON.stringify(expected)!==JSON.stringify(host.sent)) console.log("LOADERROR controls",JSON.stringify(host.sent))
        else console.log("Checked panel actions with disconnected controls")
        v.reset()
    }
    FloatingWindow {
        id: win
        visible: true
        implicitWidth: 560
        implicitHeight: 860
        color: Commons.Color.popups.background
        Rectangle {
            id: frame
            width: Style.space(414)
            height: (host.card ? host.card.implicitHeight : 60)+2*Style.spacing.popupPadding+4
            color: Commons.Color.popups.background
            border.color: Commons.Color.popups.border
            border.width: 2
            anchors.centerIn: parent
        }
    }
    Timer {
        interval: 360
        running: true
        repeat: false
        id: begin
        onTriggered: {
            if (!host.card) {
                var component=Qt.createComponent("@PLUGIN@/BackupCard.qml")
                if (component.status!==Component.Ready) { console.log("LOADERROR "+component.errorString()); Qt.quit(); return }
                var pad = Style.spacing.popupPadding+2
                host.card=component.createObject(frame,{ x:pad, y:pad, width:frame.width-2*pad })
                if (!host.card) { console.log("LOADERROR cannot create component"); Qt.quit(); return }
                if (host.samples[0][0]==="overview") host.exercise()
            }
            var row=host.samples[host.i]
            host.card.dataModel=Model.parse(JSON.stringify(row[2]))
            host.card.page=row[1]
            host.card.expanded=0
            grab.start()
        }
    }
    Timer {
        interval: 280
        id: grab
        onTriggered: {
            frame.grabToImage(function(result) {
                var f="@OUT@/"+host.samples[host.i][0]+"-@LANG@.png"
                console.log("render",f,frame.width,frame.height,result.saveToFile(f))
                if (++host.i===host.samples.length) Qt.quit()
                else begin.restart()
            })
        }
    }
}
""".replace("@PLUGIN@", base.as_uri())
            .replace("@OUT@", str(out))
            .replace("@DATA@", json.dumps(samples))
            .replace("@LANG@", lang)
        )
        (cfg / "shell.qml").write_text(qml)
        env = dict(
            os.environ,
            XDG_RUNTIME_DIR=scratch,
            QT_QPA_PLATFORM="offscreen",
            QT_STYLE_OVERRIDE="",
            QT_QPA_PLATFORMTHEME="",
            QT_QUICK_BACKEND="software",
            OMARCHY_LANGUAGE_FILE=str(cfg / "lang"),
        )
        run = subprocess.run(
            ["quickshell", "-p", str(cfg), "--no-color"],
            env=env,
            capture_output=True,
            text=True,
            timeout=18,
        )
        log = run.stdout + run.stderr
        print(
            "\n".join(
                ln
                for ln in log.splitlines()
                if "Backup" in ln or "qml:" in ln or "ERROR" in ln or "WARN file:" in ln
            )[:2700]
        )
        if (
            run.returncode
            or "LOADERROR" in log
            or "render " not in log
            or any(
                k in log
                for k in [
                    "TypeError",
                    "ReferenceError",
                    "Binding loop",
                    "Cannot assign",
                    "Unable to assign",
                ]
            )
        ):
            sys.exit(1)
