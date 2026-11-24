import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "NumberFormat.js" as NumberFormat

Frame {
    id: root
    required property var backend
    required property string axis
    required property string label
    property bool inlineBounds: false
    property bool compactLayout: false
    property bool reversible: inlineBounds
    property var range: backend.rangeState[axis]
    readonly property string editHint: inlineBounds && range.auto ? "Apply an edit to turn Auto off." : ""
    readonly property string rangeIdentity: backend.currentType + ":" + backend.hasMap + ":"
                                            + (range.coordinate || (axis === "y" ? backend.rangeChannel : range.signal || ""))
    onRangeIdentityChanged: if (lower && upper) {
        lower.dirty = false; upper.dirty = false
        // A new channel owns a different value even if the field keeps focus.
        Qt.callLater(function() {
            lower.text = lower.activeFocus ? String(root.range.bounds[0]) : NumberFormat.compact(root.range.bounds[0])
            upper.text = upper.activeFocus ? String(root.range.bounds[1]) : NumberFormat.compact(root.range.bounds[1])
        })
    }
    padding: inlineBounds ? 5 : 0
    background: Rectangle {
        visible: root.inlineBounds
        color: Theme.surface
        border.color: Theme.border
        radius: 4
    }
    function apply(automatic) {
        backend.setRange(axis, automatic,
                         lower.dirty ? lower.text : String(root.range.bounds[0]),
                         upper.dirty ? upper.text : String(root.range.bounds[1]))
        if (!root.range.error) { lower.dirty = false; upper.dirty = false; syncValues() }
    }
    function changeMode(automatic) {
        lower.dirty = false
        upper.dirty = false
        apply(automatic)
        syncValues(true)
    }
    function finishEdit() {
        if (!inlineBounds || backend.exportReady)
            apply(!inlineBounds && mode.currentIndex === 0)
    }
    function cancelEdits(event) {
        event.accepted = inlineBounds && (lower.dirty || upper.dirty || range.error.length > 0)
        if (!event.accepted) return
        lower.dirty = false
        upper.dirty = false
        if (range.error) apply(range.auto)
        syncValues(true)
    }
    function syncValues(force) {
        if (root.range.error && !root.inlineBounds) return
        const refreshFocused = force || (root.inlineBounds && root.range.auto)
        syncBound(lower, 0, refreshFocused)
        syncBound(upper, 1, refreshFocused)
    }
    function syncBound(field, index, refreshFocused) {
        if (field.dirty || (field.activeFocus && !refreshFocused)) return
        const value = field.activeFocus ? String(range.bounds[index]) : NumberFormat.compact(range.bounds[index])
        if (field.text !== value) field.text = value
    }
    function boundTooltip(index) {
        const value = String(range.bounds[index])
        return editHint ? value + "\n" + editHint : value
    }
    Component.onCompleted: syncValues()
    contentItem: ColumnLayout {
        id: body
        spacing: 2
        RowLayout {
            id: header
            visible: root.inlineBounds
            Layout.fillWidth: true
            spacing: 4
            Label {
                objectName: root.inlineBounds ? "historyRange_" + root.axis + "_heading" : ""
                Layout.fillWidth: true
                text: root.label + (root.range.unit ? " (" + root.range.unit + ")" : "")
                color: Theme.text
                elide: Text.ElideRight
                ToolTip.text: root.range.title; ToolTip.visible: inlineLabelHover.hovered
                HoverHandler { id: inlineLabelHover }
            }
            StateCheckBox {
                objectName: root.inlineBounds ? "historyRange_" + root.axis + "_auto" : ""
                text: "Auto"
                leftPadding: 0; rightPadding: 0; spacing: 4
                // Let a mouse click apply the active draft before focus loss can change Auto.
                focusPolicy: Qt.TabFocus
                checked: root.range.auto
                nextCheckState: function() {
                    if (root.range.auto) root.apply(false)
                    else root.changeMode(true)
                    return root.range.auto ? Qt.Checked : Qt.Unchecked
                }
                Accessible.name: "Automatic " + root.label + " range"
                Accessible.description: "Check to fit the data. Uncheck to keep the current bounds."
                ToolTip.text: Accessible.description
                ToolTip.visible: hovered
            }
        }
        RowLayout {
            id: fields
            Layout.fillWidth: true
            spacing: 4
            Label {
                visible: !root.inlineBounds
                Layout.preferredWidth: 128
                text: root.label + (root.range.unit ? " (" + root.range.unit + ")" : "")
                color: Theme.text
                wrapMode: Text.Wrap
                ToolTip.text: root.range.title; ToolTip.visible: labelHover.hovered
                HoverHandler { id: labelHover }
            }
            SelectBox {
                id: mode
                objectName: root.inlineBounds ? "" : "historyRange_" + root.axis + "_mode"
                visible: !root.inlineBounds
                model: ["Auto", "Fixed"]
                currentIndex: root.range.auto ? 0 : 1; implicitWidth: 88
                onActivated: index => root.changeMode(index === 0)
                Accessible.name: root.label + " range mode"
            }
            InputField {
                id: lower; objectName: "historyRange_" + root.axis + "_lower"; implicitWidth: 104
                Layout.fillWidth: root.inlineBounds
                Layout.maximumWidth: 104
                visible: root.inlineBounds || mode.currentIndex === 1
                enabled: visible
                invalid: Boolean(root.range.error)
                property bool dirty: false
                selectByMouse: true
                onTextEdited: dirty = true
                onActiveFocusChanged: if (activeFocus && !dirty) text = String(root.range.bounds[0]); else if (!activeFocus && !dirty) root.syncValues()
                onEditingFinished: if (dirty) root.finishEdit()
                Keys.onEscapePressed: event => root.cancelEdits(event)
                Accessible.name: root.label + " lower bound"
                Accessible.description: root.range.error || root.editHint
                ToolTip.text: root.boundTooltip(0); ToolTip.visible: hovered
            }
            Label {
                text: "to"
                visible: root.inlineBounds || mode.currentIndex === 1
            }
            InputField {
                id: upper; objectName: "historyRange_" + root.axis + "_upper"; implicitWidth: 104
                Layout.fillWidth: root.inlineBounds
                Layout.maximumWidth: 104
                visible: root.inlineBounds || mode.currentIndex === 1
                enabled: visible
                invalid: Boolean(root.range.error)
                property bool dirty: false
                selectByMouse: true
                onTextEdited: dirty = true
                onActiveFocusChanged: if (activeFocus && !dirty) text = String(root.range.bounds[1]); else if (!activeFocus && !dirty) root.syncValues()
                onEditingFinished: if (dirty) root.finishEdit()
                Keys.onEscapePressed: event => root.cancelEdits(event)
                Accessible.name: root.label + " upper bound"
                Accessible.description: root.range.error || root.editHint
                ToolTip.text: root.boundTooltip(1); ToolTip.visible: hovered
            }
        }
        StateCheckBox {
            parent: root.inlineBounds && !root.compactLayout ? header : body
            objectName: root.reversible ? "historyRange_" + root.axis + "_reverse" : ""
            visible: root.reversible
            text: "Reverse"
            leftPadding: 0; rightPadding: 0; spacing: 4
            checked: root.range.reversed === true
            onClicked: root.backend.setRangeReversed(root.axis, checked)
            Accessible.name: "Reverse " + root.label
            ToolTip.text: "Reverse " + root.label
            ToolTip.visible: hovered
        }
        Label {
            visible: root.range.error.length > 0
            Layout.fillWidth: true; Layout.maximumWidth: 340
            text: root.label + ": " + root.range.error
            color: Theme.danger; wrapMode: Text.Wrap
            Accessible.name: text
        }
    }
    Connections {
        target: root.backend
        function onRangeChanged() { root.syncValues() }
    }
}
