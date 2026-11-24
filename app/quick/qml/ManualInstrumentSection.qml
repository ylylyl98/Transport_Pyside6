import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "NumberFormat.js" as NumberFormat

ColumnLayout {
    id: section
    required property var instruments
    Layout.fillWidth: true
    spacing: 10
    component GateReading: ColumnLayout {
        id: reading
        required property string caption
        required property string value
        required property string gateName
        property bool measured: true
        Layout.fillWidth: true
        Layout.preferredWidth: 0
        Layout.minimumWidth: 0
        Layout.alignment: Qt.AlignTop
        spacing: 2
        Label {
            text: reading.caption
            color: Theme.muted
            font.pointSize: Theme.captionPointSize
            wrapMode: Text.Wrap
            Layout.fillWidth: true
        }
        Label {
            text: reading.value
            color: reading.measured && text !== "—" ? Theme.accent : Theme.text
            font.bold: reading.measured
            font.pointSize: Theme.titlePointSize
            wrapMode: Text.WrapAnywhere
            Layout.fillWidth: true
            Accessible.name: reading.gateName + " " + reading.caption + " " + text
        }
    }
    Label { text: "Connect instruments and verify protection first. Gate ramps require idle, 2-wire voltage-source mode."; color: Theme.muted; wrapMode: Text.Wrap; Layout.fillWidth: true }
    RowLayout {
        Layout.fillWidth: true
        Label { text: "Step size (V)"; color: Theme.muted }
        InputField { text: String(section.instruments.manualStep); enabled: !section.instruments.busy; Layout.preferredWidth: 100; onEditingFinished: section.instruments.setManualStep(text); Accessible.name: "Manual gate step voltage" }
        Item { Layout.fillWidth: true }
    }
    Repeater {
        // Readback updates must preserve each gate's target editor.
        model: ["g1", "g2", "g3", "g4"]
        delegate: ColumnLayout {
            id: gate
            required property string modelData
            readonly property var device: section.instruments.devices.find(item => item.name === gate.modelData) || ({})
            Layout.fillWidth: true
            spacing: 6
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }
            RowLayout {
                Layout.fillWidth: true
                Label { text: gate.device.label; font.bold: true; color: Theme.text }
                Label { text: gate.device.connectionStatus; color: Theme.connectionColor(text); wrapMode: Text.Wrap; Layout.fillWidth: true }
                Label {
                    text: gate.device.readbackTime ? "Last read " + gate.device.readbackTime : "No readback"
                    color: Theme.muted
                    font.pointSize: Theme.captionPointSize
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: readings.implicitHeight + 12
                color: Theme.readOnlyFill
                RowLayout {
                    id: readings
                    objectName: "manualGateReadings_" + gate.modelData
                    anchors.fill: parent
                    anchors.margins: 6
                    spacing: 8
                    GateReading { caption: "Commanded V"; value: NumberFormat.quantity(gate.device.setVoltage, "V"); gateName: gate.device.label; measured: false }
                    GateReading { caption: "Measured V"; value: NumberFormat.quantity(gate.device.measuredVoltage, "V"); gateName: gate.device.label }
                    GateReading { caption: "Measured I"; value: NumberFormat.quantity(gate.device.current, "A"); gateName: gate.device.label }
                }
            }
            Label { visible: gate.device.connected; text: gate.device.mode === "ohm_4w" ? "4-wire Ohms" : gate.device.protectionApplied ? "Source protection verified" : "Source protection unverified"; color: gate.device.protectionApplied ? Theme.muted : Theme.warning; wrapMode: Text.Wrap; Layout.fillWidth: true }
            Label {
                visible: gate.device.connected && gate.device.mode !== "ohm_4w"
                text: "Limit " + NumberFormat.quantity(gate.device.maxVoltage, "V") + " / " + NumberFormat.quantity(gate.device.currentCompliance, "A") + " · compliance " + (!gate.device.connected || gate.device.complianceTripped === null ? "unknown" : gate.device.complianceTripped ? "TRIPPED" : "clear")
                color: gate.device.complianceTripped ? Theme.danger : Theme.muted; wrapMode: Text.Wrap; Layout.fillWidth: true
            }
            Flow {
                Layout.fillWidth: true
                spacing: 6
                ActionButton { id: gateControls; objectName: "manualGateControls_" + gate.modelData; text: (checked ? "− " : "+ ") + gate.device.label + " controls"; checkable: true }
                ActionButton { text: "Read back"; Accessible.name: gate.device.label + ": read voltage and current"; enabled: gate.device.canRead; onClicked: section.instruments.command("read", {device: gate.device.name}) }
                ActionButton { text: "Ramp to 0 V"; Accessible.name: gate.device.label + ": ramp voltage to zero"; enabled: gate.device.canZero; onClicked: section.instruments.command("ramp", {device: gate.device.name, target: 0}) }
            }
            RowLayout {
                visible: gateControls.checked
                Layout.fillWidth: true
                Label { text: "Target (V)"; color: Theme.muted }
                InputField {
                    id: targetInput
                    objectName: "manualGateTarget_" + gate.modelData
                    property int editRevision: 0
                    readonly property string confirmedVoltage: gate.device.setVoltage === "—" ? "" : (gate.device.setVoltage || "")
                    onConfirmedVoltageChanged: if (editRevision === 0) text = confirmedVoltage
                    onTextEdited: ++editRevision
                    placeholderText: "Target (V)"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 60
                    Accessible.name: gate.device.label + " target voltage"
                    Connections {
                        target: section.instruments
                        function onGateTargetConfirmed(name, revision, voltage) {
                            if (name === gate.modelData && revision === targetInput.editRevision) {
                                targetInput.editRevision = 0
                                targetInput.text = voltage
                            }
                        }
                    }
                }
                ActionButton {
                    objectName: "manualGateRamp_" + gate.modelData
                    tone: "primary"
                    text: "Ramp to target"
                    Accessible.name: gate.device.label + ": ramp to target voltage"
                    enabled: gate.device.canRamp && targetInput.text.trim().length > 0
                    onClicked: section.instruments.command("ramp", {device: gate.device.name, target: targetInput.text, editRevision: targetInput.editRevision})
                }
            }
            Flow {
                visible: gateControls.checked
                Layout.fillWidth: true; spacing: 6
                ActionButton { text: "−" + section.instruments.manualStep + " V"; Accessible.name: gate.device.label + ": decrease voltage by " + section.instruments.manualStep + " V"; enabled: gate.device.canRamp; onClicked: section.instruments.command("step", {device: gate.device.name, delta: -section.instruments.manualStep}) }
                ActionButton { text: "+" + section.instruments.manualStep + " V"; Accessible.name: gate.device.label + ": increase voltage by " + section.instruments.manualStep + " V"; enabled: gate.device.canRamp; onClicked: section.instruments.command("step", {device: gate.device.name, delta: section.instruments.manualStep}) }
            }
            Label { text: gate.device.reconnect ? "Address or mode changed — reconnect" : gate.device.detail; visible: text.length > 0; color: Theme.muted; wrapMode: Text.Wrap; Layout.fillWidth: true }
            Label { text: gate.device.readbackError; visible: text.length > 0; color: Theme.danger; wrapMode: Text.Wrap; Layout.fillWidth: true }
        }
    }
    ColumnLayout {
        Layout.fillWidth: true; spacing: 6
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }
        ActionButton { id: daqControls; objectName: "manualDaqControls"; text: (checked ? "- " : "+ ") + "DAQ analog output controls"; checkable: true; Layout.fillWidth: true }
        Repeater {
            model: section.instruments.daqOutputs
            delegate: Label { required property var modelData; text: "AO" + modelData.channel + ": commanded " + NumberFormat.quantity(modelData.commanded, "V") + " · measured " + NumberFormat.quantity(modelData.measured, "V") + (modelData.error ? "\n" + modelData.error : ""); wrapMode: Text.Wrap; Layout.fillWidth: true; color: modelData.error ? Theme.danger : Theme.muted }
        }
        RowLayout {
            Layout.fillWidth: true
            Label { text: "Channel"; color: Theme.muted }
            InputField { id: aoChannel; text: "0"; Layout.preferredWidth: 44; Accessible.name: "DAQ output channel" }
            Label { visible: daqControls.checked; text: "Target (V)"; color: Theme.muted }
            InputField { id: aoTarget; visible: daqControls.checked; text: "0"; placeholderText: "Target (V)"; Layout.fillWidth: true; Layout.minimumWidth: 60; Accessible.name: "DAQ output target voltage" }
            ActionButton { text: "Ramp AO to 0 V"; enabled: !section.instruments.busy; onClicked: section.instruments.command("daq", {channel: aoChannel.text, target: 0}) }
        }
        Flow {
            visible: daqControls.checked
            Layout.fillWidth: true; spacing: 6
            ActionButton { tone: "primary"; text: "Ramp AO to target"; enabled: !section.instruments.busy; onClicked: section.instruments.command("daq", {channel: aoChannel.text, target: aoTarget.text}) }
        }
    }
    ColumnLayout {
        Layout.fillWidth: true; spacing: 6
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }
        ActionButton { id: wavelengthControls; objectName: "manualWavelengthControls"; text: (checked ? "- " : "+ ") + "Monochromator wavelength"; checkable: true; Layout.fillWidth: true }
        RowLayout {
            visible: wavelengthControls.checked
            Layout.fillWidth: true
            InputField { id: wavelength; text: "550"; Layout.fillWidth: true; Accessible.name: "Monochromator wavelength" }
            ActionButton { tone: "primary"; text: "Set wavelength"; enabled: !section.instruments.busy; onClicked: section.instruments.command("wavelength", {target: wavelength.text}) }
        }
    }
    ColumnLayout {
        Layout.fillWidth: true; spacing: 6
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.border }
        Label { text: "Other instrument connections"; font.bold: true; color: Theme.text; Layout.fillWidth: true }
        Repeater {
            model: section.instruments.devices.filter(item => ["g1", "g2", "g3", "g4"].indexOf(item.name) < 0)
            delegate: Label { required property var modelData; text: modelData.label + " · " + modelData.state + (modelData.reconnect ? " · reconnect required" : "") + (modelData.detail ? " · " + modelData.detail : ""); wrapMode: Text.Wrap; color: Theme.muted; Layout.fillWidth: true }
        }
    }
}
