import QtQuick
import Qt.labs.folderlistmodel
import qs.Commons as Commons

// systemd can remove the entire runtime directory between stop and start.
// Keep the normal single-file watch while healthy. Reattach when the service
// recreates the directory and publishes a status file, without an idle timer.
QtObject {
    id: root
    required property string path
    readonly property string text: current.text
    readonly property string folder: path.slice(0, path.lastIndexOf("/"))
    readonly property string name: path.slice(folder.length + 1)
    readonly property string parentFolder: folder.slice(0, folder.lastIndexOf("/"))
    readonly property string directoryName: folder.slice(parentFolder.length + 1)

    function reread() { current.reread() }

    // The directory can briefly exist before the desktop group can read it.
    // Back off only after losing a readable file or seeing a new directory.
    // When healthy or after eight attempts, leave all work to file events.
    property int retriesLeft: 0
    onTextChanged: retriesLeft = text.length === 0 ? 8 : 0
    readonly property Timer reconnect: Timer {
        interval: Math.min(4000, 200 * Math.pow(2, 8 - root.retriesLeft))
        running: root.text.length === 0 && root.retriesLeft > 0
        repeat: true
        onTriggered: {
            root.retriesLeft--
            root.reread()
        }
    }

    readonly property Commons.WatchedFile current: Commons.WatchedFile {
        path: root.path
    }

    readonly property Loader recovery: Loader {
        active: root.text.length === 0
        sourceComponent: Component {
            FolderListModel {
                id: runtime
                folder: "file://" + root.parentFolder
                nameFilters: [root.directoryName]
                showFiles: false
                showDirs: true
                showDotAndDotDot: false
                readonly property bool present: status === FolderListModel.Ready && count > 0
                                                && indexOf("file://" + root.folder) >= 0

                onPresentChanged: if (present && !root.text.length) root.retriesLeft = 8

                readonly property Loader published: Loader {
                    active: runtime.present
                    sourceComponent: Component {
                        FolderListModel {
                            folder: "file://" + root.folder
                            showDirs: false
                            nameFilters: [root.name]
                            onCountChanged: if (count > 0) Qt.callLater(root.reread)
                            onStatusChanged: {
                                if (status === FolderListModel.Ready && count > 0)
                                    Qt.callLater(root.reread)
                            }
                        }
                    }
                }
            }
        }
    }
}
