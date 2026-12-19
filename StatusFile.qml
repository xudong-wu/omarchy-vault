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
