import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model

Panel {
    id: root
    moduleName: "xudong.vault"
    ipcTarget: "xudong.vault"
    manageIpc: false
    readonly property string pluginVersion: "0.2.2"
    implicitWidth: button.implicitWidth
    implicitHeight: button.implicitHeight
    property string statusText: source.text
    readonly property var parsed: Model.parse(statusText)
    property bool unavailable: false
    readonly property var info: unavailable ? null : parsed
    onStatusTextChanged: {
        unavailable = false
        commandError = false
    }
    property bool commandError: false
    property bool checking: false
    readonly property bool showingProgress: !!info && !button.vertical && info.phase === "uploading"
    readonly property color signalColor: showingProgress ? Util.mix(Commons.Color.popups.text, Commons.Color.accent, 0.55)
                     : !info || info.failed || info.warning || info.over ? Commons.Color.urgent
                     : info.running ? Util.mix(root.barForeground, Commons.Color.accent, 0.20)
                     : info.waiting ? Util.mix(root.barForeground, Commons.Color.warning, 0.35) : root.barForeground

    Commons.Translations { id: tr; directory: Qt.resolvedUrl("i18n") }
    StatusFile { id: source; path: "/run/omarchy-vault/status.json" }
    Commons.ShellIpc {
        target: root.ipcTarget
        function show(): void { root.open() }
        function hide(): void { root.close() }
        function open(): void { root.open() }
        function close(): void { root.close() }
        function toggle(): void { root.toggle() }
        function history(): void { root.open(); view.page=1 }
        function settings(): void { root.open(); view.page=2 }
        function status(): string {
            var d=root.info
            return JSON.stringify({version:root.pluginVersion, opened:root.opened, page:view.page, status:Model.stateKey(d),
                       percent:d ? d.progress.percent : 0, updated:d ? d.updated : 0,
                       hours:d ? d.settings.hours : 0, cellular:d ? d.settings.cellular : false,
                       enabled:!!d && d.settings.enabled, snapshot:d && d.hasBackup ? d.last.id : ""})
        }
    }

    function apply(op, key, value) {
        if (action.running) return
        var parts = Model.args(op, key, value)
        if (!parts.length) return
        commandError = false
        if (op === "status") {
            source.reread()
            if (!parsed) return
        } else if (!info) return
        checking = op === "status"
        action.command = ["/usr/local/lib/omarchy-vault/ctl"].concat(parts)
        action.running = true
    }
    onOpenedChanged: {
        if (opened) {
            root.apply("status")
            view.reset()
            Qt.callLater(function() { keys.forceActiveFocus() })
        }
    }
    Process {
        id: action
        onExited: function(code, status) {
            source.reread()
            root.unavailable = code === 3 || (root.checking && code !== 0)
            root.commandError = code !== 0 && !root.unavailable
            root.checking = false
        }
    }
    Rectangle {
        visible: root.showingProgress
        anchors.centerIn: parent
        width: parent.width - Style.space(2)
        height: Math.min(parent.height, Style.space(21))
        radius: Style.space(6)
        color: Util.mix(Commons.Color.popups.background, Commons.Color.accent, 0.10)
    }
    BarIconButton {
        id: button
        bar: root.bar
        anchors.fill: parent
        text: Model.glyph(root.info)
        labelText: root.showingProgress ? Commons.I18n.formatNumber(root.info.progress.percent,0) + "%" : ""
        foreground: root.signalColor
        dimmed: !!root.info && !root.info.running && !root.info.settings.enabled
        tooltipText: Model.tooltip(root.info, tr.t("name"), tr.t("status."+Model.stateKey(root.info)),
                                   root.info && !root.info.running && root.info.settings.enabled ? view.nextText() : "")
        onPressed: function(mouseButton) {
            if (mouseButton === Qt.RightButton) {
                if (!root.opened) root.open()
                if (root.info) view.page = 2
            } else root.toggle()
        }
    }
    KeyboardPanel {
        id: panel
        anchorItem: button
        owner: root
        bar: root.bar
        open: root.opened
        focusTarget: keys
        contentWidth: panel.fittedContentWidth(Style.space(414))
        contentHeight: panel.fittedContentHeight(view.implicitHeight)
        PanelKeyCatcher {
            id: keys
            anchors.fill: parent
            onCloseRequested: if (!view.goBack()) root.close()
            onTabRequested: function(direction) { root.switchPanel(direction) }
            onMoveRequested: function(dx,dy) { view.moveCursor(dx,dy) }
            onActivateRequested: view.activate()
            onTextKey: function(text) { view.shortcut(text) }
            Flickable {
                id: scroller
                anchors.fill: parent
                clip: true
                interactive: contentHeight > height + 1
                contentWidth: width
                contentHeight: view.implicitHeight
                boundsBehavior: Flickable.StopAtBounds
                BackupCard {
                    id: view
                    width: scroller.width
                    dataModel: root.info
                    panelVisible: root.opened
                    pending: action.running && !root.checking
                    problem: root.commandError
                    onPageChanged: scroller.contentY = 0
                    onReveal: function(top,bottom) {
                        if (!scroller.interactive) return
                        var low = Math.max(0, bottom - scroller.height + Style.space(4))
                        var high = Math.max(0, top - Style.space(4))
                        scroller.contentY = Math.min(scroller.contentHeight - scroller.height,
                                                      Math.max(low, Math.min(scroller.contentY, high)))
                    }
                    onRequest: function(op,key,value) { root.apply(op,key,value) }
                    onSetupRequested: {
                        root.close()
                        Quickshell.execDetached(["/usr/bin/xdg-open", Qt.resolvedUrl("README.md").toString()])
                    }
                    onGuideRequested: {
                        root.close()
                        Quickshell.execDetached(["/usr/local/lib/omarchy-vault/ctl", "guide"])
                    }
                }
            }
        }
    }
}
