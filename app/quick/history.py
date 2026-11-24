"""Read-only Qt Quick analysis backend. No widgets or acquisition imports.

One worker lane owns both caches; generation/revision tickets prevent an old
folder or selection from publishing data. Exports use the published arrays.
"""
from __future__ import annotations

import copy
from collections import Counter
import hashlib
import json
import os
from pathlib import Path

import numpy as np
from PySide6 import QtCore

from app.curve_cache import SnapshotCache
from app.curve_history import (MEASUREMENT_TYPES, SIGNAL_COLUMNS, X_COLUMNS,
                               comparison_traces, discover_history, cached_csv_snapshot)
from app.curve_map import infer_map_axes, map_comparison
from app.curve_normalization import normalize_traces, comparison_y_label
from app.plot_export_labels import comparison_labels, conditions
from app.settings import get_app_settings
from app.ui.png_export_process import PngExportProcess
from app.quick.plot import MAP_REVERSAL_KEYS, PlotModel
from app.quick.history_choices import resolve_choices


_COLOR_REVERSED = MAP_REVERSAL_KEYS["color"]
_MAP_COLOR_KEYS = ("clim", "clim_auto", "cmap", _COLOR_REVERSED)
_MAP_AXIS_KEYS = ("map_xlim", "map_ylim", MAP_REVERSAL_KEYS["x"], MAP_REVERSAL_KEYS["y"])
_MAP_VIEW_KEYS = (*_MAP_AXIS_KEYS, *_MAP_COLOR_KEYS)
_COLOR_PROFILES = "map_colors_by_signal"
_CUT_RANGE_AXES = ("cut_y", "cut_y2")
_CUT_Y_VIEWS = "cut_y_views"
_CUT_RANGE_PROFILES = "cut_ranges_by_normalization"


def _defaults(kind):
    return {"x": {"vds_sweep": "Vds", "gate_scan": "Doping", "map_2d": "Vtg",
                  "bfield_gate_scan": "Doping", "bfield_transport": "B_measured_T",
                  "photocurrent": "Wavelength"}[kind], "signal": "Ids_DC", "signal_explicit": False, "direction": "All",
            "normalization": "raw", "map_y": "Vbg", "fixed_axis": "", "fixed_value": None,
            "pass": "All rows", "primary_path": "", "auto_axes": True, "legend": True,
            "four_channels": False, "range_channel": "",
            **({_COLOR_PROFILES: {}, "cut_signal_y1": "", "cut_signal_y2": "", _CUT_RANGE_PROFILES: {}}
               if kind == "map_2d" else {"cmap": "RdBu_r"})}


def _map_color_settings(view):
    fixed_bounds = None if view.get("clim_auto", False) else view.get("clim")
    return {"cmap": view.get("cmap", "RdBu_r"), _COLOR_REVERSED: view.get(_COLOR_REVERSED, False),
            "clim_auto": fixed_bounds is None, "clim": fixed_bounds}


def _valid_cut_limits(item):
    if not isinstance(item, dict):
        return False
    bounds, manual = item.get("ylim"), item.get("manual_y", [True])
    return (isinstance(bounds, (list, tuple)) and len(bounds) == 2
            and all(isinstance(value, (int, float)) and np.isfinite(value) for value in bounds)
            and bounds[0] < bounds[1] and isinstance(manual, (list, tuple)) and len(manual) == 1
            and isinstance(manual[0], bool))


def _left_cut_signal(view):
    return view.get("cut_signal_y1") or view.get("signal", "")


def _loaded_view(kind, saved_view):
    view = {**_defaults(kind), **saved_view}
    if "signal" in saved_view and "signal_explicit" not in saved_view:
        view["signal_explicit"] = True
    if kind == "map_2d":
        view[_COLOR_PROFILES] = dict(view[_COLOR_PROFILES] or {})
        profiles = view[_CUT_RANGE_PROFILES]
        view[_CUT_RANGE_PROFILES] = {}
        if isinstance(profiles, dict):
            for mode, profile in profiles.items():
                if isinstance(profile, dict):
                    view[_CUT_RANGE_PROFILES][mode] = {channel: item for channel, item in profile.items()
                                                       if _valid_cut_limits(item)}
        saved_cut = view.pop(_CUT_Y_VIEWS, None)
        if isinstance(saved_cut, dict):
            view[_CUT_RANGE_PROFILES][view["normalization"]] = {channel: item for channel, item in saved_cut.items()
                                                             if _valid_cut_limits(item)}
        for key in ("cut_signal_y1", "cut_signal_y2"):
            if view[key] not in SIGNAL_COLUMNS:
                view[key] = ""
        if not view[_CUT_RANGE_PROFILES] and _valid_cut_limits(view):
            view[_CUT_RANGE_PROFILES][view["normalization"]] = {
                _left_cut_signal(view): {"ylim": view["ylim"], "manual_y": view.get("manual_y", [True])}}
        if any(key in saved_view for key in _MAP_COLOR_KEYS):
            view[_COLOR_PROFILES][view["signal"]] = _map_color_settings(saved_view)
            for key in _MAP_COLOR_KEYS:
                view.pop(key, None)
    return view


def _trace_snapshot(trace):
    x, y = trace.x.copy(), trace.y.copy()
    x.setflags(write=False)
    y.setflags(write=False)
    return {"path": str(trace.path), "x": x, "y": y, "direction": trace.direction,
            "condition": trace.condition, "reversal_warning": trace.reversal_warning.copy(),
            "quality_warning": list(trace.quality_warning), "x_name": trace.x_name}


def _plot_rows(records, traces, channel=""):
    labels = comparison_labels(records, traces)
    return [{**trace, "channel": channel, "label": " · ".join(dict.fromkeys(label.split(" · ")))}
            for trace, label in zip(traces, labels)]


def _map_cut_series(records, map_result, view, signal, cache):
    primary = map_result.primary
    result = map_result
    if signal != view["signal"]:
        result = map_comparison(records, primary.x_name, primary.y_name, signal, view["direction"], view["pass"],
                                str(primary.path), map_result.fixed_axis, map_result.fixed_value, cache)
    warnings = [f"{signal}: {message}" for message in result.warnings]
    if result.primary and result.primary.path == primary.path:
        return result.traces, result.primary.signal_unit, warnings
    warnings.append(f"{signal}: no data for this signal in the primary map")
    return [], "", warnings


def _index_display(folder, header_cache, previous_rows=None):
    """Prepare display metadata on the serial worker, away from key events."""
    records, warnings = discover_history(folder, header_cache)
    previous_rows = previous_rows or {}
    rows = {}
    for record in records:
        path = str(record.path)
        cached = previous_rows.get(path)
        rows[path] = cached if cached is not None and cached[0] is record else (record, HistoryBackend._file_row(record))
    # The discovery cache includes both CSV and sidecar stats. Reuse that key
    # instead of serializing every saved instrument snapshot on every poll.
    signature = tuple((str(r.path), header_cache[r.path][0]) for r in records)
    return records, warnings, rows, signature


