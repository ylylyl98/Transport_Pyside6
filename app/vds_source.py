"""Display label versus stored value for the Vds / bias source choice.

The stored value (recipes, settings, CSV metadata, engine comparisons) stays
"Keithley 2400" for compatibility with older versions; only the text shown to
the user is the model-neutral "Keithley".
"""
from __future__ import annotations

KEITHLEY_VDS_SOURCE = "Keithley 2400"
KEITHLEY_VDS_LABEL = "Keithley"

_VALUE_PROPERTY = "storedValueCombo"


def vds_source_label(value) -> str:
    """Text shown to the user for a stored Vds source value."""
    text = str(value)
    return KEITHLEY_VDS_LABEL if text == KEITHLEY_VDS_SOURCE else text


def vds_source_value(text) -> str:
    """Stored value for a displayed label or a legacy stored value."""
    text = str(text)
    return KEITHLEY_VDS_SOURCE if text in (KEITHLEY_VDS_LABEL, KEITHLEY_VDS_SOURCE) else text


def populate_vds_source_combo(combo, values) -> None:
    """Fill ``combo`` from stored values, showing display labels.

    The caller is responsible for blocking signals and for restoring selection.
    """
    combo.clear()
    for value in values:
        combo.addItem(vds_source_label(value), value)
    combo.setProperty(_VALUE_PROPERTY, True)


def is_value_combo(combo) -> bool:
    return bool(combo.property(_VALUE_PROPERTY))


def combo_value(combo) -> str:
    """Stored value of the current item (plain text for ordinary combos)."""
    if is_value_combo(combo):
        data = combo.currentData()
        if data is not None:
            return str(data)
    return combo.currentText()


def select_combo_value(combo, value) -> bool:
    """Select the item for a stored or displayed value; False if absent."""
    value = str(value)
    if is_value_combo(combo):
        index = combo.findData(vds_source_value(value))
    else:
        index = combo.findText(value)
    if index < 0:
        return False
    combo.setCurrentIndex(index)
    return True
