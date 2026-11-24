import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs

ApplicationWindow {
    id: window
    width: Math.min(Screen.desktopAvailableWidth, Math.max(1100, backend.layout.width))
    height: Math.min(Screen.desktopAvailableHeight - 48, Math.max(700, backend.layout.height))
    x: backend.layout.x; y: backend.layout.y
    minimumWidth: 1100; minimumHeight: 700
    visible: true
    title: "Transport — Analysis"
    font.family: "Segoe UI"
    font.pointSize: 10
    color: Theme.background
    palette.window: Theme.background
    palette.base: Theme.surface
    palette.windowText: Theme.text
    palette.text: Theme.text
    palette.button: Theme.controlSurface
    palette.buttonText: Theme.text
    palette.highlight: Theme.primary
    palette.highlightedText: Theme.primaryText
    palette.brightText: Theme.primaryText
    palette.mid: Theme.controlBorder
    palette.dark: Theme.controlBorder
    palette.light: Theme.controlHover
    palette.placeholderText: Theme.muted
    palette.disabled.button: Theme.disabledSurface
    palette.disabled.buttonText: Theme.disabledText
    palette.disabled.text: Theme.disabledText
    palette.disabled.windowText: Theme.disabledText
    property var backend: historyBackend
    property bool closeAllowed: false
    property bool rangesOpen: false
    property string exportScope: "both"
    readonly property bool narrowPlots: comparisonContent.width < mapSettings.minimumSideBySideWidth
    onWidthChanged: if (backend) backend.setLayout("width", width)
    onHeightChanged: if (backend) backend.setLayout("height", height)
    onXChanged: if (backend) backend.setLayout("x", x)
    onYChanged: if (backend) backend.setLayout("y", y)
    onClosing: function(event) { if (!closeAllowed) { event.accepted = false; backend.closeRequested() } }
    Binding { target: Theme; property: "dark"; value: window.backend.dark }

    function chooseFolder() {
        folderDialog.currentFolder = backend.dialogFolderUrl()
        folderDialog.open()
    }
    function chooseRestoreView() {
        restoreDialog.currentFolder = backend.dialogFolderUrl()
        restoreDialog.open()
    }
    function saveAs(scope) {
        exportScope = scope
        saveDialog.selectedFile = backend.suggestedExportUrl(scope)
        saveDialog.open()
    }
    Shortcut { sequence: "Ctrl+F"; onActivated: { historySearch.forceActiveFocus(); historySearch.selectAll() } }
    Shortcut { sequence: "F5"; onActivated: backend.refresh() }
    FolderDialog { id: folderDialog; onAccepted: backend.setFolder(selectedFolder.toString()) }
    FileDialog {
        id: restoreDialog; title: "Restore analysis view"
        nameFilters: ["Analysis view (*_view.json)"]
        onAccepted: backend.restoreView(selectedFile.toString())
    }
    FileDialog {
        id: deckCraftDialog
        title: "Open presentation in DeckCraft"
        nameFilters: ["Presentations (*.deckcraft *.pptx)"]
        onAccepted: backend.connectDeckCraft(selectedFile.toString())
    }
    FileDialog {
        id: saveDialog; objectName: "historyExportSaveDialog"; title: "Export displayed PNG + CSV"
        fileMode: FileDialog.SaveFile; defaultSuffix: "png"
        nameFilters: ["PNG image (*.png)"]
        onAccepted: backend.exportView(window.exportScope, selectedFile.toString())
    }
    ActionDialog {
        id: rangeDialog; objectName: "historyRangeDialog"
        title: "Axis ranges"; modal: true
        width: Math.min(window.width - 64, 640)
        anchors.centerIn: parent
        visible: window.rangesOpen && !backend.hasMap
        onClosed: window.rangesOpen = false
        standardButtons: Dialog.Close
        contentItem: ColumnLayout {
            spacing: 12
            Label { text: "Use Auto to fit the displayed data, or Fixed to enter bounds."; color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.Wrap }
            RowLayout {
                visible: backend.rangeChannels.length > 1
                Layout.fillWidth: true
                Label { text: "Y channel"; color: Theme.muted }
                SelectBox {
                    objectName: "historyRangeChannel"; Layout.fillWidth: true
                    model: backend.rangeChannels
                    currentIndex: model.indexOf(backend.rangeChannel)
                    onActivated: backend.setRangeChannel(currentText)
                    Accessible.name: "Y range channel"
                }
            }
            Loader {
                active: !backend.hasMap
                Layout.fillWidth: true
                sourceComponent: HistoryRange {
                    backend: window.backend
                    axis: "x"
                    label: "X"
                }
            }
            Loader {
                active: !backend.hasMap
                Layout.fillWidth: true
                sourceComponent: HistoryRange {
                    backend: window.backend
                    axis: "y"
                    label: backend.rangeChannel === "Shared Y" ? "Shared Y" : "Y"
                }
            }
        }
    }
    ActionDialog {
        id: coverageDialog; objectName: "historyCoverageDetails"
        title: "Files used in this view"; modal: true
        width: Math.min(window.width - 80, 900); height: Math.min(window.height - 80, 520)
        anchors.centerIn: parent
        standardButtons: Dialog.Close
        contentItem: ScrollView {
            TextArea {
                objectName: "historyCoverageText"
                text: backend.coverageDetails
                readOnly: true; selectByMouse: true
                wrapMode: TextEdit.Wrap; color: Theme.text
            }
        }
    }
    ActionDialog {
        id: detailsDialog; objectName: "historyDetails"
        title: "History details"; modal: true
        width: Math.min(window.width - 80, 900); height: Math.min(window.height - 80, 520)
        anchors.centerIn: parent
        standardButtons: Dialog.Close
        contentItem: ColumnLayout {
            ScrollView {
                Layout.fillWidth: true; Layout.fillHeight: true
                TextArea { text: backend.statusDetails; readOnly: true; selectByMouse: true; wrapMode: TextEdit.Wrap; color: Theme.text }
            }
            ActionButton { text: "Copy all details"; onClicked: backend.copyStatus() }
        }
    }
    ColumnLayout {
        anchors.fill: parent; anchors.margins: 12; spacing: 6
        RowLayout {
            Layout.fillWidth: true
            Label { text: "Analysis"; font.pixelSize: 23; font.bold: true; color: Theme.text }
            Label { text: "Saved measurements · Read-only"; color: Theme.muted }
            Item { Layout.fillWidth: true }
            BusyIndicator { running: backend.busy; implicitWidth: 28; implicitHeight: 28 }
            ActionButton {
                id: deckCraftButton; objectName: "historyDeckCraft"
                text: "DeckCraft"; visible: Qt.platform.os === "windows"
                onClicked: deckCraftMenu.open()
                Menu {
                    id: deckCraftMenu; x: parent.width - width; y: parent.height
                    MenuItem { text: "Open presentation…"; onTriggered: deckCraftDialog.open() }
                    MenuItem { text: "Connect to open DeckCraft"; enabled: !backend.deckCraftEnabled; onTriggered: backend.connectDeckCraft("") }
                    MenuItem { text: "Disconnect"; enabled: backend.deckCraftEnabled; onTriggered: backend.disconnectDeckCraft() }
                }
            }
            ActionButton { objectName: "historyThemeToggle"; text: "Dark theme"; checkable: true; checked: backend.dark; onToggled: if (checked !== backend.dark) backend.setDark(checked); Accessible.name: "Dark theme" }
            ActionButton { objectName: "historyAutoRefreshToggle"; text: "Auto refresh"; checkable: true; checked: backend.autoRefresh; onToggled: if (checked !== backend.autoRefresh) backend.setAutoRefresh(checked); Accessible.name: "Auto refresh"; ToolTip.text: "Reload growing files in the background. Turn off to keep the current preview during a running measurement; Refresh or F5 still updates it."; ToolTip.visible: hovered }
            ActionButton { text: "Refresh"; onClicked: backend.refresh() }
            ActionButton { text: "Reload analysis"; visible: historyConnected; onClicked: backend.requestReload() }
        }
        RowLayout {
            Layout.fillWidth: true
            Label { text: "Folder"; color: Theme.muted }
            Label { text: backend.folder; color: Theme.muted; elide: Text.ElideMiddle; Layout.fillWidth: true; Accessible.name: "History folder: " + text; ToolTip.text: text; ToolTip.visible: folderHover.hovered; HoverHandler { id: folderHover } }
            ActionButton { text: "Browse folder…"; onClicked: window.chooseFolder() }
            ActionButton { text: "Follow current device"; enabled: !backend.following; onClicked: backend.followCurrent(); ToolTip.text: "Follow the data folder selected in the measurement window"; ToolTip.visible: hovered }
        }
        TabBar {
            Layout.fillWidth: true
            Repeater {
                model: backend.measurementTypes
                NavigationTabButton { required property var modelData; text: modelData.label; checked: backend.currentType === modelData.key; onClicked: backend.selectType(modelData.key) }
            }
        }
        SplitView {
            id: split; Layout.fillWidth: true; Layout.fillHeight: true
            orientation: Qt.Horizontal
            handle: Rectangle {
                id: fileSplitHandle
                implicitWidth: 10
                color: "transparent"
                Rectangle {
                    anchors.centerIn: parent
                    width: fileSplitHandle.SplitHandle.pressed ? 3 : 1
                    height: parent.height
                    color: fileSplitHandle.SplitHandle.hovered || fileSplitHandle.SplitHandle.pressed ? Theme.accent : Theme.border
                }
                Rectangle {
                    anchors.centerIn: parent
                    width: 3; height: 28; radius: 1
                    color: fileSplitHandle.SplitHandle.hovered || fileSplitHandle.SplitHandle.pressed ? Theme.accent : Theme.border
                }
            }
            onResizingChanged: if (!resizing && !backend.expanded) backend.setLayout("fileWidth", filePane.width)
            Frame {
                id: filePane; objectName: "historyFilePane"
                padding: 10
                SplitView.preferredWidth: backend.expanded ? split.width : Math.min(backend.layout.fileWidth, split.width * 0.34)
                SplitView.minimumWidth: 245
                ColumnLayout {
                    anchors.fill: parent; spacing: 4
                    RowLayout {
                        Layout.fillWidth: true
                        Label { text: "Files"; font.bold: true; font.pixelSize: 17; color: Theme.text; Layout.fillWidth: true }
                        ActionButton { objectName: "historyExpandFiles"; text: backend.expanded ? "Compare files" : "Expand list"; onClicked: backend.setOption("expanded", !backend.expanded) }
                    }
                    SelectBox { objectName: "historyDateFilter"; Layout.fillWidth: true; model: backend.dates; currentIndex: Math.max(0, model.indexOf(backend.date)); onActivated: backend.setOption("date", currentText); Accessible.name: "Date filter" }
                    InputField { id: historySearch; objectName: "historySearch"; Layout.fillWidth: true; placeholderText: "Search filename, conditions, status"; text: backend.search; onTextEdited: backend.queueSearch(text); Accessible.name: "Search history"; selectByMouse: true }
                    RowLayout {
                        Layout.fillWidth: true
                        Label { text: fileList.count + " / " + backend.typeFileCount + " visible"; color: Theme.muted; Layout.fillWidth: true }
                        ActionButton { objectName: "historyClearFilters"; text: "Clear filters"; enabled: backend.search.length > 0 || backend.date !== "All dates"; onClicked: backend.clearFilters() }
                    }
                    RowLayout {
                        Label { text: backend.selectedCount > 0 ? backend.selectedCount + " selected" : "Check files to compare"; font.bold: backend.selectedCount > 0; color: Theme.text; Layout.fillWidth: true; ToolTip.text: "Selections stay checked when you filter the list"; ToolTip.visible: selectionHover.hovered; HoverHandler { id: selectionHover } }
                        ActionButton { text: "Clear selection"; enabled: backend.selectedCount > 0; onClicked: backend.clearSelection() }
                    }
                    Label {
                        objectName: "historyHiddenSelection"
                        visible: backend.hiddenSelectedCount > 0
                        text: backend.hiddenSelectedCount + " selected files hidden by filters"
                        color: Theme.accent; font.pointSize: Theme.captionPointSize
                        Layout.fillWidth: true; wrapMode: Text.Wrap
                    }
                    ListView {
                        id: fileList; Layout.fillWidth: true; Layout.fillHeight: true
                        objectName: "historyFileList"
                        clip: true; spacing: 4; model: backend.fileModel
                        reuseItems: true
                        ScrollBar.vertical: ScrollBar { }
                        onMovementEnded: backend.setOption("scroll", contentY)
                        Connections {
                            target: backend
                            function onFilesChanged() { Qt.callLater(function() { fileList.contentY = Math.max(0, Math.min(backend.scrollPosition, fileList.contentHeight - fileList.height)) }) }
                        }
                        delegate: Rectangle {
                            required property var modelData; required property int index
                            width: fileList.width; height: row.implicitHeight + 16
                            color: modelData.checked ? Theme.selection : Theme.surface
                            radius: 5; border.color: modelData.checked ? Theme.accent : Theme.border
                            RowLayout {
                                id: row; anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top; anchors.margins: 8
                                StateCheckBox { checked: modelData.checked; onClicked: backend.setChecked(modelData.path, checked); Accessible.name: "Compare " + modelData.name }
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 3
                                    Label { text: modelData.time; font.pixelSize: 12; color: Theme.muted }
                                    Label { text: modelData.name.replace(/_/g, "_\u200b"); wrapMode: Text.WrapAnywhere; Layout.fillWidth: true; font.bold: true; color: Theme.text }
                                    Label { text: modelData.conditions; wrapMode: Text.Wrap; Layout.fillWidth: true; font.pixelSize: 12; color: Theme.muted }
                                    Label { text: modelData.status; font.pixelSize: 12; color: modelData.status === "finished" ? Theme.muted : Theme.warning }
                                }
                            }
                        }
                        Label {
                            anchors.fill: parent; anchors.margins: 12
                            visible: fileList.count === 0
                            text: backend.emptyState.title + "\n\n" + backend.emptyState.detail
                            wrapMode: Text.Wrap; color: Theme.muted; verticalAlignment: Text.AlignVCenter
                        }
                    }
                }
            }
            Pane {
                id: comparison; objectName: "historyComparison"; visible: !backend.expanded
                SplitView.fillWidth: true; SplitView.minimumWidth: 540
                padding: 10
                background: null
                ColumnLayout {
                id: comparisonContent
                anchors.fill: parent; spacing: backend.hasMap ? 5 : 6
                GridLayout {
                    Layout.fillWidth: true
                    columns: 3
                    columnSpacing: 12
                    rowSpacing: 6
                    Label {
                        Layout.row: 0; Layout.column: 0; Layout.fillWidth: !mapSettings.sideBySide
                        text: "Comparison"; font.pixelSize: 17; font.bold: true; color: Theme.text
                    }
                    RowLayout {
                        Layout.row: 0; Layout.column: 2; Layout.alignment: Qt.AlignRight
                        ActionButton { objectName: "historyRestoreView"; text: "Restore view…"; onClicked: window.chooseRestoreView(); ToolTip.text: "Open an exported analysis view (*_view.json)"; ToolTip.visible: hovered }
                        RowLayout {
                            spacing: 2
                            ActionButton {
                                objectName: "historyExportView"
                                text: "Export PNG + CSV"
                                enabled: backend.exportReady
                                highlighted: true
                                readonly property string scope: backend.hasMap && !backend.cutReady ? "heatmap" : "both"
                                onClicked: backend.exportView(scope, "")
                                ToolTip.text: backend.hasMap && backend.cutReady ? "Save the heatmap and measured cut in a folder named after the primary map CSV"
                                    : backend.hasMap ? "Save the heatmap in a folder named after the primary map CSV"
                                    : "Save the comparison in a folder named after the first displayed source CSV"
                                ToolTip.visible: hovered
                            }
                            ActionToolButton {
                                id: exportOptions
                                objectName: "historyExportOptions"
                                text: "…"
                                Layout.preferredWidth: implicitHeight
                                enabled: backend.exportReady
                                onClicked: backend.hasMap ? mapExportMenu.open() : curveExportMenu.open()
                                Accessible.name: "Export options"
                                ToolTip.text: "Choose what to export or where to save it"
                                ToolTip.visible: hovered
                                Menu {
                                    id: mapExportMenu
                                    x: exportOptions.width - width; y: exportOptions.height
                                    MenuItem { objectName: "historyExportHeatmapItem"; text: "Heatmap PNG + CSV"; onTriggered: backend.exportView("heatmap", "") }
                                    MenuItem { objectName: "historyExportCutItem"; text: "Measured cut PNG + CSV"; enabled: backend.cutReady; onTriggered: backend.exportView("cut", "") }
                                    MenuItem { objectName: "historyExportBothItem"; text: "Heatmap + cut PNG + CSV"; enabled: backend.cutReady; onTriggered: backend.exportView("both", "") }
                                    MenuSeparator {}
                                    Menu {
                                        title: "Save as"
                                        MenuItem { objectName: "historyExportHeatmapSaveAsItem"; text: "Heatmap PNG + CSV…"; onTriggered: window.saveAs("heatmap") }
                                        MenuItem { objectName: "historyExportCutSaveAsItem"; text: "Measured cut PNG + CSV…"; enabled: backend.cutReady; onTriggered: window.saveAs("cut") }
                                        MenuItem { objectName: "historyExportBothSaveAsItem"; text: "Heatmap + cut PNG + CSV…"; enabled: backend.cutReady; onTriggered: window.saveAs("both") }
                                    }
                                }
                                Menu {
                                    id: curveExportMenu
                                    x: exportOptions.width - width; y: exportOptions.height
                                    MenuItem { objectName: "historyExportSaveAsItem"; text: "Save as…"; onTriggered: window.saveAs("both") }
                                }
                            }
                        }
                    }
                    Flow {
                        id: settings
                        objectName: "historySettings"
                        Layout.row: mapSettings.sideBySide ? 0 : 1
                        Layout.column: mapSettings.sideBySide ? 1 : 0
                        Layout.columnSpan: mapSettings.sideBySide ? 1 : 3
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1; Layout.preferredHeight: implicitHeight
                        spacing: 8
                        readonly property bool compactMapControls: backend.hasMap && width < 820
                        Row {
                            spacing: 5
                            Label { text: "X axis"; anchors.verticalCenter: parent.verticalCenter }
                            SelectBox {
                                width: settings.compactMapControls ? 115 : 150; model: backend.xChoices
                                enabled: !backend.busy && model.length > 0
                                displayText: currentIndex >= 0 ? backend.axisLabel(backend.state.x) : backend.busy ? "Checking data…" : "Select files"
                                currentIndex: model.indexOf(backend.state.x); onActivated: backend.setOption("x", currentText)
                                Accessible.name: "X coordinate"
                                delegate: ItemDelegate { required property var modelData; width: parent.width; text: backend.axisLabel(modelData) }
                            }
                        }
                        Row {
                            spacing: 5
                            Label { text: backend.hasMap ? "Map signal" : "Signal"; anchors.verticalCenter: parent.verticalCenter }
                            SelectBox {
                                objectName: "historySignal"
                                width: settings.compactMapControls ? 145 : 200; model: backend.signalChoices
                                enabled: !backend.busy && model.length > 0
                                currentIndex: model.indexOf(backend.state.signal)
                                displayText: currentIndex >= 0 ? currentText : backend.busy ? "Checking data…" : backend.selectedCount ? "No compatible signal" : "Select files"
                                onActivated: backend.setOption("signal", currentText)
                                Accessible.name: backend.hasMap ? "Map signal" : "Signal"
                                ToolTip.text: backend.choiceNote; ToolTip.visible: hovered
                            }
                        }
                        Row {
                            spacing: 5
                            Label { text: "Direction"; anchors.verticalCenter: parent.verticalCenter }
                            SelectBox { width: settings.compactMapControls ? 97 : 115; model: ["All", "forward", "backward", "unknown"]; currentIndex: Math.max(0, model.indexOf(backend.state.direction)); onActivated: backend.setOption("direction", currentText); Accessible.name: "Direction" }
                        }
                        Row {
                            spacing: 5
                            Label { text: backend.hasMap ? "Cut scale" : "Normalize"; anchors.verticalCenter: parent.verticalCenter }
                            SelectBox { width: settings.compactMapControls ? 87 : 110; model: ["Raw", "Max |Y|", "0–1"]; currentIndex: ["raw", "max_abs", "min_max"].indexOf(backend.state.normalization); onActivated: backend.setOption("normalization", ["raw", "max_abs", "min_max"][currentIndex]); Accessible.name: "Normalization" }
                        }
                        ActionButton { objectName: "historyRanges"; visible: !backend.hasMap; text: "Axis ranges…"; enabled: backend.exportReady; onClicked: window.rangesOpen = true }
                    }
                }
                GridLayout {
                    id: mapSettings
                    visible: backend.currentType === "map_2d"
                    readonly property int groupWidth: 696
                    readonly property int minimumSideBySideGroupWidth: 640
                    readonly property int minimumSideBySideWidth: 2 * minimumSideBySideGroupWidth + columnSpacing
                    readonly property int combinedWidth: 2 * groupWidth + columnSpacing
                    readonly property bool sideBySide: backend.hasMap && !window.narrowPlots
                    columns: sideBySide ? 2 : 1
                    columnSpacing: 12
                    rowSpacing: 6
                    Layout.fillWidth: true
                    Layout.maximumWidth: sideBySide ? combinedWidth : groupWidth
                    Frame {
                        objectName: "historyMapSetup"
                        Layout.fillWidth: true
                        Layout.preferredWidth: mapSettings.groupWidth
                        Layout.maximumWidth: mapSettings.groupWidth
                        Layout.alignment: Qt.AlignTop
                        padding: backend.hasMap ? 5 : 0
                        background: Rectangle {
                            visible: backend.hasMap
                            color: Theme.surface
                            border.color: Theme.border
                            radius: 4
                        }
                        contentItem: GridLayout {
                            id: mapControls
                            columns: 6
                            columnSpacing: 6
                            rowSpacing: 4
                            readonly property bool showCut: backend.state.map_y !== "None (1D)"
                            Label { Layout.row: 0; Layout.column: 0; text: "Map source"; font.bold: true }
                            SelectBox {
                                Layout.row: 0; Layout.column: 1; Layout.fillWidth: true; Layout.preferredWidth: 220; Layout.maximumWidth: 235
                                model: backend.mapSources; textRole: "label"; valueRole: "path"
                                currentIndex: {
                                    var sources = model
                                    var selected = backend.state.primary_path
                                    for (var i = 0; i < sources.length; ++i)
                                        if (sources[i].path === selected) return i
                                    return 0
                                }
                                onActivated: backend.setOption("primary_path", currentValue); Accessible.name: "Map source file"
                                ToolTip.text: currentText; ToolTip.visible: hovered
                            }
                            Label { Layout.row: 0; Layout.column: 2; text: "Y axis" }
                            SelectBox {
                                Layout.row: 0; Layout.column: 3; Layout.fillWidth: true; Layout.preferredWidth: 108; Layout.maximumWidth: 110
                                model: backend.yChoices; enabled: !backend.busy && backend.xChoices.length > 0
                                currentIndex: model.indexOf(backend.state.map_y); onActivated: backend.setOption("map_y", currentText)
                                Accessible.name: "Map Y coordinate"
                            }
                            RowLayout {
                                Layout.row: 0; Layout.column: 4; Layout.columnSpan: 2
                                spacing: 6
                                StateCheckBox {
                                    text: "Infer axes"; leftPadding: 0; rightPadding: 0
                                    checked: backend.state.auto_axes; onClicked: backend.setOption("auto_axes", checked)
                                }
                                Label { text: "Palette"; visible: backend.hasMap }
                                SelectBox {
                                    objectName: "historyMapPalette"
                                    visible: backend.hasMap
                                    Layout.preferredWidth: 88
                                    model: backend.plotModel.colorMapOptions
                                    currentIndex: model.indexOf(backend.plotModel.colorMap)
                                    onActivated: backend.plotModel.setColorMap(currentText)
                                    Accessible.name: "Heatmap palette"
                                }
                            }
                            Label { Layout.row: 1; Layout.column: 0; visible: mapControls.showCut; text: "Measured cut"; font.bold: true }
                            SelectBox {
                                Layout.row: 1; Layout.column: 1; Layout.fillWidth: true; Layout.preferredWidth: 120; Layout.maximumWidth: 125
                                visible: mapControls.showCut
                                model: backend.passes; currentIndex: Math.max(0, model.indexOf(backend.state.pass))
                                onActivated: backend.setOption("pass", currentText); Accessible.name: "Row or pass"
                            }
                            Label { Layout.row: 1; Layout.column: 2; visible: mapControls.showCut; text: "Fixed axis" }
                            SelectBox {
                                Layout.row: 1; Layout.column: 3; Layout.fillWidth: true; Layout.preferredWidth: 108; Layout.maximumWidth: 110
                                visible: mapControls.showCut
                                model: [backend.state.x, backend.state.map_y]; currentIndex: Math.max(0, model.indexOf(backend.state.fixed_axis))
                                onActivated: backend.setOption("fixed_axis", currentText); Accessible.name: "Fixed cut axis"
                            }
                            Label { Layout.row: 1; Layout.column: 4; visible: mapControls.showCut; text: "Value" }
                            HistoryCoordinate {
                                Layout.row: 1; Layout.column: 5; Layout.fillWidth: true; Layout.preferredWidth: 110; Layout.maximumWidth: 115
                                visible: mapControls.showCut
                                backend: window.backend
                            }
                        }
                    }
                    Loader {
                        active: backend.hasMap
                        visible: active && (!window.narrowPlots || plotTabs.currentIndex === 0)
                        enabled: backend.exportReady
                        Layout.fillWidth: true
                        Layout.preferredWidth: mapSettings.groupWidth
                        Layout.maximumWidth: mapSettings.groupWidth
                        Layout.alignment: Qt.AlignTop
                        sourceComponent: RowLayout {
                            id: mapRanges
                            objectName: "historyMapRanges"
                            readonly property bool compact: width < mapSettings.minimumSideBySideGroupWidth
                            spacing: 8
                            HistoryRange {
                                backend: window.backend
                                axis: "x"; label: range.coordinate ? "X · " + range.coordinate : "X"
                                inlineBounds: true
                                compactLayout: mapRanges.compact
                                Layout.fillWidth: true
                                Layout.preferredWidth: 1
                            }
                            HistoryRange {
                                backend: window.backend
                                axis: "y"; label: range.coordinate ? "Y · " + range.coordinate : "Y"
                                inlineBounds: true
                                compactLayout: mapRanges.compact
                                Layout.fillWidth: true
                                Layout.preferredWidth: 1
                            }
                            HistoryRange {
                                backend: window.backend
                                axis: "color"; label: "Color"
                                inlineBounds: true
                                compactLayout: mapRanges.compact
                                Layout.fillWidth: true
                                Layout.preferredWidth: 1
                            }
                        }
                    }
                }
                GridLayout {
                    columns: 2
                    rowSpacing: 6
                    columnSpacing: 10
                    Layout.fillWidth: true
                    ColumnLayout {
                        Layout.row: 0; Layout.column: 0
                        Layout.columnSpan: mapSettings.sideBySide ? 1 : 2
                        Layout.fillWidth: true; Layout.preferredWidth: 1
                        Layout.alignment: Qt.AlignTop
                        spacing: 6
                        RowLayout {
                            Layout.fillWidth: true
                            Label {
                                objectName: "historyCoverageSummary"
                                text: backend.coverageSummary
                                color: Theme.text; font.bold: backend.selectedCount > 0
                                Layout.fillWidth: true; wrapMode: Text.Wrap
                                Accessible.name: text
                            }
                            ActionButton {
                                objectName: "historyCoverageButton"
                                text: "File details…"; enabled: backend.selectedCount > 0 && !backend.busy
                                onClicked: coverageDialog.open()
                                ToolTip.text: "Show plotted files and why other checked files were skipped"
                                ToolTip.visible: hovered
                            }
                        }
                        Label { text: (backend.selectedCount > 0 ? "Selected conditions: " : "") + backend.selectionSummary; color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight; ToolTip.text: text; ToolTip.visible: summaryHover.hovered; HoverHandler { id: summaryHover } }
                    }
                    TabBar {
                        id: plotTabs; objectName: "historyPlotTabs"; visible: backend.hasMap && window.narrowPlots
                        Layout.row: 1; Layout.column: 0; Layout.columnSpan: 2
                        Layout.fillWidth: true
                        NavigationTabButton { objectName: "historyHeatmapTab"; text: "Heatmap · " + backend.state.signal }
                        NavigationTabButton { objectName: "historyCutTab"; text: "Measured cut · " + backend.state.fixed_axis + " = " + backend.cutCoordinateLabel; ToolTip.text: backend.state.fixed_axis + " = " + backend.cutCoordinateExact + " · " + backend.traceCount + " displayed traces"; ToolTip.visible: hovered }
                    }
                    Loader {
                        active: backend.hasMap
                        visible: active && (!window.narrowPlots || plotTabs.currentIndex === 1)
                        Layout.row: mapSettings.sideBySide ? 0 : 2
                        Layout.column: mapSettings.sideBySide ? 1 : 0
                        Layout.columnSpan: mapSettings.sideBySide ? 1 : 2
                        Layout.fillWidth: true; Layout.preferredWidth: 1
                        Layout.maximumWidth: window.narrowPlots ? mapSettings.groupWidth : Infinity
                        sourceComponent: RowLayout {
                            objectName: "historyCutControls"
                            spacing: 8
                            Frame {
                                padding: 5
                                Layout.fillHeight: true
                                Layout.preferredWidth: 174
                                background: Rectangle { color: Theme.surface; border.color: Theme.border; radius: 4 }
                                contentItem: GridLayout {
                                    columns: 2
                                    columnSpacing: 5
                                    rowSpacing: 2
                                    Label { text: "Left Y"; color: Theme.text }
                                    SelectBox {
                                        objectName: "historyCutLeftYSignal"
                                        Layout.fillWidth: true
                                        model: ["Follow map"].concat(backend.cutLeftSignalChoices)
                                        enabled: backend.exportReady && model.length > 1
                                        currentIndex: Math.max(0, model.indexOf(backend.state.cut_signal_y1))
                                        onActivated: index => backend.setOption("cut_signal_y1", index === 0 ? "" : currentText)
                                        Accessible.name: "Measured cut left Y signal"
                                        Accessible.description: "Follow map uses the heatmap signal. Choose a signal to keep it on the left Y axis."
                                        ToolTip.text: currentIndex > 0 ? currentText : "Follow the heatmap signal (" + backend.state.signal + ")"
                                        ToolTip.visible: hovered
                                    }
                                    Label { text: "Second Y"; color: Theme.text }
                                    SelectBox {
                                        objectName: "historyCutSecondYSignal"
                                        Layout.fillWidth: true
                                        model: ["None"].concat(backend.cutSignalChoices)
                                        enabled: backend.exportReady && model.length > 1
                                        currentIndex: Math.max(0, model.indexOf(backend.state.cut_signal_y2))
                                        onActivated: index => backend.setOption("cut_signal_y2", index === 0 ? "" : currentText)
                                        Accessible.name: "Measured cut right Y signal"
                                        ToolTip.text: currentIndex > 0 ? currentText : "Add a signal on the measured cut’s independent right Y axis"
                                        ToolTip.visible: hovered
                                    }
                                }
                            }
                            HistoryRange {
                                backend: window.backend
                                axis: "cut_y"; label: "Left Y"
                                inlineBounds: true; reversible: false
                                enabled: backend.cutReady
                                Layout.fillWidth: true; Layout.maximumWidth: 228
                            }
                            Loader {
                                id: rightCutRange
                                active: Boolean(backend.rangeState.cut_y2)
                                visible: active
                                enabled: backend.cutReady
                                Layout.fillWidth: true; Layout.maximumWidth: 228
                                sourceComponent: HistoryRange {
                                    backend: window.backend
                                    axis: "cut_y2"; label: "Right Y"
                                    inlineBounds: true; reversible: false
                                }
                            }
                            ColumnLayout {
                                id: rightCutActions
                                visible: rightCutRange.active
                                spacing: 2
                                readonly property bool rightReady: {
                                    const range = backend.rangeState.cut_y2
                                    return backend.cutReady && Boolean(range) && !range.error
                                }
                                ActionButton {
                                    objectName: "historyCutMatchYSpans"
                                    Layout.fillWidth: true
                                    text: "Match Y spans"
                                    enabled: {
                                        const range = backend.rangeState.cut_y
                                        return rightCutActions.rightReady && Boolean(range) && !range.error
                                    }
                                    onClicked: backend.matchCutYRanges()
                                    Accessible.description: "Match the right Y span to the left and keep the right midpoint. Both ranges become fixed."
                                    ToolTip.text: Accessible.description
                                    ToolTip.visible: hovered
                                }
                                RowLayout {
                                    spacing: 3
                                    Label { text: "Step"; color: Theme.text }
                                    InputField {
                                        id: rightYStep
                                        objectName: "historyCutRightYStep"
                                        Layout.preferredWidth: 56
                                        placeholderText: "10%"
                                        selectByMouse: true
                                        enabled: backend.cutReady
                                        readonly property string stepText: text.trim()
                                        readonly property bool validStep: !stepText || (
                                            /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(stepText)
                                            && isFinite(Number(stepText)) && Number(stepText) > 0)
                                        readonly property string scaleIdentity: backend.state.cut_signal_y2 + ":" + backend.state.normalization
                                        onScaleIdentityChanged: text = ""
                                        invalid: !validStep
                                        Accessible.name: "Right Y shift step"
                                        Accessible.description: validStep ? "Enter a positive step in right Y units, or leave blank for 10% of the current span."
                                            : "The step must be a positive number."
                                        ToolTip.text: Accessible.description
                                        ToolTip.visible: hovered
                                    }
                                    ActionToolButton {
                                        objectName: "historyCutRightYDown"
                                        Layout.preferredWidth: implicitHeight
                                        text: "↓"
                                        enabled: rightCutActions.rightReady && rightYStep.validStep
                                        onClicked: backend.shiftCutRightY(-1, rightYStep.stepText)
                                        Accessible.name: "Lower both right Y limits"
                                        ToolTip.text: Accessible.name
                                        ToolTip.visible: hovered
                                    }
                                    ActionToolButton {
                                        objectName: "historyCutRightYUp"
                                        Layout.preferredWidth: implicitHeight
                                        text: "↑"
                                        enabled: rightCutActions.rightReady && rightYStep.validStep
                                        onClicked: backend.shiftCutRightY(1, rightYStep.stepText)
                                        Accessible.name: "Raise both right Y limits"
                                        ToolTip.text: Accessible.name
                                        ToolTip.visible: hovered
                                    }
                                }
                            }
                            Item { Layout.fillWidth: true }
                        }
                    }
                }
                Item {
                    Layout.fillWidth: true; Layout.fillHeight: true; Layout.minimumHeight: 180
                    RowLayout {
                        anchors.fill: parent; spacing: 10
                        ColumnLayout {
                        visible: !backend.hasMap || !window.narrowPlots || plotTabs.currentIndex === 0
                        Layout.fillWidth: true; Layout.fillHeight: true; Layout.preferredWidth: 1
                        spacing: 6
                        Label { objectName: "historyHeatmapTitle"; visible: backend.hasMap && !window.narrowPlots; text: "Heatmap — " + backend.state.signal; font.bold: true; Layout.fillWidth: true; color: Theme.text; elide: Text.ElideRight }
                        PlotPane {
                            objectName: "historyMainPlot"; darkMode: backend.dark
                            visible: !backend.hasMap || !window.narrowPlots || plotTabs.currentIndex === 0
                            Layout.fillWidth: true; Layout.fillHeight: true
                            plotModel: backend.plotModel; showAxisSelector: false; showChannelSelector: false; showLayoutSelector: backend.currentType === "bfield_transport" && !backend.hasMap
                            showExport: false; exportEnabled: backend.exportReady; showEmptyState: false
                        }
                        }
                        ColumnLayout {
                        visible: backend.hasMap && (!window.narrowPlots || plotTabs.currentIndex === 1)
                        Layout.fillWidth: true; Layout.fillHeight: true; Layout.preferredWidth: 1
                        spacing: 6
                        Label { objectName: "historyCutTitle"; visible: !window.narrowPlots; text: "Measured cut — " + backend.state.fixed_axis + " = " + backend.cutCoordinateLabel; font.bold: true; Layout.fillWidth: true; color: Theme.text; elide: Text.ElideRight; ToolTip.text: backend.state.fixed_axis + " = " + backend.cutCoordinateExact; ToolTip.visible: cutTitleHover.hovered; HoverHandler { id: cutTitleHover } }
                        PlotPane {
                            objectName: "historyCutPlot"; darkMode: backend.dark
                            visible: backend.hasMap && (!window.narrowPlots || plotTabs.currentIndex === 1)
                            Layout.fillWidth: true; Layout.fillHeight: true
                            plotModel: backend.cutPlotModel; showAxisSelector: false; showChannelSelector: false; showLayoutSelector: false
                            showOverlayAxisSelector: false
                            showExport: false; exportEnabled: backend.cutReady
                            emptyText: backend.cutEmptyText
                        }
                        }
                    }
                    Rectangle {
                        visible: backend.emptyState.title.length > 0 && !backend.busy && (!backend.exportReady || backend.selectedCount === 0)
                        anchors.fill: parent; color: Theme.surface; radius: 6; border.color: Theme.border
                        ColumnLayout {
                            anchors.centerIn: parent; width: Math.min(parent.width - 40, 520); spacing: 12
                            Label { text: backend.emptyState.title; font.bold: true; font.pixelSize: 20; color: Theme.text; Layout.fillWidth: true; wrapMode: Text.Wrap; horizontalAlignment: Text.AlignHCenter }
                            Label { text: backend.emptyState.detail; color: Theme.muted; Layout.fillWidth: true; wrapMode: Text.Wrap; horizontalAlignment: Text.AlignHCenter }
                            ActionButton { Layout.alignment: Qt.AlignHCenter; visible: backend.emptyState.action.length > 0; text: backend.emptyState.action === "filters" ? "Clear filters" : "Browse folder…"; onClicked: backend.emptyState.action === "filters" ? backend.clearFilters() : window.chooseFolder() }
                        }
                    }
                    Rectangle {
                        visible: backend.busy; anchors.top: parent.top; anchors.horizontalCenter: parent.horizontalCenter
                        width: Math.min(parent.width - 20, 510); height: 48; color: Theme.surface; radius: 6; border.color: Theme.accent
                        RowLayout {
                            anchors.fill: parent; anchors.margins: 7
                            BusyIndicator { running: backend.busy; implicitWidth: 30; implicitHeight: 30 }
                            Label { text: backend.traceCount > 0 || backend.hasMap ? "Updating selection… Previous plot remains visible." : "Loading selected files and display settings…"; color: Theme.text; Layout.fillWidth: true; wrapMode: Text.Wrap }
                        }
                    }
                }
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true
            Label { Layout.fillWidth: true; text: backend.statusDetails.replace(/\n/g, " · "); elide: Text.ElideRight; color: Theme.muted; font.pixelSize: 12 }
            ActionButton { text: "Details (" + backend.statusDetails.split("\n").length + ")…"; visible: backend.statusDetails.length > 0; onClicked: detailsDialog.open() }
        }
    }
}