def _read_display(records, view, kind, cache, *, resolve_options=True):
    """Runs only on the serial worker, reusing the established parsers."""
    choices = resolve_choices(records, view, kind, cache) if resolve_options else None
    if choices is not None:
        view = choices["view"]
        if kind == "bfield_transport" and view.get("layout") in ("overlay", "two"):
            available = choices["signals"]
            pair = [c for c in view.get("overlay_channels", []) if c in available]
            pair = list(dict.fromkeys(pair + available))[:2]
            if len(pair) == 2:
                view = {**view, "overlay_channels": pair, "signal": pair[0]}
            else:
                view = {**view, "layout": "single", "four_channels": False}
    overlay = view.get("layout") in ("overlay", "two")
    if (overlay or view.get("four_channels")) and (kind != "map_2d" or view["map_y"] == "None (1D)"):
        panels, panel_traces = {}, {}
        order = view.get("overlay_channels", []) if overlay else view["channel_order"]
        if overlay:
            view = {**view, "signal": order[0], "channel_order": list(order), "four_channels": False}
        for channel in order:
            panel_view = {**view, **view.get("channel_views", {}).get(channel, {}),
                          "signal": channel, "four_channels": False, "layout": "single", "auto_axes": False}
            panels[channel], panel_traces[channel], _ = _read_display(records if channel else [], panel_view, kind, cache, resolve_options=False)
            if not channel:
                panels[channel]["warnings"] = ["No channel assigned to this panel"]
        selected = view["signal"] if view["signal"] in panels else next(iter(panels))
        snapshot = {**panels[selected], "signal": selected, "view": view, "panels": panels}
        snapshot["records"] = list({r["path"]: r for p in panels.values() for r in p["records"]}.values())
        if overlay and not snapshot["x_unit"]:
            snapshot["x_unit"] = next((p["x_unit"] for p in panels.values() if p["x_unit"]), "")
        snapshot["warnings"] = [f"{c}: {w}" for c, p in panels.items() for w in p["warnings"]]
        if overlay:
            snapshot["warnings"].extend(f"{channel}: No data for this channel" for channel, panel in panels.items()
                                        if not panel["traces"] and not panel["warnings"])
        if choices is not None:
            snapshot["choices"] = choices
            choice_warnings = choices["warnings"]
            if overlay:
                choice_warnings = [w for w in choice_warnings if not w.startswith(f"Signal {order[0]} is unavailable") ]
            snapshot["warnings"].extend(choice_warnings)
        return snapshot, panel_traces[selected], None
    primary = secondary = None
    secondary_traces = []
    cut_signal = left_unit = ""
    actual = dict(view)
    if kind == "map_2d" and view["auto_axes"] and records and choices is None:
        record = next((r for r in records if str(r.path) == view["primary_path"]), records[0])
        axes = infer_map_axes(record)
        if axes is None:
            axes = cache.get(("axes", str(record.path), record.fingerprint),
                             lambda: infer_map_axes(record, cached_csv_snapshot(record.path, cache, record.fingerprint)))
        if axes:
            actual.update(x=axes[0], map_y=axes[1])
    view = actual
    if kind == "map_2d" and view["map_y"] != "None (1D)":
        result = map_comparison(records, view["x"], view["map_y"], view["signal"],
                                view["direction"], view["pass"], view["primary_path"],
                                view["fixed_axis"], view["fixed_value"], cache, view["auto_axes"])
        primary, traces, warnings = result
        if primary:
            actual.update(x=primary.x_name, map_y=primary.y_name,
                          primary_path=str(primary.path), fixed_axis=result.fixed_axis,
                          fixed_value=result.fixed_value)
            cut_signal = _left_cut_signal(actual)
            left_unit = primary.signal_unit
            signal_y2 = actual.get("cut_signal_y2", "")
            if signal_y2 == cut_signal:
                signal_y2 = ""
                actual["cut_signal_y2"] = ""
            if cut_signal != actual["signal"]:
                traces, left_unit, cut_warnings = _map_cut_series(records, result, view, cut_signal, cache)
                warnings = ([f"{primary.path.name}: {message}" for message in primary.warnings]
                            if signal_y2 != actual["signal"] else []) + cut_warnings
            if signal_y2:
                secondary_traces, right_unit, cut_warnings = _map_cut_series(records, result, view, signal_y2, cache)
                warnings.extend(cut_warnings)
                secondary_traces = normalize_traces(secondary_traces, view["normalization"])
                x_unit = primary.x_unit if result.fixed_axis == primary.y_name else primary.y_unit
                secondary = {"signal": signal_y2, "x_unit": x_unit,
                             "y_unit": right_unit if view["normalization"] == "raw" else "",
                             "traces": [_trace_snapshot(trace) for trace in secondary_traces]}
    else:
        traces, warnings = comparison_traces(records, view["x"], view["signal"], view["direction"], cache)
    traces = normalize_traces(traces, view["normalization"])
    displayed = [*traces, *secondary_traces]
    paths = {str(t.path) for t in displayed}
    if primary:
        paths.add(str(primary.path))
    exported = []
    measured = {str(t.path): t.saved_conditions for t in displayed}
    if primary:
        measured[str(primary.path)] = primary.saved_conditions
    for r in records:
        if str(r.path) in paths:
            exported.append({"path": str(r.path), "created_at": r.created_at, "status": r.status,
                             "fingerprint": list(r.fingerprint),
                             "metadata": {**copy.deepcopy(r.metadata), "csv_conditions": measured.get(str(r.path), {})}})
    x_name = (primary.x_name if actual["fixed_axis"] == primary.y_name else primary.y_name) if primary else view["x"]
    snapshot = {"mode": "map" if primary else "curve", "kind": kind, "signal": view["signal"],
                "x_name": x_name, "x_unit": traces[0].x_unit if traces else
                (primary.x_unit if x_name == primary.x_name else primary.y_unit) if primary else "",
                "y_unit": traces[0].y_unit if traces else left_unit if view["normalization"] == "raw" else "",
                "records": exported, "traces": [_trace_snapshot(t) for t in traces],
                "warnings": list(warnings), "view": actual,
                "_coverage_paths": sorted({str(t.path) for t in displayed if np.any(np.isfinite(t.x) & np.isfinite(t.y))})}
    if secondary is not None:
        secondary["x_name"] = x_name
        snapshot["cut_secondary"] = secondary
    if primary:
        snapshot["cut_signal"] = cut_signal
        snapshot["map"] = {"path": str(primary.path), "x_name": primary.x_name, "y_name": primary.y_name,
                           "x_unit": primary.x_unit, "y_unit": primary.y_unit, "signal_unit": primary.signal_unit,
                           "x": primary.x.copy(), "y": primary.y.copy(), "z": primary.z.copy()}
    # Export serialization can run concurrently; nobody may mutate published data.
    if primary:
        for key in ("x", "y", "z"):
            snapshot["map"][key].setflags(write=False)
    if choices is not None:
        snapshot["choices"] = choices
        snapshot["warnings"].extend(choices["warnings"])
    return snapshot, traces, primary


class _WorkerSignals(QtCore.QObject):
    done = QtCore.Signal(str, object, object, str)


class _Worker(QtCore.QRunnable):
    def __init__(self, lane, ticket, function, signals):
        super().__init__()
        self.lane, self.ticket, self.function, self.signals = lane, ticket, function, signals

    def run(self):
        try:
            self.signals.done.emit(self.lane, self.ticket, self.function(), "")
        except Exception as exc:
            self.signals.done.emit(self.lane, self.ticket, None, str(exc))


class HistoryFileModel(QtCore.QAbstractListModel):
    """Keep file delegates alive when only selection or metadata changes."""
    RowRole = QtCore.Qt.ItemDataRole.UserRole + 1

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []

    def rowCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def roleNames(self):
        return {self.RowRole: b"modelData"}

    def data(self, index, role=QtCore.Qt.ItemDataRole.DisplayRole):
        return self.rows[index.row()] if index.isValid() and 0 <= index.row() < len(self.rows) and role in (self.RowRole, QtCore.Qt.ItemDataRole.DisplayRole) else None

    def replace(self, rows):
        if [row["path"] for row in rows] == [row["path"] for row in self.rows]:
            for i, (previous, current) in enumerate(zip(self.rows, rows)):
                if previous != current:
                    self.rows[i] = current
                    index = self.index(i, 0)
                    self.dataChanged.emit(index, index, [self.RowRole])
        else:
            self.beginResetModel()
            self.rows = list(rows)
            self.endResetModel()


