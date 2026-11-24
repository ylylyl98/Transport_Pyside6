"""Hardware-free PNG rendering shared by acquisition outputs and analysis views."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import textwrap
from contextlib import contextmanager
from dataclasses import asdict
from itertools import chain, count
from pathlib import Path

import numpy as np
from PIL import Image
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator

from app.curve_history import HistoryRecord, comparison_traces, read_csv_snapshot, resolve_column
from app.curve_map import load_map
from app.curve_normalization import comparison_y_label
from app.plot_export_labels import (acquisition_status_label, captions, comparison_labels, cut_coordinate_label,
                                    measured_cut_signal, trace_label)
from app.plot_style import style_heatmap_axes
from app.saved_conditions import summarize_conditions
from app.drag_drive import DUAL_SIGNALS
from app.analysis_csv_export import csv_bytes, cut_has_traces, validate_csv_path, temporary_path, write_bytes_atomic
from app.export_paths import (EXPORT_COMPONENT_LIMIT, EXPORT_PATH_LIMIT, ordinary_path,
                              validate_export_path, windows_path_length)
from app.plot_snapshot import save_snapshot, load_snapshot

CHANNELS = ("Ibias2_Keithley", "Ids_DC", "Ids_X", "Ids_Y", "Ids_Keithley", *DUAL_SIGNALS)
OVERVIEW_CHANNELS = (("I_drag_X", "Drag X"), ("I_drag_Y", "Drag Y"),
                     ("I_drive_X", "Drive X"), ("I_drive_Y", "Drive Y"))
DPI = 150
MAP_EXPORT_DPI = 96
MAP_EXPORT_SIZE = (4.5, 3.05)
MAP_EXPORT_RECT = (.69, .49, 3., 2.25)


def analysis_image_info(snapshot):
    if snapshot.get("map"):
        width, height = (int(side * MAP_EXPORT_DPI) for side in MAP_EXPORT_SIZE)
        return {"width": width, "height": height, "dpi": MAP_EXPORT_DPI}
    overview = snapshot.get("panels") and snapshot["view"].get("layout") not in ("overlay", "two")
    width, height = (2400, 1800) if overview else (1200, 900)
    return {"width": width, "height": height, "dpi": DPI}


def _current_scale(snapshot):
    if snapshot.get("y_unit") != "A":
        return 1., snapshot.get("y_unit", "")
    values = [np.asarray(t["y"]) for t in snapshot["traces"]]
    if snapshot.get("map"):
        values.append(np.asarray(snapshot["map"]["z"]))
    maximum = max((float(np.max(np.abs(v[np.isfinite(v)]))) for v in values if np.any(np.isfinite(v))), default=0)
    for factor, name in ((1., "A"), (1e-3, "mA"), (1e-6, "µA"), (1e-9, "nA"), (1e-12, "pA")):
        if maximum >= factor or name == "pA":
            return factor, name
    return 1., "A"


def _trace_scale(snapshot):
    if snapshot.get("cut_secondary") or measured_cut_signal(snapshot) != snapshot["signal"]:
        return _current_scale({"y_unit": snapshot["y_unit"], "traces": snapshot["traces"]})
    return _current_scale(snapshot)


def _cut_y_limits(snapshot, channel):
    view = snapshot["view"]
    limits = view.get("cut_y_views", {}).get(channel, {}).get("ylim")
    return view.get("ylim") if limits is None and channel == measured_cut_signal(snapshot) else limits


def _label(name, unit):
    return name + (f" ({unit})" if unit else "")


def _style(ax, heatmap=False):
    ax.tick_params(direction="in", top=True, right=True, labelsize=20)
    ax.xaxis.set_major_locator(MaxNLocator(5))
    ax.yaxis.set_major_locator(MaxNLocator(5))
    ax.xaxis.get_offset_text().set_fontsize(16)
    ax.yaxis.get_offset_text().set_fontsize(16)
    ax.set_axisbelow(True)
    if heatmap:
        style_heatmap_axes(ax)
    else:
        ax.grid(True, which="major", color="#d9dde3", linewidth=.6, alpha=.65)


def _fit_header(fig, text, left, top, right, color="black"):
    artist = fig.text(left, top, text, fontsize=16, va="top", color=color)
    # Reflow at each font size so long instrument snapshots use the full width.
    fig.canvas.draw()
    available = (right - left) * fig.bbox.width
    renderer = fig.canvas.get_renderer()
    for size in (16, 14, 12, 10, 8):
        artist.set_fontsize(size)
        artist.set_text(text)
        width = artist.get_window_extent(renderer).width
        if width > available:
            columns = max(12, int(len(text) * available / width * .96))
            artist.set_text(textwrap.fill(text, columns, break_long_words=True))
            while artist.get_window_extent(renderer).width > available and columns > 12:
                columns -= 1
                artist.set_text(textwrap.fill(text, columns, break_long_words=True))
        bounds = artist.get_window_extent(renderer)
        if bounds.width <= available and bounds.height <= fig.bbox.height * .075:
            break
    return artist


def _heatmap_snapshot(snapshot):
    """Keep standalone maps in physical units and label only their source."""
    data = snapshot["map"]
    records = [record for record in snapshot["records"] if record["path"] == data.get("path")]
    return {**{key: value for key, value in snapshot.items() if key not in ("cut_signal", "cut_secondary")},
            "x_name": data["x_name"], "x_unit": data["x_unit"],
            "y_unit": data.get("signal_unit", snapshot.get("y_unit", "")),
            "records": records or snapshot["records"], "traces": [],
            "view": {**snapshot["view"], "normalization": "raw", "fixed_value": None}}


def _draw_reversal_markers(ax, trace, factor):
    """Overlay flagged samples without changing the underlying curve."""
    x = np.asarray(trace["x"], dtype=float)
    y = np.asarray(trace["y"], dtype=float)
    flags = np.asarray(trace.get("reversal_warning", []), dtype=float)
    if flags.size != x.size or y.size != x.size:
        return None
    mask = np.isfinite(flags) & (flags != 0) & np.isfinite(x) & np.isfinite(y)
    if not np.any(mask):
        return None
    return ax.scatter(x[mask], y[mask] / factor, marker="D", s=42,
                      facecolors="#e39a16", edgecolors="#6b4200", linewidths=.8,
                      label="Readback reversal", zorder=5)


def _draw_quality_markers(ax, trace, factor):
    """Outline samples that carry a saved Field_quality_warning reason."""
    x = np.asarray(trace["x"], dtype=float)
    y = np.asarray(trace["y"], dtype=float)
    quality = trace.get("quality_warning") or ()
    if len(quality) != x.size or y.size != x.size:
        return None
    mask = np.array([bool(value) for value in quality], dtype=bool) & np.isfinite(x) & np.isfinite(y)
    if not np.any(mask):
        return None
    return ax.scatter(x[mask], y[mask] / factor, marker="s", s=64,
                      facecolors="none", edgecolors="#b87400", linewidths=1.2,
                      label="Field quality warning", zorder=4)


def _x_axis_name(snapshot, traces=None):
    """Column the plotted X values came from, when all traces agree."""
    traces = snapshot.get("traces", []) if traces is None else traces
    names = {trace.get("x_name") or snapshot["x_name"] for trace in traces}
    return names.pop() if len(names) == 1 else snapshot["x_name"]


def _compact_legend(ax, handles, labels):
    columns = 1 if len(handles) <= 8 else 2
    unique = {textwrap.fill(label, 35 if columns == 1 else 22): handle for handle, label in zip(handles, labels)}
    if unique:
        ax.legend(unique.values(), unique.keys(), loc="best", frameon=False,
                  fontsize=7, handlelength=1.5, ncol=columns)


def _draw_analysis_traces(fig, snapshot, rect, automatic, differences, pair, *, compact=False):
    ax = fig.add_axes(rect)
    factor, y_unit = _trace_scale(snapshot)
    records = {record["path"]: record for record in snapshot["records"]}
    colors = {}
    excluded = (snapshot["x_name"],)
    if snapshot.get("map"):
        excluded += (snapshot["map"]["x_name"], snapshot["map"]["y_name"])
    labels = (comparison_labels(snapshot["records"], snapshot["traces"], excluded) if not automatic else
              [trace_label(trace, records[trace["path"]], differences, True) for trace in snapshot["traces"]])
    for trace, label in zip(snapshot["traces"], labels):
        color = colors.setdefault(trace["path"], f"C{len(colors) % 10}")
        if automatic and len(records) == 1:
            color = "#dc8500" if trace.get("direction") == "backward" else "#1967d2"
        if not compact:
            label = textwrap.fill(label, 42 if not pair else 38)
        ax.plot(trace["x"], np.asarray(trace["y"]) / factor, color=color, lw=1.45,
                linestyle="--" if trace.get("direction") == "backward" else "-", label=label,
                marker=".", markersize=4)
        _draw_reversal_markers(ax, trace, factor)
        _draw_quality_markers(ax, trace, factor)
    ax.set_xlabel(_label(_x_axis_name(snapshot), snapshot.get("x_unit", "")), fontsize=22)
    ax.set_ylabel(comparison_y_label(measured_cut_signal(snapshot), y_unit,
                                     snapshot["view"].get("normalization", "raw")), fontsize=22)
    _style(ax)
    view = snapshot["view"]
    if view.get("xlim"):
        ax.set_xlim(view["xlim"])
    bounds = _cut_y_limits(snapshot, measured_cut_signal(snapshot)) if snapshot.get("map") else view.get("ylim")
    if bounds:
        ax.set_ylim(np.asarray(bounds) / factor)
    ax.set_xscale(view.get("xscale", "linear"))
    ax.set_yscale(view.get("yscale", "linear"))
    if view.get("legend", True) and ax.lines:
        # More curves need compact text; the default two-direction export stays 16 pt.
        handles, labels = ax.get_legend_handles_labels()
        if compact:
            entries = [(handle, label) for handle, label in zip(handles, labels)
                       if len(ax.lines) > 1 or handle not in ax.lines]
            _compact_legend(ax, [handle for handle, _ in entries], [label for _, label in entries])
            return ax
        unique = dict(zip(labels, handles))
        legend = ax.legend(unique.values(), unique.keys(), loc="best", frameon=False, fontsize=16,
                  ncol=2 if automatic and len(ax.lines) <= 2 else 1, columnspacing=.8, handlelength=1.5)
        fig.canvas.draw()
        for size in (16, 14, 12, 10, 8):
            for text in legend.get_texts():
                text.set_fontsize(size)
            bounds = legend.get_window_extent(fig.canvas.get_renderer())
            if bounds.width < ax.bbox.width * .95 and bounds.height < ax.bbox.height * .8:
                break
    return ax


def build_overlay_figure(snapshot):
    """Draw two full-resolution channels on a common X axis."""
    view = snapshot["view"]
    dual = view.get("overlay_axis") == "dual"
    fig = Figure(figsize=(8, 6), dpi=DPI, facecolor="white")
    FigureCanvasAgg(fig)
    title, detail, _ = captions(snapshot)
    heading = _fit_header(fig, title, .145, .985, .84 if dual else .96)
    fig.canvas.draw()
    detail_top = .985 - heading.get_window_extent(fig.canvas.get_renderer()).height / fig.bbox.height - .012
    subheading = _fit_header(fig, detail, .145, detail_top, .84 if dual else .96, ".30")
    fig.canvas.draw()
    top = min(.89, detail_top - subheading.get_window_extent(fig.canvas.get_renderer()).height / fig.bbox.height - .025)
    ax = fig.add_axes((.145, .13, .70 if dual else .815, max(.35, top - .13)))
    _draw_overlay_traces(ax, snapshot)
    return fig


def _draw_overlay_traces(ax, snapshot, *, compact=False):
    view = snapshot["view"]
    order = view["overlay_channels"]
    panels = [snapshot["panels"][name] for name in order]
    dual = view.get("overlay_axis") == "dual"
    axes = [ax, ax.twinx() if dual else ax]
    combined = {"y_unit": next((p.get("y_unit", "") for p in panels if p.get("y_unit")), ""),
                "traces": [trace for panel in panels for trace in panel["traces"]]}
    shared_factor, shared_unit = _current_scale(combined)
    handles = []
    warning_handle = quality_handle = None
    excluded = (snapshot["x_name"],)
    if snapshot.get("map"):
        excluded += (snapshot["map"]["x_name"], snapshot["map"]["y_name"])
    for index, (name, panel, axis) in enumerate(zip(order, panels, axes)):
        factor, unit = _current_scale(panel) if dual else (shared_factor, shared_unit)
        labels = comparison_labels(panel["records"], panel["traces"], excluded)
        for trace, label in zip(panel["traces"], labels):
            line, = axis.plot(trace["x"], np.asarray(trace["y"]) / factor,
                              color=("#2978d5", "#cf650b")[index], lw=1.45,
                              linestyle="--" if trace.get("direction") == "backward" else "-",
                              label=f"{name} · {label}")
            handles.append(line)
            marker = _draw_reversal_markers(axis, trace, factor)
            if warning_handle is None and marker is not None:
                warning_handle = marker
            marker = _draw_quality_markers(axis, trace, factor)
            if quality_handle is None and marker is not None:
                quality_handle = marker
        panel_view = view.get("channel_views", {}).get(name, panel.get("view", {}))
        if panel_view.get("ylim") and (dual or index == 0):
            axis.set_ylim(np.asarray(panel_view["ylim"]) / factor)
        if dual:
            axis.set_ylabel(comparison_y_label(name, unit, view.get("normalization", "raw")), fontsize=18,
                            color=("#2978d5", "#cf650b")[index])
            axis.tick_params(axis='y', colors=("#2978d5", "#cf650b")[index])
    ax.set_xlabel(_label(_x_axis_name(snapshot, combined["traces"]), snapshot.get("x_unit", "")), fontsize=22)
    if not dual:
        ax.set_ylabel(comparison_y_label(" / ".join(order), shared_unit, view.get("normalization", "raw")), fontsize=18)
    _style(ax)
    if dual:
        axes[1].tick_params(direction="in", labelsize=20)
        axes[1].yaxis.set_major_locator(MaxNLocator(5))
    first_view = view.get("channel_views", {}).get(order[0], panels[0].get("view", {}))
    limits = first_view.get("xlim") or view.get("xlim")
    if limits:
        ax.set_xlim(limits)
    ax.set_xscale(view.get("xscale", "linear"))
    for axis in dict.fromkeys(axes):
        axis.set_yscale(view.get("yscale", "linear"))
    if compact and all(len(panel["traces"]) <= 1 for panel in panels):
        if len({trace["path"] for trace in combined["traces"]}) <= 1:
            handles.clear()
    handles.extend(handle for handle in (warning_handle, quality_handle) if handle is not None)
    if view.get("legend", True) and handles:
        labels = [line.get_label() for line in handles]
        if compact:
            _compact_legend(ax, handles, labels)
        else:
            ax.legend(handles, labels, loc="best", frameon=False, fontsize=10)
    return axes[1]


def _cut_overlay(snapshot):
    left_signal = measured_cut_signal(snapshot)
    secondary = snapshot["cut_secondary"]
    panels = {}
    for name, series in ((left_signal, snapshot), (secondary["signal"], secondary)):
        paths = {trace["path"] for trace in series["traces"]}
        panels[name] = {"traces": series["traces"], "y_unit": series["y_unit"],
                        "records": [record for record in snapshot["records"] if record["path"] in paths]}
    view = snapshot["view"]
    channel_views = {name: {"ylim": _cut_y_limits(snapshot, name)} for name in panels}
    return {**snapshot, "panels": panels,
            "view": {**view, "overlay_channels": list(panels), "overlay_axis": "dual",
                     "channel_views": channel_views}}


def build_two_figure(snapshot):
    """Render two channels as separate plots with common X and independent Y."""
    fig = Figure(figsize=(8, 6), dpi=DPI, facecolor="white")
    FigureCanvasAgg(fig)
    title, detail, differences = captions(snapshot)
    heading = _fit_header(fig, title, .145, .985, .96)
    fig.canvas.draw()
    detail_top = .985 - heading.get_window_extent(fig.canvas.get_renderer()).height / fig.bbox.height - .012
    subheading = _fit_header(fig, detail, .145, detail_top, .96, ".30")
    fig.canvas.draw()
    top = min(.89, detail_top - subheading.get_window_extent(fig.canvas.get_renderer()).height / fig.bbox.height - .025)
    gap = .105
    height = max(.16, (top - .13 - gap) / 2)
    axes = []
    for index, channel in enumerate(snapshot["view"]["overlay_channels"]):
        panel = snapshot["panels"][channel]
        panel_view = {**panel["view"], **snapshot["view"].get("channel_views", {}).get(channel, {})}
        panel = {**panel, "view": panel_view}
        bottom = .13 + (1 - index) * (height + gap)
        axis = _draw_analysis_traces(fig, panel, (.145, bottom, .815, height), False, differences, True)
        axis.set_title(channel, fontsize=14, pad=5)
        axis.set_ylabel(axis.get_ylabel(), fontsize=18)
        axis.tick_params(labelsize=16)
        color = ('#2978d5', '#cf650b')[index]
        for line in axis.lines:
            line.set_color(color)
            if len(line.get_xdata()) > 200:
                line.set_marker('None')
        if axis.get_legend():
            for line in axis.get_legend().get_lines():
                line.set_color(color)
        if index == 0:
            axis.set_xlabel('')
            axis.tick_params(labelbottom=False)
        if axes:
            axis.sharex(axes[0])
        axes.append(axis)
    fig.canvas.draw()
    return fig


def _draw_heatmap(fig, snapshot, rect, colorbar_rect):
    data, view = snapshot["map"], snapshot["view"]
    factor, unit = _current_scale({"y_unit": data.get("signal_unit", snapshot.get("y_unit", "")),
                                   "traces": [], "map": data})
    axis = fig.add_axes(rect)
    image = axis.pcolormesh(data["x"], data["y"], np.asarray(data["z"]) / factor,
                            shading="auto", cmap=view.get("cmap", "RdBu_r"))
    if view.get("clim"):
        image.set_clim(np.asarray(view["clim"]) / factor)
    axis.set_xlabel(_label(data["x_name"], data["x_unit"]), fontsize=22)
    axis.set_ylabel(_label(data["y_name"], data["y_unit"]), fontsize=22)
    _style(axis, heatmap=True)
    if view.get("map_xlim"):
        axis.set_xlim(view["map_xlim"])
    if view.get("map_ylim"):
        axis.set_ylim(view["map_ylim"])
    bar = fig.colorbar(image, cax=fig.add_axes(colorbar_rect))
    bar.ax.tick_params(labelsize=14)
    bar.set_label(_label(snapshot["signal"], unit), fontsize=16)
    bar.ax.yaxis.get_offset_text().set_fontsize(14)
    return axis


def _build_compact_2d_figure(snapshot, *, map_only):
    fig = Figure(figsize=MAP_EXPORT_SIZE, dpi=MAP_EXPORT_DPI, facecolor="white", layout="none")
    FigureCanvasAgg(fig)
    width, height = MAP_EXPORT_SIZE
    left, bottom, plot_width, plot_height = MAP_EXPORT_RECT

    def rectangle(x, w):
        return (x / width, bottom / height, w / width, plot_height / height)

    rect = rectangle(left, plot_width)
    if map_only:
        map_axis = _draw_heatmap(fig, snapshot, rect, rectangle(left + plot_width + .05, .09))
        map_axis.set_title(snapshot["signal"], fontsize=9, pad=4)
    else:
        if snapshot.get("cut_secondary"):
            cut_axis = fig.add_axes(rect)
            _draw_overlay_traces(cut_axis, _cut_overlay(snapshot), compact=True)
        else:
            cut_axis = _draw_analysis_traces(fig, snapshot, rect, False, {}, False, compact=True)
        cut_axis.set_title(cut_coordinate_label(snapshot), fontsize=9, pad=4)
        if cut_axis.get_xscale() == "linear":
            # Outermost X ticks would compete with Y tick labels at the corners.
            cut_axis.xaxis.set_major_locator(MaxNLocator(5, prune="both", min_n_ticks=3))
    for axis in fig.axes:
        axis.tick_params(axis="both", labelsize=8, pad=2, length=3)
        for coordinate in (axis.xaxis, axis.yaxis):
            coordinate.label.set_fontsize(9)
            coordinate.labelpad = 3
            coordinate.get_offset_text().set_fontsize(8)
    if status := acquisition_status_label(r for r in snapshot["records"] if r.get("status") != "running"):
        fig.text(.015, .98, status, va="top", fontsize=8, color=".30")
    return fig


def build_analysis_figure(snapshot, cut_only=False, automatic=False, *, map_only=False):
    if snapshot.get('panels') and not cut_only and not map_only:
        if snapshot['view'].get('layout') == 'overlay':
            return build_overlay_figure(snapshot)
        if snapshot['view'].get('layout') == 'two':
            return build_two_figure(snapshot)
        return build_quick_overview(snapshot)
    from app.map_view import resolved_map_view
    snapshot = resolved_map_view(snapshot)
    if map_only:
        snapshot = _heatmap_snapshot(snapshot)
    if snapshot.get("map") and (map_only or cut_only) and not automatic:
        return _build_compact_2d_figure(snapshot, map_only=map_only)
    draw_map = bool(snapshot.get("map")) and not cut_only
    pair = draw_map and not map_only
    dual_cut = bool(snapshot.get("map") and snapshot.get("cut_secondary"))
    fig = Figure(figsize=(16 if pair else 8, 6), dpi=DPI, facecolor="white")
    FigureCanvasAgg(fig)
    title, detail, differences = captions(snapshot, automatic, cut_only=cut_only)
    left, right = (.085, .97) if pair else (.145, .96)
    heading = _fit_header(fig, title, left, .985, right)
    fig.canvas.draw()
    detail_top = .985 - heading.get_window_extent(fig.canvas.get_renderer()).height / fig.bbox.height - .012
    subheading = _fit_header(fig, detail, left, detail_top, right, ".30")
    fig.canvas.draw()
    plot_top = min(.89, detail_top - subheading.get_window_extent(fig.canvas.get_renderer()).height / fig.bbox.height - .025)
    height = max(.35, plot_top - .13)
    axes = []
    right_axis = None
    if not map_only:
        rect = (.59, .13, .37, height) if pair else (.145, .13, .815, height)
        if dual_cut:
            cut_axis = fig.add_axes((*rect[:2], .31 if pair else .70, height))
            right_axis = _draw_overlay_traces(cut_axis, _cut_overlay(snapshot))
            axes.append(cut_axis)
        else:
            axes.append(_draw_analysis_traces(fig, snapshot, rect, automatic, differences, pair))
    if draw_map:
        rect = (.085, .13, .33, height) if pair else (.145, .13, .65, height)
        colorbar_rect = (.437, .13, .012, height) if pair else (.82, .13, .025, height)
        axes.append(_draw_heatmap(fig, snapshot, rect, colorbar_rect))
    # Expand the left margin only when scientific notation/long labels need it.
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    for axis in axes:
        bounds = axis.yaxis.label.get_window_extent(renderer)
        extra_left = max(0, 6 - bounds.x0) / fig.bbox.width
        extra_right = 0.
        if right_axis is not None and axis is cut_axis:
            bounds = right_axis.yaxis.label.get_window_extent(renderer)
            extra_right = max(0, bounds.x1 + 6 - fig.bbox.width) / fig.bbox.width
        if extra_left or extra_right:
            rect = axis.get_position()
            axis.set_position((rect.x0 + extra_left, rect.y0, rect.width - extra_left - extra_right, rect.height))
    return fig


def build_quick_overview(snapshot):
    """Render the native live four-panel snapshot in the detached Agg process.

    Each panel carries its own physical Y limits; X is shared exactly as in the
    Qt Quick view. Numeric samples are the full frozen buffers, not screen pixels.
    """
    fig = Figure(figsize=(16, 12), dpi=DPI, facecolor='white')
    FigureCanvasAgg(fig)
    title, detail, differences = captions(snapshot)
    heading = _fit_header(fig, title, .08, .985, .97)
    fig.canvas.draw()
    detail_top = .985 - heading.get_window_extent(fig.canvas.get_renderer()).height / fig.bbox.height - .012
    subheading = _fit_header(fig, detail, .08, detail_top, .97, '.30')
    fig.canvas.draw()
    top = min(.90, detail_top - subheading.get_window_extent(fig.canvas.get_renderer()).height / fig.bbox.height - .035)
    panel_height = (top - .22) / 2
    axes = []
    order = snapshot['view'].get('channel_order', list(snapshot['panels']))
    for i, channel in enumerate(order[:4]):
        data = snapshot['panels'][channel]
        left = .09 + (i % 2) * .50
        bottom = .10 + (1 - i // 2) * (panel_height + .12)
        ax = _draw_analysis_traces(fig, data, (left, bottom, .37, panel_height), False, differences, True)
        ax.set_title(channel, fontsize=18, pad=8)
        if axes:
            ax.sharex(axes[0])
        axes.append(ax)
    fig.canvas.draw()
    return fig


@contextmanager
def _stage_png(fig, output, metadata):
    temporary = None
    try:
        temporary = temporary_path(output)
        fig.savefig(temporary, dpi=fig.dpi, format="png", transparent=False, facecolor="white",
                    metadata=metadata, bbox_inches=fig.bbox_inches)
        yield temporary
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        fig.clear()


def _write_png(fig, output, title, detail, sources=None, *, view_path=None):
    try:
        output = validate_export_path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        fig.clear()
        raise
    metadata = {"Title": title, "Description": detail}
    if sources:
        metadata['SourceFiles'] = json.dumps(sources, ensure_ascii=False)
    if view_path is not None:
        metadata["TransportAnalysisView"] = str(view_path)
    with _stage_png(fig, output, metadata) as temporary:
        os.replace(temporary, output)


def _run_png_paths(source, product):
    from app.analysis_export import compact_stem

    compact = compact_stem(source.stem)
    suffix = f"_run_{product}.png"
    full = source.with_name(compact + suffix)
    if (windows_path_length(full) <= EXPORT_PATH_LIMIT
            and windows_path_length(full.name) <= EXPORT_COMPONENT_LIMIT):
        yield validate_export_path(full)

    # Identify a shortened source name even when its timestamp or condition text cannot fit.
    digest = hashlib.sha256(source.name.encode("utf-8")).hexdigest()[:12]
    for version in count(1):
        token = digest if version == 1 else f"{digest}-{version:02d}"
        short = source.with_name(token + suffix)
        room = min(EXPORT_PATH_LIMIT - windows_path_length(short),
                   EXPORT_COMPONENT_LIMIT - windows_path_length(short.name)) - 1
        prefix = compact.encode("utf-16-le")[:max(0, room) * 2].decode("utf-16-le", errors="ignore").rstrip(" ._-")
        yield validate_export_path(short.with_name(f"{prefix}-{short.name}") if prefix else short)


def _owns_run_png(path, metadata):
    try:
        if path.is_symlink() or not path.is_file():
            return False
        with Image.open(path, formats=["PNG"]) as image:
            return all(image.info.get(key) == metadata[key] for key in ("SourceFiles", "TransportRunPlot"))
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return False


def _write_run_png(fig, source, product, title, detail):
    metadata = {"Title": title, "Description": detail,
                "SourceFiles": json.dumps([str(source)], ensure_ascii=False), "TransportRunPlot": product}
    paths = _run_png_paths(source, product)
    try:
        first = next(paths)
    except Exception:
        fig.clear()
        raise
    with _stage_png(fig, first, metadata) as temporary:
        for output in chain((first,), paths):
            try:
                with output.open("xb"):
                    pass
            except FileExistsError:
                if not _owns_run_png(output, metadata):
                    continue
                os.replace(temporary, output)
            except PermissionError:
                # Windows reports an existing directory as access denied for exclusive open.
                if output.is_dir():
                    continue
                raise
            else:
                try:
                    os.replace(temporary, output)
                except OSError:
                    output.unlink(missing_ok=True)
                    raise
            return output


def _description(snapshot, detail):
    secondary = snapshot.get("cut_secondary")
    _factor, unit = _trace_scale(snapshot)
    map_data = snapshot.get("map")
    map_y = f"Y: {_label(map_data['y_name'], map_data['y_unit'])}" if map_data else ""
    normalization = snapshot['view'].get('normalization', 'raw')
    signal_label = comparison_y_label(measured_cut_signal(snapshot), unit, normalization)
    right_label = ""
    if secondary:
        _, right_unit = _current_scale(secondary)
        right_label = "Right Y: " + comparison_y_label(secondary['signal'], right_unit, normalization)
    return " · ".join(filter(None, (detail, f"X: {_label(_x_axis_name(snapshot), snapshot.get('x_unit', ''))}",
                                    map_y, f"Signal: {signal_label}", right_label)))


def build_run_figure(snapshot, panels=None):
    """A standalone heatmap or fixed Drag/Drive overview, with no live view state."""
    overview = panels is not None
    fig = Figure(figsize=(16, 12) if overview else (8, 6), dpi=DPI, facecolor="white")
    FigureCanvasAgg(fig)
    title, detail, _ = captions(snapshot, automatic=True)
    left = .065 if overview else .145
    heading = _fit_header(fig, title, left, .985, .96)
    detail_top = .985 - heading.get_window_extent(fig.canvas.get_renderer()).height / fig.bbox.height - .012
    subheading = _fit_header(fig, detail, left, detail_top, .96, ".30")
    fig.canvas.draw()
    plot_top = min(.91 if overview else .89,
                   detail_top - subheading.get_window_extent(fig.canvas.get_renderer()).height / fig.bbox.height - .025)
    fig.set_layout_engine("constrained", rect=(0, 0, 1, plot_top), h_pad=.12, w_pad=.12)
    if overview:
        axes = fig.subplots(2, 2, sharex=True, sharey=False).ravel(order="F")
        items = [(panels.get(signal), label) for signal, label in OVERVIEW_CHANNELS]
    else:
        axes, items = [fig.subplots()], [(snapshot, "")]
    for ax, (data, label) in zip(axes, items):
        if label:
            ax.set_title(label, fontsize=20, pad=10)
        _style(ax, heatmap=bool((data or snapshot).get("map")))
        if data is None:
            ax.text(.5, .5, "No finite data", ha="center", va="center", transform=ax.transAxes, fontsize=16, color=".4")
            continue
        factor, unit = _current_scale(data)
        ax.set_xlabel(_label(_x_axis_name(data), data.get("x_unit", "")), fontsize=22)
        if data.get("map"):
            grid = data["map"]
            # Mask missing cells explicitly; no interpolation or averaging of repeated points.
            mesh = ax.pcolormesh(grid["x"], grid["y"], np.ma.masked_invalid(np.asarray(grid["z"]) / factor),
                                shading="auto", cmap="viridis")
            ax.set_ylabel(_label(grid["y_name"], grid["y_unit"]), fontsize=22)
            bar = fig.colorbar(mesh, ax=ax, pad=.025, fraction=.05)
            bar.set_label(_label(label or data["signal"], unit), fontsize=18)
            bar.ax.tick_params(labelsize=16)
            bar.ax.yaxis.get_offset_text().set_fontsize(14)
        else:
            record = data["records"][0]
            for trace in data["traces"]:
                backward = trace.get("direction") == "backward"
                ax.plot(trace["x"], np.asarray(trace["y"]) / factor,
                        color="#dc8500" if backward else "#1967d2", linestyle="--" if backward else "-",
                        lw=1.45, marker=".", markersize=4,
                        label=textwrap.fill(trace_label(trace, record, {}, True), 36))
                _draw_reversal_markers(ax, trace, factor)
                _draw_quality_markers(ax, trace, factor)
            ax.set_ylabel(_label(label or data["signal"], unit), fontsize=22)
            # Long scans can contain hundreds of row/pass segments: keep the legend bounded.
            if len(ax.lines) <= 8:
                handles, labels = ax.get_legend_handles_labels()
                unique = dict(zip(labels, handles))
                ax.legend(unique.values(), unique.keys(), loc="best", frameon=False, fontsize=12)
    fig.canvas.draw()
    return fig


def _run_snapshot(record, x_name, signal, slow_axis=None):
    snapshot = {"mode": "map" if slow_axis else "curve", "kind": record.measurement, "signal": signal,
                "x_name": x_name, "records": [asdict(record)], "traces": [], "view": {"legend": True}}
    snapshot["records"][0]["path"] = str(record.path)
    if slow_axis:
        grid = load_map(record.path, x_name, slow_axis, signal)
        snapshot.update(x_unit=grid.x_unit, y_unit=grid.signal_unit, map=asdict(grid))
        snapshot["map"]["path"] = str(grid.path)
        return snapshot, [f"{record.path.name}: {warning}" for warning in grid.warnings]
    traces, warnings = comparison_traces([record], x_name, signal)
    if not traces:
        return None, warnings
    snapshot.update(x_unit=traces[0].x_unit or record.units.get(x_name, ""),
                    y_unit=traces[0].y_unit or record.units.get(resolve_column(record.columns, signal), ""),
                    traces=[asdict(trace) for trace in traces])
    for trace in snapshot["traces"]:
        trace["path"] = str(trace["path"])
    return snapshot, warnings


def export_analysis(snapshot, output=None, cut_only=False, *, heatmap_only=False):
    from app.map_view import resolved_map_view
    snapshot = resolved_map_view(snapshot)
    if heatmap_only and (cut_only or not snapshot.get("map")):
        raise ValueError("Heatmap-only export requires a displayed map and cannot be combined with cut-only export")
    paired_samples = any(panel.get("traces") for panel in snapshot.get("panels", {}).values())
    if not cut_has_traces(snapshot) and not paired_samples and (cut_only or not snapshot.get("map")):
        raise ValueError("No displayed curves to export")
    if output is None:
        from app.analysis_export import export_automatic
        return export_automatic(snapshot, cut_only=cut_only, heatmap_only=heatmap_only)
    output = ordinary_path(output).with_suffix(".png")
    output.parent.mkdir(parents=True, exist_ok=True)
    separate_map = bool(snapshot.get("map")) and not cut_only and not heatmap_only
    kinds = (["heatmap"] + (["cut"] if cut_has_traces(snapshot) else [])) if separate_map else ["heatmap" if heatmap_only else "cut" if cut_only else "curve"]
    original, count = output, 1
    while True:
        sidecar = output.with_name(output.stem + "_view.json")
        outputs = [output.with_name(f"{output.stem}_{kind}.png") for kind in kinds] if separate_map else [output]
        csv_outputs = [target.with_suffix('.csv') for target in outputs]
        for target in csv_outputs:
            validate_csv_path(target)
        for target in [sidecar, *outputs]:
            validate_export_path(target)
        reserved = []
        try:
            for target in [sidecar, *outputs, *csv_outputs]:
                with target.open("xb"):
                    pass
                reserved.append(target)
            break
        except OSError as exc:
            for target in reserved:
                target.unlink(missing_ok=True)
            if not isinstance(exc, FileExistsError):
                raise
        count += 1
        output = original.with_name(f"{original.stem}_{count:02d}.png")
    temporary = None
    try:
        view = {**snapshot["view"], "signal": snapshot["signal"], "x": snapshot.get("map", {}).get("x_name", snapshot["x_name"]),
                "kind": snapshot["kind"], "map_y": snapshot.get("map", {}).get("y_name", "None (1D)"),
                "cut_only": bool(cut_only), "heatmap_only": bool(heatmap_only)}
        payload = {"schema": "transport_plot_view_v1", "sources": snapshot["records"], "view": view,
                   "image": analysis_image_info(snapshot),
                   "images": [{"path": str(target), "kind": kind} for target, kind in zip(outputs, kinds)],
                   "csv_files": [{"path": str(target), "kind": kind} for target, kind in zip(csv_outputs, kinds)],
                   "warnings": snapshot.get("warnings", [])}
        for target, kind, image in zip(outputs, kinds, payload["images"]):
            rendered = _heatmap_snapshot(snapshot) if kind == "heatmap" else snapshot
            title, detail, _ = captions(rendered, cut_only=kind == "cut")
            figure = build_analysis_figure(rendered, cut_only=kind == "cut", map_only=kind == "heatmap")
            _write_png(figure, target, title, _description(rendered, detail),
                       [record['path'] for record in rendered['records']], view_path=sidecar)
            image["sha256"] = hashlib.sha256(target.read_bytes()).hexdigest()
        for target, kind in zip(csv_outputs, kinds):
            write_bytes_atomic(target, csv_bytes(snapshot, kind))
        temporary = temporary_path(sidecar)
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, sidecar)
        return {"outputs": [str(target) for target in outputs], "csv_outputs": [str(target) for target in csv_outputs],
                "view_path": str(sidecar), "warnings": snapshot.get("warnings", [])}
    except Exception:
        for target in reserved:
            target.unlink(missing_ok=True)
        raise
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _run_record(path, metadata):
    path = ordinary_path(path)
    headers, units, rows, _warnings = read_csv_snapshot(path)
    if metadata.get("measurement") == "bfield_transport" and not units:
        units = {name: "A" if name in CHANNELS or name == "Keithley_current" else "T" if name in {"B_measured_T", "B_target_T"} else "V" if name in {"Vtg", "Vbg", "Vds", "Bias2", "Bias2_measured", "Doping", "E-field"} else "" for name in headers}
    metadata = {**metadata, "csv_conditions": summarize_conditions(headers, units, rows)}
    stat = path.stat()
    return HistoryRecord(path, metadata.get("measurement", ""), metadata.get("created_at", metadata.get("updated_at", "")),
                         metadata.get("status", "unknown"), "", headers, units, metadata, (stat.st_mtime_ns, stat.st_size))


def export_run(job):
    meta_path = job.get("metadata_path")
    metadata = json.loads(Path(meta_path).read_text(encoding="utf-8-sig")) if meta_path and Path(meta_path).exists() else {}
    if metadata.get("status") == "running":
        return {"outputs": [], "warnings": ["Run metadata is still running; PNG skipped until cleanup completes"]}
    if not metadata.get("measurement"):
        metadata["measurement"] = job.get("measurement", "bfield_transport" if metadata.get("schema") == "bfield_transport_manifest_v1" else "")
    if job.get("device_id") and not metadata.get("save_root"):
        metadata["save_root"] = {"device_id": job["device_id"]}
    paths = metadata.get("csv_paths") or job.get("csv_paths") or ([metadata["csv_path"]] if metadata.get("csv_path") else [])
    params = metadata.get("params", {})
    slow_axis = params.get("axis_slow") if metadata.get("measurement") in {"map_2d", "sweep_1d"} else None
    slow_axis = None if slow_axis in (None, "None", "") else slow_axis
    outputs, warnings = [], []
    for path in dict.fromkeys(paths):
        try:
            record = _run_record(path, metadata)
            chain = metadata.get("signal_chain") or metadata.get("validation", {}).get("calibration", {}).get("signal_chain", {})
            dual = bool(chain.get("drag_drive", {}).get("enabled")) or all(signal in record.columns for signal, _label in OVERVIEW_CHANNELS)
            # Preserve the existing ordinary-mode export policy; dual grids get true heatmaps.
            if slow_axis and not dual:
                continue
            default = {"vds_sweep": "Vds", "photocurrent": "Wavelength", "bfield_transport": "B_measured_T"}.get(record.measurement, params.get("axis_fast", "Vtg"))
            x_name = params.get("axis_fast") if slow_axis else params.get("plot_x_resolved") or default
            if resolve_column(record.columns, x_name) not in record.columns and x_name != "Step Index":
                raise ValueError(f"Saved X axis {x_name} is absent")
            panels = {}
            suffix = "_heatmap" if slow_axis else ""
            for signal in CHANNELS:
                if resolve_column(record.columns, signal) not in record.columns:
                    continue
                try:
                    snapshot, problems = _run_snapshot(record, x_name, signal, slow_axis)
                    if snapshot is None:
                        if signal in DUAL_SIGNALS:
                            warnings.extend(f"{signal}: {problem}" for problem in problems)
                        continue
                    warnings.extend(problems)
                    panels[signal] = snapshot
                    title, detail, _ = captions(snapshot, automatic=True)
                    figure = build_run_figure(snapshot) if slow_axis else build_analysis_figure(snapshot, automatic=True)
                    target = _write_run_png(figure, record.path, signal + suffix, title, _description(snapshot, detail))
                    outputs.append(str(target))
                except (OSError, ValueError, csv.Error) as exc:
                    warnings.append(f"{record.path.name} · {signal}: {exc}")
            if dual and panels:
                template = {**next(iter(panels.values())), "signal": "Drag / Drive"}
                title, detail, _ = captions(template, automatic=True)
                descriptions = []
                for signal, label in OVERVIEW_CHANNELS:
                    if signal in panels:
                        descriptions.append(_description(panels[signal], label))
                    else:
                        warnings.append(f"{record.path.name} · {signal}: no finite data for overview")
                        descriptions.append(f"{label}: No finite data")
                target = _write_run_png(build_run_figure(template, panels), record.path, "DD_2x2" + suffix,
                                        title, " · ".join(filter(None, (detail, *descriptions))))
                outputs.append(str(target))
        except (OSError, ValueError, csv.Error) as exc:
            warnings.append(f"{Path(path).name}: {exc}")
    return {"outputs": outputs, "warnings": list(dict.fromkeys(warnings))}
