pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Shapes
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model

Column {
    id: root
    property var dataModel: null
    property bool panelVisible: false
    property bool pending: false
    property bool problem: false
    property int page: 0
    property int cursor: -1
    property int expanded: -1
    property bool confirming: false
    property double now: Date.now() / 1000
    readonly property bool ready: !!dataModel
    readonly property var d: dataModel || ({settings:{}, last:{}, recent:[], progress:{}})
    readonly property var cfg: d.settings
    readonly property var last: d.last
    readonly property var p: d.progress
    readonly property bool activeRun: !!d.running
    readonly property bool trouble: !ready || !!d.failed || !!d.warning || problem
    readonly property bool live: d.phase === "uploading" && p.total > 0
    readonly property bool canStop: activeRun && ["stopping","reconnecting","cleaning","measuring"].indexOf(d.phase)<0
    readonly property bool stopped: ready && !activeRun && !cfg.enabled
    readonly property color ink: Commons.Color.popups.text
    readonly property color paper: Commons.Color.popups.background
    readonly property color accent: Commons.Color.accent
    readonly property color quiet: mix(ink,paper,0.69)
    readonly property color hair: mix(ink,paper,0.14)
    readonly property color tint: mix(ink,paper,0.045)
    readonly property color highlight: mix(accent,paper,0.11)
    readonly property color critical: mix(Commons.Color.urgent,ink,0.78)
    readonly property color tone: trouble ? critical : stopped ? quiet :
                     (d.waiting || d.over) ? mix(Commons.Color.warning,ink,0.62) : accent
    readonly property color buttonInk: luminance(accent)>0.48 ? "#121413" : "#ffffff"
    readonly property int rounding: Math.max(Style.space(4), Math.min(Style.cornerRadius,Style.space(10)))
    readonly property string headline: tr.t("status."+Model.stateKey(dataModel))
    readonly property int rowCount: !ready ? 2 : page===0 ? 4 : page===1 ? d.recent.length : 4
    signal request(string op, string key, var value)
    signal guideRequested()
    signal setupRequested()
    signal reveal(real top, real bottom)

    function revealCursor() {
        if (!panelVisible || cursor < 0) return
        var row
        if (!ready) row = cursor===0 ? setupButton : retryButton
        else if (page===0) row = [automaticRow, intervalRow, mobileRow, backupButton][cursor]
        else if (page===1) row = historyRows.itemAt(cursor)
        else row = [powerRow, uploadRow, thresholdRow, guideButton][cursor]
        if (row && row.visible) {
            var y = row.mapToItem(root, 0, 0).y
            reveal(y, y + row.height)
        }
    }
    onCursorChanged: Qt.callLater(revealCursor)
    onExpandedChanged: Qt.callLater(revealCursor)
    onReadyChanged: { if (!ready) reset() }
    spacing: Style.space(14)

    Commons.Translations { id: tr; directory: Qt.resolvedUrl("i18n") }
    Timer {
        running: root.panelVisible
        interval: root.activeRun ? 1000 : 30000
        repeat: true
        onTriggered: root.now = Date.now()/1000
    }
    Timer { id: confirmTimeout; interval: 4500; onTriggered: root.confirming = false }
    onActiveRunChanged: confirming = false
    onPageChanged: { cursor = -1; expanded = -1; confirming = false }
    function reset() {
        page=0
        cursor=-1
        expanded=-1
        confirming=false
        now=Date.now()/1000
    }
    function mix(a,b,weight) {
        return Qt.rgba(a.r*weight+b.r*(1-weight),a.g*weight+b.g*(1-weight),a.b*weight+b.b*(1-weight),1)
    }
    function luminance(c) { return c.r*0.2126 + c.g*0.7152 + c.b*0.0722 }
    function num(n,dec) { return Commons.I18n.formatNumber(n,dec===undefined?0:dec) }
    function count(n) {
        var digits = num(n)
        var groups = []
        for (var i = digits.length; i > 0; i -= 3) groups.unshift(digits.slice(Math.max(0, i-3), i))
        return groups.join(" ")
    }
    function bytes(n) {
        if (typeof n!=="number" || n<0) return "—"
        var units=["B","KiB","MiB","GiB","TiB"]
        var unit=0
        while (n>=1024 && unit<units.length-1) { n/=1024; unit++ }
        return num(n,unit===0 || n>=100 ? 0 : unit>=3 ? 2 : 1)+" "+units[unit]
    }
    function when(t,seconds) {
        if (!t) return "—"
        var locale=Qt.locale(Commons.I18n.formatLocale)
        var date=new Date(t*1000)
        var time=date.toLocaleTimeString(locale,seconds ? "HH:mm:ss" : "HH:mm")
        var day=date.toLocaleDateString(locale,tr.t("date"))
        return tr.t("moment").arg(day).arg(time)
    }
    function duration(sec) {
        var n=Math.max(0,Math.floor(sec||0))
        if(n>=3600) return tr.t("duration.h").arg(num(Math.floor(n/3600))).arg(num(Math.floor(n%3600/60)))
        if(n>=60) return tr.t("duration.m").arg(num(Math.floor(n/60))).arg(num(n%60))
        return tr.t("duration.s").arg(num(n))
    }
    function files(n) { return tr.tn("files",n).arg(count(n)) }
    function issue() {
        if (!ready) return tr.t("issue.unavailable")
        if (problem) return tr.t("issue.command")
        if (d.warning) return tr.t("issue."+d.warning)
        if (d.reason && d.reason!=="paused") return tr.t("issue."+d.reason)
        if (d.over) return tr.t("issue.over").arg(num(cfg.alert))
        return ""
    }
    function nextText() {
        if (!cfg.enabled) return tr.t("manualOnly")
        if (activeRun) return tr.tn("after",cfg.hours).arg(num(cfg.hours))
        var t=Math.max(d.retry || 0, d.next || 0)
        if (t<=now) return tr.t("due")
        return tr.t(d.retry && d.retry>=d.next ? "retry":"next").arg(when(t))
    }
    function choose(k,v) {
        if (ready && !pending && cfg[k]!==v) request("set",k,v)
    }
    function action() {
        if (!ready || pending) return
        if (!activeRun) { request("start","",null); return }
        if (!canStop) return
        if (!confirming) { confirming=true; confirmTimeout.restart(); return }
        confirming=false
        request("cancel","",null)
    }
    function step(k,delta) {
        var values=Model.options[k]
        var i=values.indexOf(cfg[k])
        choose(k,values[(i+delta+values.length)%values.length])
    }
    function moveCursor(dx,dy) {
        if (dy!==0) {
            cursor=Math.max(-1, Math.min(rowCount-1, cursor+dy))
            return
        }
        if (!ready) return
        if (page===0 && cursor===1) step("hours",dx)
        else if(page===2 && (cursor===1 || cursor===2)) step(cursor===1?"limit":"alert",dx)
        else { page=(page+3+dx)%3; cursor=-1 }
    }
    function activate() {
        if (cursor<0 || cursor>=rowCount || pending) return
        if (!ready) {
            if (cursor===0) setupRequested()
            else request("status","",null)
            return
        }
        if (page===0) {
            if (cursor===0) choose("enabled",!cfg.enabled)
            if (cursor===1) step("hours",1)
            if (cursor===2) choose("cellular",!cfg.cellular)
            if (cursor===3) action()
        } else if (page===1) {
            expanded=expanded===cursor ? -1 : cursor
        } else {
            if (cursor===0) choose("acOnly",!cfg.acOnly)
            if (cursor===1) step("limit",1)
            if (cursor===2) step("alert",1)
            if (cursor===3) guideRequested()
        }
    }
    function shortcut(s) {
        if (!ready) return
        if (["1","2","3"].indexOf(s)>=0) page=Number(s)-1
        else if (s.toLowerCase()==="b" && !activeRun && ready) { page=0; action() }
    }
    function goBack() {
        if(confirming) { confirming=false; return true }
        if(expanded>=0) { expanded=-1; return true }
        return false
    }

    component Label: Text {
        textFormat: Text.PlainText
        font.family: Style.font.family
        font.pixelSize: Style.font.body
        renderType: Text.NativeRendering
        color: root.ink
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
    }
    component Fine: Label {
        font.pixelSize: Style.font.bodySmall
        color: root.quiet
    }
    component PageRule: Rectangle { width: parent.width; height: 1; color: root.hair }
    component Press: Rectangle {
        id: press
        property string label: ""
        property bool chosen: false
        property bool prominent: false
        property bool danger: false
        property bool outlined: false
        property bool small: false
        property bool focusedRow: false
        property color fill: "transparent"
        property color actionColor: danger ? root.critical : root.accent
        signal activated()
        implicitHeight: Style.space(small ? 30 : 38)
        radius: root.rounding
        color: prominent ? (mouse.pressed ? root.mix(actionColor,root.ink,0.7) : mouse.containsMouse ? root.mix(actionColor,root.ink,0.86) : actionColor)
             : mouse.pressed ? root.mix(actionColor,root.paper,0.24)
             : chosen ? root.highlight : mouse.containsMouse ? root.tint : fill
        border.width: focusedRow || outlined ? 1 : 0
        border.color: focusedRow ? root.accent : danger ? root.mix(actionColor,root.paper,0.4) : root.hair
        opacity: enabled ? 1 : 0.56
        scale: mouse.pressed ? 0.975 : 1
        Behavior on scale { NumberAnimation { duration: Style.duration(120); easing.type: Easing.OutCubic } }
        Behavior on color { ColorAnimation { duration: Style.duration(110) } }
        Accessible.name: label
        Accessible.role: Accessible.Button
        Accessible.onPressAction: if (enabled) activated()
        Label {
            anchors.centerIn: parent
            width: Math.max(1,parent.width-Style.space(5))
            horizontalAlignment: Text.AlignHCenter
            color: press.prominent ? root.buttonInk : press.chosen || press.danger ? press.actionColor : root.ink
            font.pixelSize: press.small ? Style.font.bodySmall : Style.font.subtitle
            font.bold: press.chosen || press.prominent || press.danger
            fontSizeMode: Text.HorizontalFit
            minimumPixelSize: Math.max(9,Style.font.caption-1)
            text: press.label
        }
        MouseArea {
            id: mouse
            anchors.fill: parent
            cursorShape: Qt.PointingHandCursor
            hoverEnabled: true
            onClicked: press.activated()
        }
    }

    component SwitchRow: Rectangle {
        id: sw
        required property string option
        required property string title
        required property string hint
        required property int position
        width: parent.width
        implicitHeight: Math.max(swText.implicitHeight,knob.implicitHeight)+Style.space(6)
        radius: root.rounding
        color: swMouse.containsMouse ? root.tint : "transparent"
        border.color: root.accent
        border.width: root.cursor===position ? 1 : 0
        Accessible.role: Accessible.CheckBox
        Accessible.name: title
        Accessible.description: hint
        Accessible.checked: !!root.cfg[option]
        Accessible.onPressAction: root.choose(option,!root.cfg[option])
        Column {
            id: swText
            width: Math.max(1,parent.width-knob.width-Style.space(10))
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.space(3)
            Label { width: parent.width; text: sw.title; font.bold: true; font.pixelSize: Style.font.body }
            Fine {
                width: parent.width
                text: sw.hint
                wrapMode: Text.Wrap
                elide: Text.ElideNone
            }
        }
        ToggleSwitch {
            id: knob
            anchors.verticalCenter: parent.verticalCenter
            anchors.right: parent.right
            checked: !!root.cfg[sw.option]
            trackHeight: Style.space(20)
            trackWidth: Style.space(36)
            rounded: true
            interactive: false
            busy: root.pending
            foreground: checked ? root.accent : root.quiet
            accent: root.accent
        }
        MouseArea {
            id: swMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: root.choose(sw.option,!root.cfg[sw.option])
        }
    }

    component Choices: Rectangle {
        id: choice
        required property string option
        required property int position
        readonly property var values: Model.options[option]
        width: parent.width
        implicitHeight: Style.space(34)
        color: root.tint
        radius: root.rounding
        border.width: root.cursor===position ? 1 : 0
        border.color: root.accent
        function optionText(v) {
            if (option==="hours") return tr.t("period."+v)
            if (v===0) return tr.t(option==="limit" ? "unlimited" : "off")
            return root.num(option==="limit" ? v/1024 : v)
        }
        Row {
            anchors.fill: parent
            anchors.margins: Style.space(2)
            spacing: Style.space(2)
            Repeater {
                model: choice.values
                delegate: Press {
                    required property int modelData
                    width: (parent.width-parent.spacing*(choice.values.length-1))/choice.values.length
                    height: parent.height
                    chosen: root.cfg[choice.option]===modelData
                    small: true
                    label: choice.optionText(modelData)
                    onActivated: root.choose(choice.option,modelData)
                }
            }
        }
    }

    // The header remains visible across all three pages.
    Row {
        width: parent.width
        spacing: Style.space(13)
        Item {
            id: seal
            width: Style.space(50)
            height: width
            Rectangle { anchors.fill: parent; radius: width/2; color: root.mix(root.tone,root.paper,0.09) }
            Shape {
                anchors.fill: parent
                visible: root.activeRun
                ShapePath {
                    strokeColor: root.tone
                    strokeWidth: Style.space(3)
                    fillColor: "transparent"
                    capStyle: ShapePath.RoundCap
                    PathAngleArc {
                        centerX: seal.width/2; centerY: seal.height/2
                        radiusX: seal.width/2-Style.space(2)
                        radiusY: radiusX
                        startAngle: -90
                        sweepAngle: root.live ? Math.max(4,root.p.percent*3.6) : root.p.percent===100 ? 360 : 74
                        Behavior on sweepAngle { NumberAnimation { duration: Style.duration(170); easing.type: Easing.OutCubic } }
                    }
                }
            }
            Label {
                anchors.centerIn: parent
                color: root.tone
                text: root.live ? root.num(root.p.percent)+"%" : Model.glyph(root.dataModel)
                font.pixelSize: root.live ? Style.font.title : Style.font.display
                font.bold: root.live
            }
        }
        Column {
            width: Math.max(1,parent.width-seal.width-parent.spacing)
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.space(4)
            Row {
                id: route
                width: parent.width
                spacing: Style.space(6)
                readonly property bool configured: !!root.d.source && !!root.d.destination
                readonly property real room: Math.max(1, width - lock.implicitWidth
                    - (configured ? arrow.implicitWidth + spacing*3 : spacing))
                Label {
                    id: lock
                    text: "󰍁"
                    color: root.quiet
                    font.pixelSize: Style.font.body
                }
                Fine {
                    id: computer
                    objectName: "endpoint"
                    width: Math.min(implicitWidth,route.room - Math.min(route.room/2, target.implicitWidth))
                    font.bold: true
                    text: route.configured ? root.d.source : tr.t("name")
                }
                Fine {
                    id: arrow
                    visible: route.configured
                    text: Commons.I18n.rightToLeft ? "←" : "→"
                }
                Fine {
                    id: target
                    objectName: "endpoint"
                    width: Math.max(1,Math.min(implicitWidth, route.room - computer.width))
                    visible: route.configured
                    font.bold: true
                    text: root.d.destination || ""
                }
            }
            Label {
                width: parent.width
                font.pixelSize: Style.fontPx(1.5)
                font.bold: true
                color: root.trouble ? root.critical : root.ink
                fontSizeMode: Text.HorizontalFit
                minimumPixelSize: Style.font.body
                text: root.headline
            }
        }
    }

    Column {
        visible: root.activeRun
        width: parent.width
        spacing: Style.space(6)
        Rectangle {
            width: parent.width
            height: Style.space(6)
            radius: height/2
            color: root.hair
            visible: root.live || root.p.percent===100
            Accessible.role: Accessible.ProgressBar
            Accessible.name: root.headline + " " + root.num(root.p.percent||0) + "%"
            Rectangle {
                height: parent.height
                radius: height/2
                color: root.accent
                width: Math.min(parent.width,Math.max(0, parent.width * (root.p.percent||0) / 100))
                Behavior on width { NumberAnimation { duration: Style.duration(180); easing.type: Easing.OutCubic } }
            }
        }
        Row {
            width: parent.width
            Label {
                width: parent.width*0.65
                text: root.live ? tr.t("progress").arg(root.bytes(root.p.done)).arg(root.bytes(root.p.total)) :
                     root.p.files ? root.files(root.p.files) : tr.t("full")
            }
            Fine {
                width: parent.width*0.35
                horizontalAlignment: Text.AlignRight
                text: root.live && root.p.percent>=5 && root.p.seconds>0 ? tr.t("eta").arg(root.duration(root.p.seconds)) :
                    tr.t("elapsed").arg(root.duration(root.now-root.d.attempt))
            }
        }
        Fine {
            width: parent.width
            wrapMode: Text.Wrap
            elide: Text.ElideNone
            text: {
                var link = root.d.mobilePaused ? tr.t("pausedMobile") : tr.t("via."+(root.d.via||"auto"))
                return root.live && root.p.files>0 ? tr.t("fileLink").arg(root.files(root.p.files)).arg(link) : link
            }
        }
    }
    Rectangle {
        id: notice
        readonly property string msg: root.issue()
        visible: msg!==""
        color: root.mix(root.tone,root.paper,0.075)
        radius: root.rounding
        width: parent.width
        implicitHeight: warningText.implicitHeight+Style.space(18)
        Label {
            id: warningText
            anchors.centerIn: parent
            width: Math.max(1,parent.width-Style.space(20))
            wrapMode: Text.Wrap
            elide: Text.ElideNone
            color: root.trouble ? root.critical : root.ink
            text: notice.msg
            font.pixelSize: Style.font.bodySmall
        }
    }

    Row {
        visible: root.ready
        width: parent.width
        spacing: Style.space(3)
        Repeater {
            model: ["overview","history","settings"]
            delegate: Press {
                required property int index
                required property string modelData
                width: (parent.width-parent.spacing*2)/3
                small: true
                label: tr.t(modelData)
                chosen: root.page===index
                onActivated: root.page=index
            }
        }
    }

    Column {
        width: parent.width
        visible: root.ready && root.page===0
        spacing: Style.space(12)
        Column {
            width: parent.width
            spacing: Style.space(8)
            Row {
                width: parent.width
                Label {
                    width: parent.width - fileCount.width - Style.space(4)
                    font.bold: true
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: Style.font.bodySmall
                    text: root.d.hasBackup ? tr.t("last").arg(root.when(root.last.end)) : tr.t("noBackup")
                }
                Fine {
                    id: fileCount
                    width: Math.min(implicitWidth,parent.width*0.42)
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: Style.font.caption
                    horizontalAlignment: Text.AlignRight
                    text: root.d.hasBackup ? root.files(root.last.files) : ""
                }
            }
            Rectangle {
                width: parent.width
                implicitHeight: Style.space(66)
                color: root.tint
                radius: root.rounding
                Row {
                    anchors.fill: parent
                    Repeater {
                        model: ["size","added","stored"]
                        delegate: Item {
                            required property string modelData
                            required property int index
                            height: parent.height
                            width: parent.width/3
                            Rectangle {
                                visible: index!==0
                                width: 1; height: parent.height*0.52
                                anchors.verticalCenter: parent.verticalCenter
                                color: root.hair
                            }
                            Column {
                                anchors.centerIn: parent
                                width: Math.max(1,parent.width-Style.space(10))
                                spacing: Style.space(5)
                                Fine {
                                    width: parent.width
                                    horizontalAlignment: Text.AlignHCenter
                                    text: tr.t(modelData)
                                    fontSizeMode: Text.HorizontalFit; minimumPixelSize: Style.font.caption
                                }
                                Label {
                                    width: parent.width
                                    horizontalAlignment: Text.AlignHCenter
                                    font.pixelSize: Style.font.title
                                    font.bold: true
                                    fontSizeMode: Text.HorizontalFit; minimumPixelSize: Style.font.bodySmall
                                    color: index===2 && root.d.over ? root.critical : root.ink
                                    text: root.bytes(index===2 ? (root.d.stored||undefined) : root.last[modelData])
                                }
                            }
                        }
                    }
                }
            }
        }
        PageRule {}
        Column {
            width: parent.width
            spacing: Style.space(6)
            SwitchRow {
                id: automaticRow
                option: "enabled"; position: 0
                title: tr.t("automatic")
                hint: root.nextText()
            }
            Choices { id: intervalRow; option: "hours"; position: 1 }
        }
        SwitchRow {
            id: mobileRow
            option: "cellular"; position: 2
            title: tr.t("cellular")
            hint: root.cfg.cellular ? tr.t("cellularOn") : tr.t("cellularOff")
        }
        Press {
            width: parent.width
            id: backupButton
            enabled: !root.pending && (!root.activeRun || root.canStop)
            focusedRow: root.cursor===3
            label: root.activeRun ? (!root.canStop ? root.headline : root.confirming ? tr.t("confirm") : tr.t("stop"))
                                  : tr.t("backup")
            prominent: !root.activeRun || root.confirming
            danger: root.activeRun && root.canStop
            outlined: root.activeRun && !root.confirming
            onActivated: root.action()
        }
    }

    Column {
        width: parent.width
        visible: root.ready && root.page===1
        spacing: Style.space(8)
        Row {
            width: parent.width
            Fine { width: parent.width*0.46; text: tr.tn("snapshots",root.d.count||0).arg(root.count(root.d.count||0)) }
            Fine { width: parent.width*0.26; horizontalAlignment: Text.AlignRight; text: tr.t("shortSize") }
            Fine { width: parent.width*0.28; horizontalAlignment: Text.AlignRight; text: tr.t("shortAdded") }
        }
        PageRule {}
        Repeater {
            id: historyRows
            model: root.page===1 ? root.d.recent : []
            delegate: Rectangle {
                id: snap
                required property var modelData
                required property int index
                readonly property bool opened: root.expanded===index
                Accessible.role: Accessible.Button
                Accessible.name: root.when(modelData.start) + " · " + root.bytes(modelData.size)
                Accessible.description: tr.t("rowDetail").arg(modelData.id).arg(root.files(modelData.files)).arg(root.duration(modelData.end-modelData.start))
                Accessible.onPressAction: { root.cursor=index; root.activate() }
                width: parent.width
                implicitHeight: detail.implicitHeight+Style.space(13)
                color: opened ? root.highlight : snapMouse.containsMouse ? root.tint : "transparent"
                radius: root.rounding
                border.color: root.accent
                border.width: root.cursor===index ? 1 : 0
                Column {
                    id: detail
                    width: parent.width
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: Style.space(7)
                    Row {
                        width: parent.width
                        Label {
                            width: parent.width*0.46
                            text: (snap.opened?"󰅀 ":"󰅂 ")+root.when(snap.modelData.start)
                            color: snap.opened ? root.accent : root.ink
                        }
                        Label { width: parent.width*0.26; fontSizeMode: Text.HorizontalFit; minimumPixelSize: Style.font.caption; horizontalAlignment: Text.AlignRight; text: root.bytes(snap.modelData.size) }
                        Label { width: parent.width*0.28; fontSizeMode: Text.HorizontalFit; minimumPixelSize: Style.font.caption; horizontalAlignment: Text.AlignRight; text: root.bytes(snap.modelData.added) }
                    }
                    Fine {
                        visible: snap.opened
                        width: parent.width-Style.space(16)
                        anchors.horizontalCenter: parent.horizontalCenter
                        wrapMode: Text.Wrap; elide: Text.ElideNone
                        text: tr.t("rowDetail").arg(snap.modelData.id).arg(root.files(snap.modelData.files)).arg(root.duration(snap.modelData.end-snap.modelData.start))
                    }
                    Fine {
                        visible: snap.opened
                        width: parent.width-Style.space(16)
                        anchors.horizontalCenter: parent.horizontalCenter
                        wrapMode: Text.Wrap; elide: Text.ElideNone
                        text: tr.t("delta").arg(root.count(snap.modelData.fresh)).arg(root.count(snap.modelData.changed)).arg(root.count(snap.modelData.unchanged))
                    }
                    Fine {
                        visible: snap.opened && snap.modelData.samples>0
                        width: parent.width-Style.space(16)
                        anchors.horizontalCenter: parent.horizontalCenter
                        color: root.accent
                        wrapMode: Text.Wrap; elide: Text.ElideNone
                        text: tr.tn("tested",snap.modelData.samples).arg(root.count(snap.modelData.samples))
                    }
                }
                MouseArea {
                    id: snapMouse
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: { root.cursor = snap.index; root.activate() }
                }
            }
        }
        PageRule {}
        Fine {
            visible: root.d.count>root.d.recent.length
            text: tr.t("latest10")
        }
        Fine {
            width: parent.width
            visible: !!root.d.checked
            text: tr.t("check").arg(root.when(root.d.checked))
        }
        Fine {
            width: parent.width
            wrapMode: Text.Wrap
            elide: Text.ElideNone
            text: root.d.hasBackup ? tr.t("storedHint") : tr.t("emptyHint")
        }
    }

    Column {
        width: parent.width
        visible: root.ready && root.page===2
        spacing: Style.space(11)
        SwitchRow {
            id: powerRow
            option: "acOnly"; position: 0
            title: tr.t("power")
            hint: root.cfg.acOnly ? tr.t("acOn") : tr.t("acOff")
        }
        PageRule {}
        Label { text: tr.t("bandwidth"); font.bold: true }
        Choices { id: uploadRow; option:"limit"; position:1 }
        Label { text: tr.t("threshold"); font.bold:true }
        Choices { id: thresholdRow; option:"alert"; position:2 }
        Fine {
            width: parent.width; wrapMode: Text.Wrap; elide: Text.ElideNone
            text: tr.t("noticeOnly")
        }
        PageRule {}
        Fine {
            width: parent.width; wrapMode: Text.Wrap; elide: Text.ElideNone
            text: tr.t("scope")
        }
        Press {
            width: parent.width
            id: guideButton
            label: tr.t("guide")
            outlined: true
            focusedRow: root.cursor===3
            onActivated: root.guideRequested()
        }
    }
    Press {
        visible: !root.ready
        width: parent.width
        id: setupButton
        focusedRow: root.cursor===0
        label: tr.t("setup")
        prominent: true
        onActivated: root.setupRequested()
    }
    Press {
        visible: !root.ready
        width: parent.width
        id: retryButton
        focusedRow: root.cursor===1
        label: tr.t("refresh")
        outlined: true
        onActivated: root.request("status","",null)
    }
}