class HistoryBackend(QtCore.QObject):
    changed = QtCore.Signal()
    searchChanged = QtCore.Signal()
    rangeChanged = QtCore.Signal()
    filesChanged = QtCore.Signal()
    busyChanged = QtCore.Signal()
    focusRequested = QtCore.Signal()
    closeRequested = QtCore.Signal()
    reloadRequested = QtCore.Signal()
    event = QtCore.Signal(object)

    def __init__(self, folder, parent=None, settings=None, exporter=None, autostart=True):
        super().__init__(parent)
        self._folder = Path(folder).expanduser().absolute()
        self._current_folder = self._folder
        self._follow = True
        self._settings = settings if settings is not None else get_app_settings()
        self._dark = self._settings.value("quick/theme/dark", False, type=bool)
        self._records, self._files = [], []
        self._file_model = HistoryFileModel(self)
        self._selection_cache = (None, [])
        self._catalog_cache = (None, {})
        self._ui_cache = {}
        self.changed.connect(self._ui_cache.clear)
        self.filesChanged.connect(self._ui_cache.clear)
        self._available = dict(signals=[], axes=[], note="Select saved files to see available signals and coordinates.")
        self._file_rows = {}
        self._kind = "vds_sweep"
        self._views = {k: _defaults(k) for k in MEASUREMENT_TYPES}
        self._checked = {k: set() for k in MEASUREMENT_TYPES}
        self._search, self._date, self._scroll = "", "All dates", 0.0
        self._expanded = False
        self._status, self._snapshot = "", None
        self._index_warnings = []
        self._range_errors = {axis: "" for axis in ("x", "y", "color", *_CUT_RANGE_AXES)}
        self._restore_warning = ""
        self._generation, self._revision = 0, 0
        self._index_active = self._plot_active = False
        self._index_visible = False
        self._index_pending = self._plot_pending = False
        self._closed = False
        self._reload_closing = False
        self._header_cache = {}
        self._cache = SnapshotCache(64 * 1024 * 1024)
        self._pool = QtCore.QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._plot_dispatch = QtCore.QTimer(self)
        self._plot_dispatch.setSingleShot(True)
        self._plot_dispatch.timeout.connect(self._dispatch_plot)
        self._signals = _WorkerSignals(self)
        self._signals.done.connect(self._finished, QtCore.Qt.ConnectionType.QueuedConnection)
        self._plot = PlotModel(self)
        self._cut = PlotModel(self)
        self._exporter = exporter or PngExportProcess(self)
        self._exporter.completed.connect(self._export_finished)
        self._export_job = None
        self._deckcraft = None
        self._restore_limits = None
        self._last_signature = None
        self._layout = {"width": 1380, "height": 900, "x": 80, "y": 60, "fileWidth": 350, "cutHeight": 280}
        try:
            self._layout.update(json.loads(self._settings.value("quick_history/layout", "{}")))
        except (ValueError, TypeError):
            pass
        self._publishing = False
        self.changed.connect(self.rangeChanged.emit)
        self._view_save_timer = QtCore.QTimer(self)
        self._view_save_timer.setSingleShot(True)
        self._view_save_timer.setInterval(150)
        self._view_save_timer.timeout.connect(self.save_state)
        self._search_timer = QtCore.QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(150)
        self._search_timer.timeout.connect(self._apply_search)
        self._load_state()
        self._plot.viewChanged.connect(self._remember_plot_view)
        self._cut.viewChanged.connect(self._remember_plot_view)
        self._plot.cutRequested.connect(self._map_clicked)
        self._timer = QtCore.QTimer(self)
        self._auto_refresh = autostart
        # User switch: pause background polling (e.g. while a measurement is
        # still appending) and keep the displayed preview until Refresh/F5.
        self._live_refresh = self._settings.value("quick_history/auto_refresh", True, type=bool)
        self._timer.setSingleShot(True)
        self._timer.setInterval(4000)
        self._timer.timeout.connect(self._automatic_refresh)
        if autostart:
            QtCore.QTimer.singleShot(0, self.refresh)

    folder = QtCore.Property(str, lambda s: str(s._folder), notify=changed)
    deckCraftEnabled = QtCore.Property(bool, lambda s: s._deckcraft is not None, notify=changed)
    following = QtCore.Property(bool, lambda s: s._follow, notify=changed)
    dark = QtCore.Property(bool, lambda s: s._dark, notify=changed)
    autoRefresh = QtCore.Property(bool, lambda s: s._live_refresh, notify=changed)
    measurementTypes = QtCore.Property("QVariantList", lambda s: [{"key": k, "label": v} for k, v in MEASUREMENT_TYPES.items()], constant=True)
    currentType = QtCore.Property(str, lambda s: s._kind, notify=changed)
    files = QtCore.Property("QVariantList", lambda s: s._files, notify=filesChanged)
    fileModel = QtCore.Property(QtCore.QObject, lambda s: s._file_model, constant=True)
    state = QtCore.Property("QVariantMap", lambda s: {k: v for k, v in s._views[s._kind].items()
                                                      if k not in (_COLOR_PROFILES, _CUT_RANGE_PROFILES)}, notify=changed)
    search = QtCore.Property(str, lambda s: s._search, notify=searchChanged)
    date = QtCore.Property(str, lambda s: s._date, notify=changed)
    dates = QtCore.Property("QVariantList", lambda s: ["All dates"] + s._catalog()["dates"][s._kind], notify=changed)
    scrollPosition = QtCore.Property(float, lambda s: s._scroll, notify=changed)
    expanded = QtCore.Property(bool, lambda s: s._expanded, notify=changed)
    status = QtCore.Property(str, lambda s: s.statusDetails, notify=changed)
    statusDetails = QtCore.Property(str, lambda s: "\n".join(dict.fromkeys([*s._index_warnings, *s._status.splitlines()])), notify=changed)
    selectedCount = QtCore.Property(int, lambda s: len(s._selected()), notify=changed)
    typeFileCount = QtCore.Property(int, lambda s: s._catalog()["counts"][s._kind], notify=changed)
    traceCount = QtCore.Property(int, lambda s: s._trace_count(), notify=changed)
    emptyState = QtCore.Property("QVariantMap", lambda s: s._cached_ui("empty", s._empty_state), notify=changed)
    selectionSummary = QtCore.Property(str, lambda s: s._cached_ui("selection", s._selection_summary), notify=changed)
    hiddenSelectedCount = QtCore.Property(int, lambda s: len({str(r.path) for r in s._selected()} -
        {row["path"] for row in s._files}), notify=changed)
    coverageSummary = QtCore.Property(str, lambda s: s._cached_ui("coverage", s._coverage_text)[0], notify=changed)
    coverageDetails = QtCore.Property(str, lambda s: s._cached_ui("coverage", s._coverage_text)[1], notify=changed)
    busy = QtCore.Property(bool, lambda s: s._index_visible or s._plot_active or s._plot_pending, notify=busyChanged)
    exportReady = QtCore.Property(bool, lambda s: bool(s._snapshot and s._snapshot["records"]) and not s.busy and not s._export_job, notify=changed)
    plotModel = QtCore.Property(QtCore.QObject, lambda s: s._plot, constant=True)
    cutPlotModel = QtCore.Property(QtCore.QObject, lambda s: s._cut, constant=True)
    xChoices = QtCore.Property("QVariantList", lambda s: [a for a in s._available["axes"]
        if s._kind != "map_2d" or a != s._views[s._kind]["map_y"]], notify=changed)
    yChoices = QtCore.Property("QVariantList", lambda s: ["None (1D)"] + [a for a in s._available["axes"]
        if a != "Step Index" and a != s._views[s._kind]["x"]], notify=changed)
    signalChoices = QtCore.Property("QVariantList", lambda s: list(s._available["signals"]), notify=changed)
    cutLeftSignalChoices = QtCore.Property("QVariantList", lambda s: s._cut_signal_choices("cut_signal_y1"), notify=changed)
    cutSignalChoices = QtCore.Property("QVariantList", lambda s: s._cut_signal_choices("cut_signal_y2"), notify=changed)
    choiceNote = QtCore.Property(str, lambda s: s._available.get("note", ""), notify=changed)
    mapSources = QtCore.Property("QVariantList", lambda s: [{"path": str(r.path), "label": r.path.name} for r in s._selected()], notify=changed)
    hasMap = QtCore.Property(bool, lambda s: bool(s._snapshot and s._snapshot.get("map")), notify=changed)
    cutHasData = QtCore.Property(bool, lambda s: s._cut_has_data(), notify=changed)
    cutReady = QtCore.Property(bool, lambda s: s.exportReady and s._cut_has_data(), notify=changed)
    cutEmptyText = QtCore.Property(str, lambda s: s._cut_empty_text(), notify=changed)
    measuredValues = QtCore.Property("QVariantList", lambda s: s._coordinates(), notify=changed)
    measuredCoordinateOptions = QtCore.Property("QVariantList", lambda s: s._coordinate_options(), notify=changed)
    cutCoordinateLabel = QtCore.Property(str, lambda s: s._cut_coordinate_label(), notify=changed)
    cutCoordinateExact = QtCore.Property(str, lambda s: s._cut_coordinate_exact(), notify=changed)
    passes = QtCore.Property("QVariantList", lambda s: ["All rows"] + getattr(s, "_passes", []), notify=changed)
    layout = QtCore.Property("QVariantMap", lambda s: dict(s._layout), notify=changed)
    rangeState = QtCore.Property("QVariantMap", lambda s: s._range_state(), notify=rangeChanged)
    rangeChannels = QtCore.Property("QVariantList", lambda s: s._range_channels(), notify=rangeChanged)
    rangeChannel = QtCore.Property(str, lambda s: s._range_channel(), notify=rangeChanged)

    @QtCore.Slot(bool)
    def setDark(self, dark):
        if self._dark == bool(dark):
            return
        self._dark = bool(dark)
        self._settings.setValue("quick/theme/dark", self._dark)
        self.changed.emit()

    @QtCore.Slot(bool)
    def setAutoRefresh(self, enabled):
        if self._live_refresh == bool(enabled):
            return
        self._live_refresh = bool(enabled)
        self._settings.setValue("quick_history/auto_refresh", self._live_refresh)
        if not self._live_refresh:
            self._timer.stop()
        elif self._auto_refresh and not self._closed:
            # Catch up at once with whatever was written while paused.
            self._automatic_refresh()
        self.changed.emit()

    def _empty_state(self):
        if not self._folder.is_dir():
            return {"title": "Folder not found", "detail": "Choose an existing measurement folder or return to the current device.", "action": "folder"}
        if not self.typeFileCount:
            return {"title": "No saved files for this measurement", "detail": "Choose another measurement type or browse to a folder containing saved CSV files.", "action": "folder"}
        if not self._files:
            return {"title": "No files match these filters", "detail": "Clear the search and date filters to see available files. Checked files remain selected.", "action": "filters"}
        if not self._selected():
            return {"title": "Select files to compare", "detail": "Check one or more files in the list to display measured data.", "action": ""}
        if not self._snapshot or (not self.traceCount and not self._snapshot.get("map")):
            return {"title": "No plottable data for this selection", "detail": "Try another signal, direction or source file. Open details below for parser warnings.", "action": ""}
        return {"title": "", "detail": "", "action": ""}

    def _coverage_text(self):
        selected = self._selected()
        if not selected:
            return "", ""
        if self.busy:
            return "Updating file coverage…", ""
        snapshot = self._snapshot
        if not snapshot:
            return f"0 / {len(selected)} files displayed", "No rendered data for the current selection."
        total = len(selected)
        basename_counts = Counter(record.path.name for record in selected)
        def paths(panel):
            if '_coverage_paths' in panel:
                return set(panel['_coverage_paths'])
            return {str(t['path']) for t in panel.get('traces', [])
                    if np.any(np.isfinite(t['x']) & np.isfinite(t['y']))}
        def explain(panel, included):
            warnings = panel.get('warnings', [])
            lines = []
            for record in selected:
                path = str(record.path)
                if path in included:
                    lines.append(path + ": displayed")
                    continue
                prefix = record.path.name + ": "
                ambiguous = basename_counts[record.path.name] > 1
                matching = [] if ambiguous else [w[len(prefix):] for w in warnings if w.startswith(prefix)]
                has_empty_trace = any(str(t.get('path')) == path for t in panel.get('traces', []))
                fallback = ("Selected cut has no finite overlapping X and signal values." if has_empty_trace else
                            "No finite overlapping values for the selected coordinate, signal, direction or pass.")
                reason = "; ".join(matching) if matching else fallback
                if ambiguous:
                    reason += " Same-name file warnings are listed in general Details and cannot be attributed safely."
                lines.append(path + ": " + reason)
            return lines
        panels = snapshot.get('panels')
        if panels:
            summaries, details = [], []
            for channel, panel in panels.items():
                included = paths(panel)
                name = channel or "Unassigned panel"
                summaries.append(f"{name}: {len(included)}/{total} files")
                details.extend(f"{name} · {line}" for line in explain(panel, included))
            return " · ".join(summaries), "\n".join(details)
        included = paths(snapshot)
        if snapshot.get('map'):
            primary = str(snapshot['map']['path'])
            summary = f"Heatmap: 1 primary file · Measured cut: {len(included)}/{total} files"
            details = [f"Heatmap source: {primary}", "Measured cut files:"]
            details.extend(explain(snapshot, included))
            return summary, "\n".join(details)
        return f"{len(included)} / {total} files displayed", "\n".join(explain(snapshot, included))

    def _selection_summary(self):
        selected = self._selected()
        hints = {"vds_sweep": "Fixed gate biases", "gate_scan": "Saved raw-voltage / derived trajectory",
                 "bfield_gate_scan": "Gate trajectories at saved B", "bfield_transport": "Measured B (T)",
                 "photocurrent": "Each file may contain multiple gate-condition traces", "map_2d": "Exact measured cuts; no interpolation"}
        if self._kind == "map_2d" and self.state["map_y"] == "None (1D)":
            hints["map_2d"] = "1D curves — Map Y: None"
        if not selected:
            return hints[self._kind]
        values = []
        for record in selected:
            saved = conditions({"path": str(record.path), "metadata": record.metadata})
            keys = {"vds_sweep": ("Vtg", "Vbg"), "gate_scan": ("Vds",),
                    "bfield_gate_scan": ("B", "B (start)", "Vds"), "bfield_transport": ("Vds", "Doping", "E-field"),
                    "photocurrent": ("Vtg", "Vbg", "Vds"), "map_2d": ()}[self._kind]
            keys = ("Lock-in role", "Bias2", "Bias2 voltage", "Bias2 offset") + keys
            text = " · ".join(f"{k}={saved[k]}" for k in keys if k in saved)
            if self._kind == "gate_scan":
                params = record.metadata.get("params", {})
                mode = params.get("coordinate_mode", params.get("mode", ""))
                if mode:
                    text = str(mode) + (" · " + text if text else "")
            if text and text not in values:
                values.append(text)
        context = " / ".join(values[:3]) + (f" / +{len(values) - 3} more conditions" if len(values) > 3 else "")
        return context or hints[self._kind]

    def _cut_has_data(self):
        snapshot = self._snapshot or {}
        if not snapshot.get("map"):
            return False
        if "_coverage_paths" in snapshot:
            return bool(snapshot["_coverage_paths"])
        return any(np.any(np.isfinite(t['x']) & np.isfinite(t['y']))
                   for group in (snapshot, snapshot.get('cut_secondary', {})) for t in group.get('traces', []))

    def _trace_count(self):
        snapshot = self._snapshot or {}
        if snapshot.get("panels"):
            return sum(len(panel["traces"]) for panel in snapshot["panels"].values())
        return len(snapshot.get("traces", [])) + len(snapshot.get("cut_secondary", {}).get("traces", []))

    def _cut_signal_choices(self, key):
        if self._kind != "map_2d" or not self.hasMap:
            return []
        view = self._views[self._kind]
        saved = view[key]
        excluded = _left_cut_signal(view) if key == "cut_signal_y2" else ""
        return [signal for signal in dict.fromkeys([*self._available["signals"], saved]) if signal and signal != excluded]

    def _coordinate_options(self):
        from app.analysis_coordinates import coordinate_options
        return self._cached_ui('coordinate_options', lambda: coordinate_options(self._coordinates()))

    def _cut_coordinate_exact(self):
        value = self.state.get('fixed_value')
        return '' if value is None else repr(float(value))

    def _cut_coordinate_label(self):
        from app.analysis_coordinates import coordinate_label
        value = self.state.get('fixed_value')
        if value is None:
            return ''
        try:
            return coordinate_label(self._coordinates(), value)
        except ValueError:
            return repr(float(value))

    def _cut_empty_text(self):
        values = self._coordinates()
        value = self.state.get("fixed_value")
        if value is not None and value in values and not self._cut_has_data():
            return "This measured coordinate has no finite signal values for the selected cut."
        available = ", ".join(item['label'] for item in self._coordinate_options()[:12])
        if len(values) > 12:
            available += f", … ({len(values)} values)"
        return ("No exact measured cut at this coordinate.\nEnter a measured value above or click a map cell."
                + ("\nAvailable " + self.state["fixed_axis"] + ": " + available if available else ""))

    @QtCore.Slot(str, result=str)
    def axisLabel(self, name):
        return "Measured B (T)" if name == "B_measured_T" else name

    @QtCore.Slot()
    def clearFilters(self):
        self._search_timer.stop()
        self._set_search("")
        self._date = "All dates"
        self._filter()
        self.save_state()
        self.changed.emit()

    @QtCore.Slot()
    def clearSelection(self):
        self._search_timer.stop()
        self._checked[self._kind].clear()
        self._filter()
        self._schedule_plot()
        self.save_state()

    @QtCore.Slot()
    def copyStatus(self):
        from PySide6 import QtGui
        QtGui.QGuiApplication.clipboard().setText(self.statusDetails)

    @QtCore.Slot(str, result=str)
    def suggestedExportUrl(self, scope):
        recent = Path(self._settings.value("quick_history/export_folder", str(self._folder)))
        folder = recent if recent.is_dir() else self._folder if self._folder.is_dir() else Path.home()
        source = self._selected()
        stem = source[0].path.stem if len(source) == 1 else self._kind + "_comparison"
        suffix = "_" + scope if self.hasMap else ""
        return QtCore.QUrl.fromLocalFile(str(folder / (stem + suffix + ".png"))).toString()

    @QtCore.Slot(result=str)
    def dialogFolderUrl(self):
        recent = Path(self._settings.value("quick_history/export_folder", str(self._folder)))
        selected = self._selected()
        candidates = [self._folder, *(r.path.parent for r in selected), recent, self._current_folder, Path.home()]
        folder = next((path for path in candidates if path.is_dir()), Path.home())
        return QtCore.QUrl.fromLocalFile(str(folder)).toString()

    def _range_channels(self):
        if self.hasMap:
            return []
        view = self._plot.captureView()
        channels = [channel for channel in self._plot.channels() if channel]
        if view.get('layout') == 'overlay' and view.get('overlay_axis') == 'shared':
            return ['Shared Y']
        return channels if len(channels) > 1 else []

    def _range_channel(self):
        channels = self._range_channels()
        if not channels:
            return ''
        saved = self._views[self._kind].get('range_channel', '')
        if saved in channels:
            return saved
        return self._plot.channel if self._plot.channel in channels else channels[0]

    @QtCore.Slot(str)
    def setRangeChannel(self, channel):
        if channel in self._range_channels():
            self._views[self._kind]['range_channel'] = channel
            self._range_errors['y'] = ''
            self.save_state()
            self.rangeChanged.emit()

    def _range_y_index(self):
        channels = self._plot.channels()
        chosen = self._range_channel()
        if not chosen or chosen == 'Shared Y':
            chosen = self._plot.channel
        return channels.index(chosen) if chosen in channels else 0

    def _range_state(self):
        view = self._plot.captureView()
        y_index = self._range_y_index()
        result = {"x": {"auto": not view.get("manual_x", False), "bounds": list(map(float, view["xlim"]))},
                "y": {"auto": not view.get("manual_y", [False])[y_index], "bounds": list(map(float, view["ylim"][y_index]))},
                "color": {"auto": view.get("clim_auto", True), "bounds": list(map(float, view["clim"])),
                          "signal": self._snapshot.get("signal", "") if self.hasMap else ""}}
        channels = self._plot.channels()
        selected = self._range_channel()
        y_label = self._plot.yLabel
        normalized = not self.hasMap and self._views[self._kind].get('normalization', 'raw') != 'raw'
        shared_units = None
        if not self.hasMap and selected == 'Shared Y':
            labels = [self._plot.channelLabel(channel) for channel in channels]
            units = [label.rsplit(" (", 1)[1][:-1] if " (" in label and label.endswith(")") else "" for label in labels]
            shared_units = units[0] if units and len(set(units)) == 1 and not normalized else ""
            y_label = ("Shared Y" + (f" ({shared_units})" if shared_units else
                       " — mixed units" if not normalized and len(set(units)) > 1 else ""))
        elif not self.hasMap and selected:
            y_label = self._plot.channelLabel(selected)
        for axis, label in (("x", self._plot.xLabel), ("y", y_label), ("color", self._plot.zLabel)):
            unit = label.rsplit(" (", 1)[1][:-1] if " (" in label and label.endswith(")") else ""
            if axis == 'y' and normalized:
                unit = ''
            result[axis].update(error=self._range_errors[axis], title=label, unit=unit,
                                reversed=view.get(MAP_REVERSAL_KEYS[axis], False))
        if self.hasMap:
            for axis in ("x", "y"):
                result[axis]["coordinate"] = self._snapshot["map"][axis + "_name"]
            cut = self._cut.captureView()
            mode = self._snapshot.get("view", {}).get("normalization", "raw")
            for index, (axis, channel) in enumerate(zip(_CUT_RANGE_AXES, self._cut.channels())):
                panel = self._snapshot if index == 0 else self._snapshot.get("cut_secondary", {})
                unit = panel.get("y_unit", "") if mode == "raw" else ""
                result[axis] = {"auto": not cut["manual_y"][index], "bounds": cut["ylim"][index],
                                "signal": channel, "title": self._cut.channelLabel(channel), "unit": unit,
                                "error": self._range_errors[axis], "reversed": False}
        return result

    @QtCore.Slot(str, bool)
    def setRangeReversed(self, axis, reverse):
        if self._kind == "map_2d" and self.hasMap:
            self._plot.set_range_reversed(axis, reverse)

    @QtCore.Slot()
    def matchCutYRanges(self):
        if (not self.hasMap or not self.cutReady or len(self._cut.channels()) != 2
                or any(self._range_errors[axis] for axis in _CUT_RANGE_AXES)):
            return
        left, right = self._cut.captureView()["ylim"]
        span = left[1] - left[0]
        if right[1] - right[0] != span:
            midpoint = right[0] * 0.5 + right[1] * 0.5
            right = [midpoint - span * 0.5, midpoint + span * 0.5]
        if (not np.isfinite(span) or not all(np.isfinite(right)) or right[0] >= right[1]
                or not np.isclose(right[1] - right[0], span, rtol=1e-6, atol=0)):
            self._status = "The left Y span cannot be represented at the right Y midpoint."
            self.changed.emit()
            return
        self._status = "Matched the right Y span to the left."
        self._cut.applyView({"ylim": [left, right], "manual_y": [True, True]})
        self.changed.emit()

    @QtCore.Slot(int, str)
    def shiftCutRightY(self, direction, step_text):
        if (not self.hasMap or not self.cutReady or len(self._cut.channels()) != 2
                or self._range_errors["cut_y2"] or direction not in (-1, 1)):
            return
        view = self._cut.captureView()
        left, (low, high) = view["ylim"]
        span = high - low
        try:
            step = float(step_text) if step_text.strip() else span / 10
            if not np.isfinite(step) or step <= 0:
                raise ValueError
        except ValueError:
            self._status = "Enter a positive, finite right Y step."
            self.changed.emit()
            return
        offset = direction * step
        bottom, top = low + offset, high + offset
        if (not all(np.isfinite([bottom, top, span])) or bottom == low or top == high
                or not np.isclose(top - bottom, span, rtol=1e-6, atol=0)):
            self._status = "This step cannot shift both right Y limits while preserving their span."
        else:
            self._status = f"Shifted both right Y limits by {offset:+g}."
            self._cut.applyView({"ylim": [left, [bottom, top]], "manual_y": [view["manual_y"][0], True]})
        self.changed.emit()

    @QtCore.Slot(str, bool, str, str)
    def setRange(self, axis, automatic, low, high):
        try:
            if axis not in self._range_errors:
                return
            cut = axis in _CUT_RANGE_AXES
            plot = self._cut if cut else self._plot
            if cut and (not self.hasMap or _CUT_RANGE_AXES.index(axis) >= len(plot.channels())):
                return
            values = [float(low), float(high)] if not automatic else None
            if values and (not all(np.isfinite(values)) or values[0] >= values[1]):
                raise ValueError("Range bounds must be finite and increasing")
            previous_error = self._range_errors[axis]
            self._range_errors[axis] = ""
            if previous_error and self._status == previous_error:
                self._status = ""
            if axis == "color":
                self._plot.autoColorLimits() if automatic else self._plot.setColorLimits(*values)
            else:
                view = plot.captureView()
                if axis == "x":
                    view.update(manual_x=not automatic)
                    if values:
                        view["xlim"] = values
                else:
                    index = _CUT_RANGE_AXES.index(axis) if cut else self._range_y_index()
                    channels = plot.channels()
                    indices = (range(len(channels)) if view.get('layout') == 'overlay' and view.get('overlay_axis') == 'shared'
                               else [index])
                    for i in indices:
                        view["manual_y"][i] = not automatic
                        if values:
                            view["ylim"][i] = values
                        if channels[i] in view.get("channel_views", {}):
                            view["channel_views"][channels[i]].update(
                                manual_y=[not automatic], ylim=view["ylim"][i])
                plot.applyView(view)
            self._remember_plot_view()
        except (ValueError, TypeError) as exc:
            self._range_errors[axis] = str(exc)
            self._status = str(exc)
        self.changed.emit()

    @QtCore.Slot(str, float)
    def setLayout(self, key, value):
        if key in self._layout and np.isfinite(value):
            self._layout[key] = float(value)
            self._settings.setValue("quick_history/layout", json.dumps(self._layout))

    def _remember_plot_view(self):
        if self._snapshot and self._snapshot.get("kind") == self._kind and not self._publishing:
            previous = self._views[self._kind]
            updated = self.capture_view()
            if self.hasMap:
                # The displayed map can still receive edits while the selected
                # signal is loading. Save its colors to the displayed signal.
                signal = updated.pop("signal")
                previous[_COLOR_PROFILES][signal] = _map_color_settings(updated)
                for key in _MAP_COLOR_KEYS:
                    updated.pop(key, None)
                mode = self._snapshot["view"]["normalization"]
                by_mode = previous[_CUT_RANGE_PROFILES]
                by_mode[mode] = {**by_mode.get(mode, {}), **updated.pop(_CUT_Y_VIEWS)}
            if self._kind == "bfield_transport":
                updated["layout"] = self._plot.layout
                updated["signal"] = self._plot.channel
                updated["four_channels"] = self._plot.fourChannels
                if updated["signal"] != previous.get("signal"):
                    updated["signal_explicit"] = True
            semantic_keys = ("layout", "signal", "overlay_channels", "channel_order")
            changed = any(previous.get(k) != updated.get(k) for k in semantic_keys)
            previous.update(updated)
            if changed and self._kind == "bfield_transport":
                self._schedule_plot()
            # Mouse moves update only range controls. Rebuilding every history
            # property and serializing all settings per move delays dragging.
            self._view_save_timer.start()
            self.rangeChanged.emit()

    @QtCore.Slot(float, float)
    def _map_clicked(self, x, y):
        if self.hasMap:
            value = y if self.state["fixed_axis"] == self.state["map_y"] else x
            self.setOption("fixed_value", value)

    def _key(self):
        return "quick_history/folders/" + hashlib.sha256(os.path.normcase(str(self._folder)).encode()).hexdigest()

    def _load_state(self):
        try:
            legacy_key = self._key().replace("quick_history/", "curve_compare/")
            state = json.loads(self._settings.value(self._key(), self._settings.value(legacy_key, "{}")))
            self._kind = state.get("kind", "vds_sweep")
            if self._kind not in MEASUREMENT_TYPES:
                self._kind = "vds_sweep"
            for kind in MEASUREMENT_TYPES:
                saved_view = state.get("views", {}).get(kind, {})
                self._views[kind] = _loaded_view(kind, saved_view)
                self._checked[kind] = set(state.get("checks", {}).get(kind, state.get("checked", [])))
            self._set_search(state.get("search", ""))
            self._date = state.get("date", "All dates")
            self._scroll = float(state.get("scroll", 0))
        except (TypeError, ValueError):
            pass

    def save_state(self):
        state = {"kind": self._kind, "views": self._views, "checks": {k: sorted(v) for k, v in self._checked.items()},
                 "search": self._search, "date": self._date, "scroll": self._scroll}
        encoded = json.dumps(state, ensure_ascii=False)
        if self._settings.value(self._key()) != encoded:
            self._settings.setValue(self._key(), encoded)

    def _selected(self):
        key = (id(self._records), self._kind, frozenset(self._checked[self._kind]))
        if key != self._selection_cache[0]:
            self._selection_cache = (key, [r for r in self._records if r.measurement == self._kind and str(r.path) in self._checked[self._kind]])
        return self._selection_cache[1]

    def _cached_ui(self, key, function):
        if key not in self._ui_cache:
            self._ui_cache[key] = function()
        return self._ui_cache[key]

    def _catalog(self):
        key = (id(self._records), len(self._records))
        if self._catalog_cache[0] != key:
            counts = {kind: 0 for kind in MEASUREMENT_TYPES}
            dates = {kind: set() for kind in MEASUREMENT_TYPES}
            paths = set()
            for record in self._records:
                counts[record.measurement] += 1
                dates[record.measurement].add(record.date)
                paths.add((str(record.path), record.measurement))
            self._catalog_cache = (key, dict(counts=counts, dates={kind: sorted(values, reverse=True) for kind, values in dates.items()}, paths=paths))
        return self._catalog_cache[1]

    def _filter(self):
        needle = self._search.casefold().strip()
        files = []
        for r in self._records:
            if r.measurement != self._kind or (self._date != "All dates" and self._date != r.date):
                continue
            path = str(r.path)
            cached = self._file_rows.get(path)
            if cached is None or cached[0] is not r:
                cached = (r, self._file_row(r))
                self._file_rows[path] = cached
            row, searchable = cached[1]
            if not needle or needle in searchable:
                files.append({**row, "checked": path in self._checked[self._kind]})
        if files != self._files:
            self._files = files
            self._file_model.replace(files)
            self.filesChanged.emit()

    @staticmethod
    def _file_row(record):
        return ({"path": str(record.path), "name": record.path.name, "time": record.created_at,
                 "conditions": HistoryBackend._file_summary(record), "status": record.status},
                (record.path.name + " " + record.conditions + " " + record.status).casefold())

    @staticmethod
    def _file_summary(record):
        saved = conditions({"path": str(record.path), "metadata": record.metadata})
        params = record.metadata.get("params", {})
        pieces = [record.conditions]
        if record.measurement in ("gate_scan", "bfield_gate_scan"):
            mode = params.get("coordinate_mode", params.get("mode")) if isinstance(params, dict) else None
            if mode:
                pieces.insert(0, str(mode) + " trajectory")
        for key in ("B", "B (start)"):
            if saved.get(key):
                pieces.append(f"{key}={saved[key]}")
        if record.measurement == "bfield_transport":
            pieces.append("X: Measured B (T)")
        return " · ".join(pieces)

    @QtCore.Slot(str)
    def selectType(self, kind):
        if kind not in MEASUREMENT_TYPES or kind == self._kind:
            return
        self._kind, self._scroll = kind, 0.0
        self._available = dict(signals=[], axes=[], note="Checking the selected files…")
        self._search_timer.stop()
        self._filter()
        self._schedule_plot()
        self.save_state()

    @QtCore.Slot(str, bool)
    def setChecked(self, path, checked):
        if (path, self._kind) not in self._catalog()["paths"]:
            return
        if bool(checked) == (path in self._checked[self._kind]):
            return
        self._search_timer.stop()
        if checked:
            self._checked[self._kind].add(path)
        else:
            self._checked[self._kind].discard(path)
        self._filter()
        self._schedule_plot()
        self.save_state()

    @QtCore.Slot(str, "QVariant")
    def setOption(self, key, value):
        scheduled = False
        if key in ("search", "date"):
            self._search_timer.stop()
            if key == "search":
                self._set_search(str(value))
            else:
                self._date = str(value)
            self._filter()
        elif key == "scroll":
            self._scroll = max(0., float(value))
        elif key == "expanded":
            self._expanded = bool(value)
        elif key in self._views[self._kind]:
            if key in {"signal", "x", "map_y"} and self._selected() and not self.busy:
                allowed = self.signalChoices if key == "signal" else self.xChoices if key == "x" else self.yChoices
                if value not in allowed:
                    self._status = f"{value} is not available for the current selected data and filters"
                    self.changed.emit()
                    return
            if key in ("cut_signal_y1", "cut_signal_y2"):
                if not isinstance(value, str) or value and value not in self._cut_signal_choices(key):
                    return
            if key == "normalization" and value not in ("raw", "max_abs", "min_max"):
                return
            if key == "direction" and value not in ("All", "forward", "backward", "unknown"):
                return
            if key == "fixed_value":
                try:
                    value = float(value) if value is not None and str(value) != "" else None
                    if value is not None and not np.isfinite(value):
                        raise ValueError("Enter a finite measured coordinate")
                except (TypeError, ValueError) as exc:
                    self._status = str(exc)
                    self.changed.emit()
                    return
            if key == "signal" and not self._views[self._kind].get("signal_explicit"):
                self._views[self._kind]["signal_explicit"] = True
                self.save_state()
            if self._views[self._kind][key] == value and not (key == "signal" and (self._views[self._kind].get("four_channels") or self._views[self._kind].get("layout") in ("overlay", "two"))):
                return
            view = self._views[self._kind]
            view[key] = value
            if key in ("signal", "cut_signal_y1") and view.get("cut_signal_y2") == _left_cut_signal(view):
                view["cut_signal_y2"] = ""
            if key == "signal":
                # The signal selector returns a restored overview to the
                # requested single channel; the saved overview is explicit.
                self._views[self._kind]["four_channels"] = False
                self._views[self._kind]["layout"] = "single"
                # These programmatic resets emit viewChanged while the plot
                # still contains the previous signal. Do not capture that
                # stale view over the requested worker state.
                with QtCore.QSignalBlocker(self._plot):
                    self._plot.layout = "single"
                    self._plot.fourChannels = False
                    if self._kind != "map_2d":
                        self._views[self._kind]["clim_auto"] = True
                        self._plot.autoColorLimits()
            if key in ("x", "map_y"):
                self._views[self._kind]["auto_axes"] = False
            self._schedule_plot()
            scheduled = True
        else:
            return
        self.save_state()
        if not scheduled:
            self.changed.emit()

    def _set_search(self, text):
        if text != self._search:
            self._search = text
            self.searchChanged.emit()

    @QtCore.Slot(str)
    def queueSearch(self, text):
        if self._closed or text == self._search:
            return
        # Keep the editor's bound value current without rebuilding the entire
        # QVariantList after each keystroke.
        self._set_search(text)
        self._search_timer.start()

    def _apply_search(self):
        self._search_timer.stop()
        self._filter()
        self.save_state()
        self.changed.emit()

    @QtCore.Slot(str)
    def setFolder(self, folder):
        if folder.startswith("file:"):
            folder = QtCore.QUrl(folder).toLocalFile()
        self._follow = False
        self._set_folder(Path(folder).expanduser().absolute())

    def _set_folder(self, folder):
        if folder == self._folder:
            if self._search_timer.isActive():
                self._apply_search()
            self.refresh()
            return
        self._search_timer.stop()
        self.save_state()
        self._folder = folder
        if self._deckcraft is not None:
            self._deckcraft.set_root(folder)
        self._generation += 1
        self._revision += 1
        self._records, self._files, self._snapshot = [], [], None
        self._file_model.replace([])
        self._available = dict(signals=[], axes=[], note="Select saved files to see available signals and coordinates.")
        self._file_rows = {}
        self._index_warnings = []
        self._range_errors = {axis: "" for axis in ("x", "y", "color", *_CUT_RANGE_AXES)}
        self._last_signature = None
        self._load_state()
        self._plot.title = ""
        self._plot.setTraces([])
        self._cut.setTraces([])
        self.filesChanged.emit()
        self.changed.emit()
        self.refresh()

    @QtCore.Slot()
    def followCurrent(self):
        self._follow = True
        self._set_folder(self._current_folder)
        self.changed.emit()

    @QtCore.Slot()
    def refresh(self):
        self._refresh(automatic=False)

    def _automatic_refresh(self):
        self._refresh(automatic=True)

    def _refresh(self, *, automatic):
        if self._closed:
            return
        if self._index_active:
            if not automatic:
                self._index_pending = True
                if not self._index_visible:
                    self._index_visible = True
                    self.busyChanged.emit()
                    self.changed.emit()
            return
        self._timer.stop()
        self._index_active = True
        self._index_visible = not automatic
        folder, ticket = self._folder, self._generation
        previous_rows = self._file_rows
        self._pool.start(_Worker("index", ticket, lambda: _index_display(folder, self._header_cache, previous_rows), self._signals))
        if self._index_visible:
            self.busyChanged.emit()
            self.changed.emit()

    def _schedule_plot(self):
        self._revision += 1
        self._plot_pending = True
        if not self._plot_active:
            self._plot_dispatch.start(0)
        self.busyChanged.emit()
        self.changed.emit()

    def _dispatch_plot(self):
        # Publish selection/busy changes before a Python CSV worker can
        # compete for the GIL while QML is evaluating those notifications.
        if not self._closed and not self._plot_active and self._plot_pending:
            self._start_plot()

    def _start_plot(self):
        self._plot_pending = False
        self._plot_active = True
        ticket = (self._generation, self._revision)
        records, view, kind = self._selected(), self.state, self._kind
        self._pool.start(_Worker("plot", ticket, lambda: _read_display(records, view, kind, self._cache), self._signals))

    @QtCore.Slot(str, object, object, str)
    def _finished(self, lane, ticket, result, error):
        if lane == "index":
            was_visible = self._index_visible
            self._index_active = False
            self._index_visible = False
            changed = False
            if ticket == self._generation and not self._closed:
                if error:
                    warnings = [error]
                else:
                    records, warnings, rows, signature = result
                    if signature != self._last_signature:
                        selected_paths = {str(r.path) for r in self._selected()}
                        previous_selection = tuple(key for key in self._last_signature or () if key[0] in selected_paths)
                        initial = self._last_signature is None
                        self._records = records
                        self._file_rows = rows
                        self._filter()
                        selected_paths = {str(r.path) for r in self._selected()}
                        selection = tuple(key for key in signature if key[0] in selected_paths)
                        self._last_signature = signature
                        changed = True
                        if initial or selection != previous_selection:
                            self._schedule_plot()
                if list(warnings) != self._index_warnings:
                    self._index_warnings = list(warnings)
                    changed = True
            if self._index_pending and not self._closed:
                self._index_pending = False
                self.refresh()
            elif self._auto_refresh and self._live_refresh and not self._closed:
                # A slow scan must finish before the next polling interval
                # begins; automatic refresh never builds a pending backlog.
                self._timer.start()
            if was_visible:
                self.busyChanged.emit()
            if was_visible or changed:
                self.changed.emit()
            return
        else:
            self._plot_active = False
            if ticket == (self._generation, self._revision) and not self._closed:
                if error:
                    self._snapshot = None
                    self._available = dict(signals=[], axes=[], note="Cannot read the selected data. Open Details for the reason.")
                    self._plot.title = ""
                    self._plot.setTraces([])
                    self._cut.setTraces([])
                    self._status = error
                else:
                    self._publish(*result)
            if self._plot_pending and not self._closed:
                self._plot_dispatch.start(0)
        self.busyChanged.emit()
        self.changed.emit()

    def _publish(self, snapshot, _traces, primary):
        self._publishing = True
        previous_signal = self._snapshot.get("signal", "") if self.hasMap else ""
        previous_left = self._snapshot.get("cut_signal", previous_signal) if self.hasMap else ""
        previous_right = (self._snapshot or {}).get("cut_secondary", {}).get("signal", "")
        left_signal = snapshot.get("cut_signal", snapshot["signal"])
        secondary = snapshot.get("cut_secondary")
        right_signal = secondary["signal"] if secondary else ""
        if previous_signal != (snapshot["signal"] if primary else ""):
            self._range_errors["color"] = ""
        if previous_left != (left_signal if primary else ""):
            self._range_errors["cut_y"] = ""
        if previous_right != right_signal:
            self._range_errors["cut_y2"] = ""
        self._snapshot = snapshot
        choices = snapshot.get("choices")
        if choices is not None:
            self._available = choices
            resolved_keys = ("signal", "x", "map_y", "primary_path", "fixed_axis", "fixed_value")
            if self._kind == "map_2d":
                resolved_keys += ("cut_signal_y1", "cut_signal_y2")
            elif self._kind == "bfield_transport":
                resolved_keys += ("layout", "four_channels", "overlay_channels")
            for key in resolved_keys:
                if key in snapshot["view"]:
                    self._views[self._kind][key] = snapshot["view"][key]
        # A pan can arrive while the worker is reading. Keep the latest GUI
        # viewport, while accepting axes/cut coordinates inferred by the worker.
        if primary or snapshot["view"].get("auto_axes") and snapshot["kind"] == "map_2d":
            self._views[self._kind].update({k: snapshot["view"][k] for k in
                                           ("x", "map_y", "primary_path", "fixed_axis", "fixed_value")})
        # Use the same semantic legends as analysis PNGs.
        rows = _plot_rows(snapshot["records"], snapshot["traces"], left_signal if secondary else "")
        if snapshot.get("panels"):
            rows = []
            for channel, panel in snapshot["panels"].items():
                labels = comparison_labels(panel["records"], panel["traces"])
                rows.extend({**t, "label": label, "channel": channel}
                            for t, label in zip(panel["traces"], labels))
        # Label the column the X values were really read from (for example the
        # field sampled at the Keithley reading) when every trace agrees.
        shown = [t for p in snapshot["panels"].values() for t in p["traces"]] if snapshot.get("panels") else snapshot["traces"]
        sources = {t.get("x_name") or snapshot["x_name"] for t in shown}
        x_source = sources.pop() if len(sources) == 1 else snapshot["x_name"]
        x_label = self.axisLabel(x_source) if x_source == "B_measured_T" else x_source + (f" ({snapshot['x_unit']})" if snapshot["x_unit"] else "")
        y_label = comparison_y_label(left_signal, snapshot["y_unit"], snapshot["view"]["normalization"])
        self._plot.title = f"{snapshot['signal']} heatmap · {primary.x_name} × {primary.y_name}" if primary else ""
        if primary:
            fixed_axis = 'x' if snapshot["view"]["fixed_axis"] == primary.x_name else 'y'
            fixed_value = snapshot["view"]["fixed_value"]
            guide = ((fixed_axis, fixed_value) if self._cut_has_data()
                     and fixed_value in snapshot["map"][fixed_axis] else None)
            self._plot.setHeatmap(snapshot["map"], primary.x_name + (f" ({primary.x_unit})" if primary.x_unit else ""),
                                  primary.y_name + (f" ({primary.y_unit})" if primary.y_unit else ""),
                                  snapshot["signal"] + (f" ({primary.signal_unit})" if primary.signal_unit else ""),
                                  cut_guide=guide)
            cut_labels = {}
            if secondary:
                rows.extend(_plot_rows(snapshot["records"], secondary["traces"], right_signal))
                cut_labels = {left_signal: y_label,
                              right_signal: comparison_y_label(right_signal, secondary["y_unit"], snapshot["view"]["normalization"])}
            self._cut.setTraces(rows, x_label, y_label, cut_labels)
            self._passes = [f"{p:g}" for p in primary.passes]
        else:
            panel_labels = {c: comparison_y_label(c, p["y_unit"], snapshot["view"]["normalization"])
                            for c, p in snapshot.get("panels", {}).items()}
            if self._kind == "bfield_transport":
                self._plot.setTraces([])
                self._plot.setChannelOptions(self._available["signals"])
            self._plot.setTraces(rows, x_label, y_label, panel_labels)
            self._cut.setTraces([])
            self._passes = []
        restoring = self._restore_limits is not None
        view = self._restore_limits if restoring else self._views[self._kind]
        self._restore_limits = None
        # setTraces deliberately retains zoom during data refresh. Clear it
        # here before applying this measurement type's own saved viewport.
        self._plot.home()
        self._cut.home()
        if primary:
            signal = snapshot["signal"]
            profile = self._views[self._kind][_COLOR_PROFILES].get(signal, {})
            map_view = {k: view[k] for k in _MAP_AXIS_KEYS if k in view}
            map_view.update(_map_color_settings(profile))
            map_view.update(map_xlim=view.get("map_xlim"), map_ylim=view.get("map_ylim"),
                            manual_x=view.get("manual_map_x", not view.get("map_x_auto", True)),
                            manual_y=[view.get("manual_map_y", not view.get("map_y_auto", True))],
                            four_channels=False, signal=signal)
            self._plot.applyView(map_view)
            self._apply_cut_view(view, left_signal, right_signal, restoring=restoring)
        elif self._kind == "map_2d":
            self._plot.applyView({k: v for k, v in view.items() if k not in _MAP_VIEW_KEYS and k != _COLOR_PROFILES})
        else:
            self._plot.applyView(view)
        self._publishing = False
        self._status = "\n".join([*snapshot["warnings"], *([self._restore_warning] if self._restore_warning else [])]) or f"{len(snapshot['records'])} source files · {self.traceCount} traces"

    def _apply_cut_view(self, view, signal, right_signal, *, restoring):
        stored_profiles = self._views[self._kind][_CUT_RANGE_PROFILES]
        mode = self._snapshot["view"]["normalization"]
        profiles = view.get(_CUT_Y_VIEWS, stored_profiles.get(mode, {}))
        channels = [signal, right_signal] if right_signal else [signal]
        ranges = [profiles.get(channel, {}) for channel in channels]
        if ((restoring or not stored_profiles) and signal == _left_cut_signal(view)
                and _CUT_Y_VIEWS not in view and _valid_cut_limits(view)):
            # A prior one-signal saved view stores its only range at the top level.
            ranges[0] = {key: view[key] for key in ("ylim", "manual_y") if key in view}
        limits = {key: view[key] for key in ("xlim", "manual_x") if key in view}
        limits.update(ylim=[item.get("ylim") for item in ranges],
                      manual_y=[item.get("manual_y", [bool(item.get("ylim"))])[0] for item in ranges])
        self._cut.applyView({**limits, "layout": "overlay" if right_signal else "single",
                             "overlay_channels": channels, "overlay_axis": "dual", "signal": signal})

    def _coordinates(self):
        if not self._snapshot or not self._snapshot.get("map"):
            return []
        data = self._snapshot["map"]
        return [float(v) for v in data["y"] if np.isfinite(v)] if self.state["fixed_axis"] == data["y_name"] else [float(v) for v in data["x"] if np.isfinite(v)]

    def capture_view(self):
        view = self.state
        if self.hasMap:
            cut = self._cut.captureView()
            view.update(xlim=cut["xlim"], manual_x=cut["manual_x"],
                        ylim=cut["ylim"][0], manual_y=cut["manual_y"][:1])
            view[_CUT_Y_VIEWS] = {channel: {"ylim": cut["ylim"][i], "manual_y": [cut["manual_y"][i]]}
                                  for i, channel in enumerate(self._cut.channels())}
            mapping = self._plot.captureView()
            for key in _MAP_VIEW_KEYS:
                if key in mapping:
                    view[key] = mapping[key]
            view["manual_map_x"] = mapping.get("manual_x", False)
            view["manual_map_y"] = mapping.get("manual_y", [False])[0]
            view["signal"] = self._snapshot.get("signal", view["signal"])
        else:
            plotted = self._plot.captureView()
            if self._kind == "map_2d":
                view.update({k: v for k, v in plotted.items() if k not in _MAP_VIEW_KEYS})
            else:
                view.update(plotted)
        # Matplotlib exports a single comparison axis; Quick keeps a list for
        # the optional four-panel live display.
        if not view.get("four_channels") and view.get("ylim") and isinstance(view["ylim"][0], (list, tuple)):
            view["ylim"] = view["ylim"][0]
        return view

    def export_snapshot(self):
        if not self.exportReady:
            raise ValueError("Wait for the selected files and display settings to finish loading")
        view = self.capture_view()
        if self.hasMap:
            for key in ("channel_views", "channel_order", "overlay_channels", "overlay_axis"):
                view.pop(key, None)
            view.update(layout="single", four_channels=False)
        result = {**self._snapshot, "view": view}
        if result.get("panels"):
            result["panels"] = {c: {**panel, "view": {**view, **view["channel_views"][c]}}
                                for c, panel in result["panels"].items()}
        return result

    @QtCore.Slot(str, str)
    def exportView(self, mode="both", output=""):
        try:
            snapshot = self.export_snapshot()
            if mode == "heatmap" and not snapshot.get("map"):
                raise ValueError("No heatmap is displayed")
            if snapshot.get("map") and mode in ("cut", "both") and not self._cut_has_data():
                raise ValueError("No finite measured cut is displayed; export the heatmap separately")
            target = QtCore.QUrl(output).toLocalFile() if output.startswith("file:") else output
            if target:
                target = str(Path(target).with_suffix(".png"))
                self._settings.setValue("quick_history/export_folder", str(Path(target).parent))
            self._export_job = self._exporter.submit_snapshot(snapshot, Path(target) if target else None,
                                                             cut_only=mode == "cut", heatmap_only=mode == "heatmap")
            self._status = "Exporting displayed PNG + CSV snapshot in background…"
        except (ValueError, OSError, RuntimeError) as exc:
            self._status = str(exc)
        self.changed.emit()

    @QtCore.Slot(object)
    def _export_finished(self, result):
        if result.get("id") != self._export_job:
            return
        self._export_job = None
        self._status = ("Export failed: " + result["error"]) if result.get("error") else "Saved " + ", ".join(result.get("outputs", []))
        self.changed.emit()

    @QtCore.Slot(str)
    def connectDeckCraft(self, deck_url=""):
        try:
            if self._deckcraft is None:
                from app.quick.deckcraft_service import DeckCraftService
                service = DeckCraftService(self)
                service.set_root(self._folder)
                service.viewRequested.connect(self._restore_deckcraft_plot, QtCore.Qt.ConnectionType.QueuedConnection)
                service.statusMessage.connect(self._deckcraft_status, QtCore.Qt.ConnectionType.QueuedConnection)
                service.start()
                self._deckcraft = service
            if deck_url:
                path = QtCore.QUrl(deck_url).toLocalFile()
                if not path or Path(path).suffix.lower() not in {".deckcraft", ".pptx"}:
                    raise ValueError("Choose a local DeckCraft or PowerPoint presentation")
                self._deckcraft.launch(Path(path))
            self._status = "Connecting to DeckCraft…"
        except (ImportError, OSError, ValueError, RuntimeError) as exc:
            self._status = "DeckCraft: " + str(exc)
        self.changed.emit()

    @QtCore.Slot()
    def disconnectDeckCraft(self):
        service, self._deckcraft = self._deckcraft, None
        if service is not None:
            service.close()
            service.deleteLater()
        self._status = "DeckCraft disconnected"
        self.changed.emit()

    @QtCore.Slot(str)
    def _restore_deckcraft_plot(self, path):
        if not self._closed and self.sender() is self._deckcraft and self._deckcraft is not None:
            self.restoreView(path)
            self.focusRequested.emit()

    @QtCore.Slot(str)
    def _deckcraft_status(self, message):
        if not self._closed and self.sender() is self._deckcraft and self._deckcraft is not None:
            self._status = message
            self.changed.emit()

    @QtCore.Slot(str)
    def restoreView(self, path):
        try:
            if path.startswith("file:"):
                path = QtCore.QUrl(path).toLocalFile()
            payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            if payload.get("schema") != "transport_plot_view_v1":
                raise ValueError("Unsupported plot-view format")
            view, sources = payload["view"], payload["sources"]
            if view.get("kind") == "map_2d":
                left = view.get("cut_signal_y1", "")
                right = view.get("cut_signal_y2", "")
                if any(not isinstance(signal, str) or signal and signal not in SIGNAL_COLUMNS for signal in (left, right)):
                    raise ValueError("Measured cut requires supported Y signals")
                if right and right == _left_cut_signal(view):
                    raise ValueError("Measured cut requires distinct Y signals")
                limits = view.get(_CUT_Y_VIEWS, {})
                if not isinstance(limits, dict) or any(not _valid_cut_limits(item) for item in limits.values()):
                    raise ValueError("Measured cut Y limits must be finite and increasing")
            if view.get("layout") in ("overlay", "two"):
                order = view.get("overlay_channels")
                if (not isinstance(order, list) or len(order) != 2 or len(set(order)) != 2
                        or any(c not in SIGNAL_COLUMNS for c in order)
                        or (view.get("layout") == "overlay" and view.get("overlay_axis") not in ("shared", "dual"))):
                    raise ValueError("Two-channel view requires two supported channels and a valid axis mode")
                view.update(signal=order[0], channel_order=list(order), four_channels=False, auto_axes=False)
            if view.get("four_channels") or view.get("signal") == "4-Channel Compare":
                order = view.get("channel_order")
                if (not isinstance(order, list) or len(order) != 4 or len(set(order)) != 4
                        or any(c not in SIGNAL_COLUMNS and c != "" for c in order)):
                    raise ValueError("Four-channel view requires four supported channel names")
                view["four_channels"] = True
                view["auto_axes"] = False
                if view.get("signal") == "4-Channel Compare":
                    view["signal"] = next(c for c in order if c)
            if not sources or view.get("kind") not in MEASUREMENT_TYPES:
                raise ValueError("No supported source files in this view")
            paths = [Path(r["path"]).absolute() for r in sources]
            if any(not p.is_file() for p in paths):
                raise ValueError("A source CSV is missing; restore its original location first")
            self.setFolder(os.path.commonpath([str(p.parent) for p in paths]))
            self._kind = view["kind"]
            self._checked[self._kind] = {str(p) for p in paths}
            restored = _loaded_view(self._kind, view)
            if self._kind == "map_2d":
                restored[_COLOR_PROFILES] = {**self._views[self._kind][_COLOR_PROFILES],
                                             **restored[_COLOR_PROFILES]}
                previous = self._views[self._kind][_CUT_RANGE_PROFILES]
                incoming = restored[_CUT_RANGE_PROFILES]
                merged = {mode: {**previous.get(mode, {}), **incoming.get(mode, {})}
                          for mode in previous.keys() | incoming.keys()}
                if _CUT_Y_VIEWS not in view and _valid_cut_limits(view):
                    mode = restored["normalization"]
                    merged.setdefault(mode, {})[_left_cut_signal(restored)] = {"ylim": view["ylim"],
                                                                            "manual_y": view.get("manual_y", [True])}
                restored[_CUT_RANGE_PROFILES] = merged
            self._views[self._kind] = restored
            self._set_search("")
            self._date = "All dates"
            self._restore_limits = view
            changed = [p.name for p, source in zip(paths, sources) if source.get("fingerprint") and tuple(source["fingerprint"]) != (p.stat().st_mtime_ns, p.stat().st_size)]
            self._restore_warning = "Source files changed since export: " + ", ".join(changed) if changed else ""
            self._status = "View restored" + ("; " + self._restore_warning if changed else "")
            # A pending plot from the old selection must not consume restore
            # limits before the refreshed index schedules the restored plot.
            self._revision += 1
            self._plot_pending = False
            self._plot_dispatch.stop()
            self._last_signature = None
            self.refresh()
            self.changed.emit()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._status = "Cannot restore view: " + str(exc)
            self.changed.emit()

    def capture_session(self):
        if self._search_timer.isActive():
            self._apply_search()
        self.save_state()
        limits = self._restore_limits
        if limits is None and self._snapshot and self._snapshot.get("kind") == self._kind:
            limits = self.capture_view()
        return {"schema": "transport_analysis_session_v1", "folder": str(self._folder),
                "custom_folder": None if self._follow else str(self._folder), "kind": self._kind,
                "checked": sorted(set().union(*self._checked.values())), "checks": {k: sorted(v) for k, v in self._checked.items()},
                "date": self._date, "search": self._search, "views": copy.deepcopy(self._views),
                "scroll": self._scroll, "expanded": self._expanded,
                "layout": dict(self._layout),
                "limits": limits}

    def restore_session(self, state):
        if state.get("schema") != "transport_analysis_session_v1" or state.get("kind") not in MEASUREMENT_TYPES:
            raise ValueError("Unsupported analysis session")
        self._follow = state.get("custom_folder") is None
        folder = self._current_folder if self._follow else Path(state["folder"])
        self._set_folder(folder)
        if self._follow and str(folder) != state["folder"]:
            return
        self._kind = state["kind"]
        for kind in MEASUREMENT_TYPES:
            saved_view = state.get("views", {}).get(kind, {})
            self._views[kind] = _loaded_view(kind, saved_view)
            self._checked[kind] = set(state.get("checks", {}).get(kind, state.get("checked", [])))
        self._date = state.get("date", "All dates")
        self._set_search(state.get("search", ""))
        self._scroll, self._expanded = float(state.get("scroll", 0)), bool(state.get("expanded", False))
        self._layout.update(state.get("layout", {}))
        self._restore_limits = state.get("limits")
        if (self._kind == "map_2d" and self._restore_limits
                and self._restore_limits.get("map_y") != "None (1D)"
                and any(key in self._restore_limits for key in _MAP_COLOR_KEYS)):
            view = self._views[self._kind]
            signal = self._restore_limits.get("signal", view["signal"])
            view[_COLOR_PROFILES][signal] = _map_color_settings(self._restore_limits)
        self._last_signature = None
        self._filter()
        self._schedule_plot()
        self.refresh()
        self.changed.emit()

    @QtCore.Slot()
    def requestReload(self):
        self.reloadRequested.emit()

    @QtCore.Slot(object)
    def handleCommand(self, message):
        command = message.get("command")
        if command == "folder" and isinstance(message.get("folder"), str):
            self._current_folder = Path(message["folder"]).expanduser().absolute()
            if self._follow:
                self._set_folder(self._current_folder)
            self.event.emit({"event": "folder", "folder": str(self._current_folder)})
        elif command == "refresh":
            self.refresh()
        elif command == "focus":
            self.focusRequested.emit()
        elif command == "close":
            self.closeRequested.emit()
        elif command == "reload":
            self._reload_closing = True
            self.event.emit({"event": "reload_session", "session": self.capture_session()})
            self.closeRequested.emit()
        elif command == "restore_session":
            try:
                self.restore_session(message["session"])
                self.event.emit({"event": "session_loaded", "session": self.capture_session()})
            except (ValueError, TypeError, KeyError) as exc:
                self.event.emit({"event": "session_error", "error": str(exc)})

    def can_close(self):
        return not self._exporter.pool.activeThreadCount() and (not self._reload_closing or not self._exporter.busy)

    def shutdown(self):
        if self._closed:
            return
        self._closed = True
        if self._deckcraft is not None:
            self.disconnectDeckCraft()
        self._timer.stop()
        self._search_timer.stop()
        self._view_save_timer.stop()
        self._plot_dispatch.stop()
        self.save_state()
        self._generation += 1
        self._pool.clear()
        self._pool.waitForDone()
        self._exporter.shutdown()


def create_history_backend(folder, **kwargs):
    return HistoryBackend(folder, **kwargs)
