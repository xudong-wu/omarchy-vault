#!/usr/bin/python3
"""Render only the plugin body, with no connection to the real control socket."""

import argparse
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

args = argparse.ArgumentParser(description=__doc__)
args.add_argument("--theme", choices=["flexoki-light", "tokyo-night"], default="flexoki-light")
args.add_argument("--compact", action="store_true")
args.add_argument("languages", nargs="*")
options = args.parse_args()
p = pathlib.Path
base = p(__file__).resolve().parents[1]
out = base / "preview"
out.mkdir(exist_ok=True)

# Use a fixed clock and UTC so published screenshots never expose the user's actual timeline.
DEMO_TIME = 1735819200
s = c.initial(snapshot(DEMO_TIME - 21900))
s.update(
    source="Laptop",
    destination="Home NAS",
    version=1,
    updated=DEMO_TIME,
    next=DEMO_TIME + 21300,
    phase="",
    running=False,
    mobilePaused=False,
    via="",
    progress={},
)
s.update(measured=DEMO_TIME, stored=19 * 1024**3 + 92 * 1024**2, count=2)
s["recent"].insert(
    0,
    dict(
        s["last"],
        id="42fe90ab" * 8,
        start=DEMO_TIME - 372,
        end=DEMO_TIME - 300,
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
            attempt=DEMO_TIME - 125,
        ),
    ),
    ("settings", 2, s),
    ("history", 1, s),
    ("waiting", 0, dict(s, reason="mobile", retry=DEMO_TIME + 120, next=DEMO_TIME - 500)),
    ("error", 0, dict(s, reason="restore", retry=DEMO_TIME + 901, next=DEMO_TIME - 550)),
    ("empty", 0, dict(s, last=None, recent=[], count=0, checked=0, stored=0, next=1)),
    ("down", 0, None),
]
many = [
    dict(
        s["last"],
        id=("%08x" % (n + 17)) * 8,
        start=DEMO_TIME - 21600 * n - 372,
        end=DEMO_TIME - 21600 * n - 300,
    )
    for n in range(10)
]
samples.extend(
    [
        ("history-full", 1, dict(s, recent=many, count=25, last=many[0])),
        (
            "verify",
            0,
            dict(
                s,
                running=True,
                phase="verifying",
                attempt=DEMO_TIME - 230,
                via="wifi",
                progress=dict(progress, percent=100),
            ),
        ),
        (
            "large",
            0,
            dict(
                s,
                source="A rather long laptop",
                destination="Offsite storage volume",
                settings=dict(s["settings"], alert=25),
                stored=3080 * 1024**3,
                last=dict(s["last"], files=12500749, size=11 * 1024**4),
            ),
        ),
        (
            "paused",
            0,
            dict(
                s,
                settings=dict(
                    s["settings"], enabled=False, cellular=True, acOnly=True, limit=5120, alert=100
                ),
            ),
        ),
        ("empty-history", 1, dict(s, last=None, recent=[], count=0, checked=0, stored=0, next=1)),
        ("warning", 0, dict(s, warning="reconnect")),
    ]
)
suffix = ("-dark" if options.theme == "tokyo-night" else "") + ("-compact" if options.compact else "")
for lang in options.languages or ["en"]:
    if lang not in ("ja", "en", "zh-CN"):
        raise ValueError("Unsupported preview language")
    with tempfile.TemporaryDirectory() as scratch:
        theme = p(scratch) / ".local/state/omarchy/current/theme"
        theme.parent.mkdir(parents=True)
        palette = p("/usr/share/omarchy/themes") / options.theme
        if not (palette / "colors.toml").exists():
            raise SystemExit("Missing theme " + options.theme)
        theme.symlink_to(palette)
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
    function inspect(item) {
        if (!item.visible) return
        // Device labels may elide independently, including when the panel is narrow.
        if (item.truncated === true && item.objectName !== "endpoint")
            console.log("LOADERROR clipped",host.samples[host.i][0],item.text,item.width)
        for (var n=0;n<item.children.length;n++) inspect(item.children[n])
    }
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
        v.pending=true
        v.action(); v.choose("hours",24)
        if (host.sent.length!==expected.length) console.log("LOADERROR pending command repeated")
        v.pending=false
        v.dataModel=null
        var setup=0
        v.setupRequested.connect(function(){setup++})
        v.moveCursor(0,1); v.activate(); v.moveCursor(0,1); v.activate()
        if (setup!==1 || host.sent.pop()!=="status") console.log("LOADERROR setup keyboard navigation")
        v.dataModel=Model.parse(JSON.stringify(host.samples[8][2]))
        v.shortcut("2")
        for (var step=0;step<14;step++) v.moveCursor(0,1)
        if (v.cursor!==9) console.log("LOADERROR history movement")
        v.activate()
        if (v.expanded!==9 || !v.goBack()) console.log("LOADERROR last history row")
        v.shortcut("1"); v.moveCursor(0,1); v.moveCursor(0,1); v.moveCursor(-1,0)
        if (host.sent.pop()!=="set hours 3") console.log("LOADERROR backwards interval")
        console.log("Checked panel actions with disconnected controls")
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
            width: Style.space(@WIDTH@)
            height: (host.card ? host.card.implicitHeight : 60)+2*Style.spacing.popupPadding+4
            color: Commons.Color.popups.background
            border.color: Commons.Color.popups.border
            border.width: 2
            anchors.centerIn: parent
        }
    }
    Timer {
        interval: 160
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
            host.card.now=@TIME@
            host.card.page=row[1]
            host.card.expanded=row[1]===1?0:-1
            if (row[2] && !host.card.ready) console.log("LOADERROR rejected fixture",row[0])
            if (row[0]==="down" && host.card.ready) console.log("LOADERROR stale status")
            grab.start()
        }
    }
    Timer {
        interval: 260
        id: grab
        onTriggered: {
            if (frame.height < 100 || frame.height > 1000 || !host.card.headline || host.card.headline.indexOf("status.")===0)
                console.log("LOADERROR panel dimensions or translation",frame.height,host.card.headline)
            host.inspect(host.card)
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
            .replace("@LANG@", lang + suffix)
            .replace("@TIME@", str(DEMO_TIME))
            .replace("@WIDTH@", "350" if options.compact else "414")
        )
        (cfg / "shell.qml").write_text(qml)
        env = dict(
            os.environ,
            HOME=scratch,
            TZ="UTC",
            XDG_STATE_HOME=str(p(scratch) / ".local/state"),
            XDG_CONFIG_HOME=str(p(scratch) / ".config"),
            XDG_CACHE_HOME=str(p(scratch) / ".cache"),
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
            timeout=35,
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
            or log.count("render ") != len(samples)
            or "Checked panel actions" not in log
            or any(not (out / (row[0] + "-" + lang + suffix + ".png")).is_file() for row in samples)
            or " false\n" in log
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
