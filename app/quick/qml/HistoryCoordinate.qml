import QtQuick
import QtQuick.Controls

InputField {
    id: control
    required property var backend
    objectName: "historyCutCoordinate"
    selectByMouse: true
    property bool dirty: false
    readonly property string coordinateIdentity: JSON.stringify([backend.folder, backend.currentType, backend.state.primary_path, backend.state.fixed_axis])
    onCoordinateIdentityChanged: {
        dirty = false; invalid = false
        Qt.callLater(syncText)
    }
    function syncText() {
        if (!dirty) text = activeFocus ? backend.cutCoordinateExact : backend.cutCoordinateLabel
    }
    onActiveFocusChanged: syncText()
    Component.onCompleted: syncText()
    onTextEdited: {
        dirty = true
        invalid = false
    }
    onAccepted: {
        if (!dirty) return
        const value = text.trim()
        if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(value) || !isFinite(Number(value))) {
            invalid = true
            return
        }
        dirty = false; invalid = false
        backend.setOption("fixed_value", value)
        syncText()
    }
    Keys.onEscapePressed: {
        dirty = false; invalid = false
        syncText()
    }
    Connections {
        target: control.backend
        function onChanged() { Qt.callLater(control.syncText) }
    }
    Accessible.name: "Exact measured cut coordinate"
    Accessible.description: invalid ? "Enter a finite coordinate, then press Enter" : "Full precision is shown while editing. Press Enter to apply."
    ToolTip.text: invalid ? "Enter a finite coordinate" : backend.cutCoordinateExact
    ToolTip.visible: hovered
}
