# Analysis and exports

These instructions use the default Qt Quick frontend. Widgets-specific export behavior is described separately below. For acquisition and safety, see the [Measurement guide](measurement-guide.md); for launch options, see [Setup and launch](user-setup.md).

## Open Analysis and browse saved measurements

Select **Analysis** (or press **Ctrl+Alt+H** in the main window) to open the independent **Transport — Analysis** window for saved measurements. The main button shows **Opening…** until the viewer reports ready; failures show a retry action and explanation. Initial file indexing continues in the Analysis window with a loading indicator. It defaults to the current operator/device directory, searches its date/type subfolders, and shows **All dates**, newest first. Vds Sweep, Gate Scan, 2D Map, B-field Gate Scan, B-field Sweep and Photocurrent each have their own history page; selections do not mix across types. Use **Browse folder…** for another directory, or **Follow current device** to resume following Sample & files. Date filters and search remain available.

The full-height file list is on the left, with time, filename, conditions and status shown on separate lines. Drag the divider to resize it, or click **Expand list** to use the whole content area. **Compare files** restores the split layout without losing checks or plots. Check files to overlay curves. Choose X, signal and direction; forward/unknown traces are solid and backward traces are dashed. Condition blocks and snake rows stay separate, source order is preserved, and units must match. Selections and display choices are remembered per folder and measurement type. The plot toolbar supports zoom and pan; use **Export PNG + CSV** above the plots to save the displayed view.

On the Quick B-field Sweep page, **Second Y** adds another saved signal to one plot. Choose **Independent left / right Y axes** for separate scales. Available signals come from finite values in the selected files and include recorded raw voltages, measured Vds and temperatures where present. Export preserves both signals and their axis settings.

Other Analysis window controls:

- **Dark theme** toggles the window's dark appearance.
- **Auto refresh** (on by default, remembered) controls the background reload of new and growing files. Turn it off to keep the current preview steady while a measurement is still writing; **Refresh** or **F5** still updates on demand, and turning it back on catches up immediately.
- **Ctrl+F** focuses and selects the search box.
- **Clear filters** resets the search text and date filter to **All dates**; **Clear selection** unchecks all selected files.
- The status line below the plots can be expanded with **Details (N)…**, which opens the full status text in a dialog; **Copy all details** copies them to the clipboard.
- On the **2D Map** page, **Infer axes** (on by default) infers the map's X and Y axes from its primary source file; choosing an X or Y axis manually turns it off.

Long filenames wrap at underscores, with character wrapping for oversized components, and row heights follow the list width. When an existing CSV grows, background refresh updates its data without resetting the list's current row or scroll position. Unchanged refreshes do not rewrite saved view preferences. Use **Reload analysis** to apply analysis UI changes while Transport remains open.

**Restore view…** also opens a Live data overlay or **2 plots** export, restoring its two signals,
shared or independent Y axes, separate plots, and saved ranges. Missing channels remain empty with a
warning. Exporting again retains both full-resolution channels; selecting a Signal
returns to the normal single-signal comparison.

On continuous B-field runs, the field coordinate follows the signal's own timing. For `Ids_Keithley` (or legacy `Keithley_current`) the X values come from `B_Keithley_T`, and for `Ibias2_Keithley` from `B_Bias2_T`, i.e. the field when that meter was read. If the column is absent (for example stepped runs) `B_measured_T` is used. The exported CSV names the column actually used for each trace; the plot and PNG axis do the same when all displayed traces share one field column, and otherwise keep `B_measured_T`.

In B-field analysis plots and exported PNGs, points flagged with a readback reversal are drawn as amber diamonds (legend entry **Readback reversal**); points with saved `Field_quality_warning` text (for example `coverage_gap` or `endpoint_offset`) are outlined with hollow amber squares (legend entry **Field quality warning**). In the exported analysis CSV, a trace with a readback-reversal point gains a `Readback reversal` column (1/0) after its X/Y pair, and a trace with warning text gains a `Field quality warning` column holding that text. Data without flagged points exports exactly as before.

Signal and coordinate selectors are populated from finite, overlapping values in the checked files, including the current direction and pass filters. Missing columns, all-NaN data and undefined Drag/Drive ratios are omitted. Curve and 1D-map comparisons use available data across the checked files; a 2D heatmap uses its primary map source. If a saved signal or coordinate is unavailable, the viewer selects a compatible alternative and reports the change. With no usable data the selectors are disabled and explain what selection or filter needs attention. File inspection runs in the background, and checking a file updates its row without rebuilding the entire list.

For saved **Single Drag** runs, the initial signal prefers `I_drag_X`; **Single Drive** prefers `I_drive_X`. An explicitly chosen, usable signal is retained across refreshes and view restore. For mixed roles or older files without role metadata, the viewer uses the available saved channels. Separate single-role acquisitions are never paired automatically to calculate Drag/Drive ratios.

Above the plot, the file count distinguishes checked files from files that actually contribute finite plotted points. **File details…** lists contributing files and explains skipped files, such as a missing channel, incompatible units, no finite data, or a direction/pass/cut with no matching points. Heatmaps identify their primary source separately from comparison cuts; restored multi-channel views report each channel separately. Search and date filters do not uncheck files: the file sidebar explicitly reports how many selected files are hidden by those filters.

Background checks wait four seconds after the previous scan finishes. Unchanged checks keep the current view and export controls available; changes to unselected files update the file list without rebuilding selected curves. Search text appears immediately and filters the list after a 150 ms typing pause. **Refresh** / **F5** still requests an immediate scan.

Closing the Analysis window leaves measurements running. Select **Analysis** again to reopen it or focus the existing window. From the project root, the default Quick viewer can also run independently:

```powershell
.\.venv\Scripts\python.exe transport_UI.py --history --folder "D:\path\to\measurements"
```

For an extracted EXE release, open PowerShell in the extracted `Transport` folder and run `.\Transport.exe --history --folder "D:\path\to\measurements"`. The older `python transport_history_viewer.py --folder <measurement-directory>` command opens the retained Widgets viewer; it is not the default Quick history entry.

## Comparison, normalization and Drag/Drive ratios

**Normalize** switches between **Raw**, **Max |Y|** (`Y / max(abs(Y))`, retaining signs) and **0–1** (`(Y - min(Y)) / (max(Y) - min(Y))`). Each displayed direction/condition trace is scaled independently using its finite plotted points across the entire trace, regardless of zoom. Zero traces remain zero; constant traces become zero in 0–1 mode; missing points remain gaps. For 2D maps, **Cut scale** affects comparison cuts while the heatmap retains physical units. Normalization runs in the analysis read worker, preserves original CSV/cache values, and is remembered per measurement type and folder, including analysis reload and PNG view export/restore. Normalized axes are dimensionless and labeled with the method. Automatic measurement PNGs retain physical values.

Comparison legends combine differences in the saved measurement name and JSON settings, including lock-in phase, output amplitude, frequency, sensitivity, preamp gain, separate Drag/Drive settings and scan parameters such as sample count or delay. Shared name fragments are omitted; for example, names that differ only in `ACDCMoTe2E1` / `ACDCMoTe2E2` show those fragments. Without a saved base name, the CSV name is used after removing its acquisition timestamp. Output paths and filename bookkeeping are excluded. Shared conditions appear once in the PNG header. Only runs whose names and saved settings cannot distinguish them use `Run 1`, `Run 2`, etc. Missing metadata is shown as unknown when compared with a recorded setting. Curves use lines with point markers in both the window and PNG exports.

File conditions and export captions also identify the saved Lock-in role and **Bias 2** mode: Disabled, Fixed with its voltage, or Follow with its offset relative to Bias 1. Export conditions include the applicable Drag/Drive gain, Drive series resistance, excitation source, and independent DC channel status/gain when recorded. Missing metadata is not treated as zero or Disabled. These are display summaries; the original measurements and saved numeric precision remain unchanged.

Photocurrent condition files and new B-field Transport series resolve shared metadata through the saved `csv_paths` mapping in the same directory. Each magnetic condition receives its own saved parameters. Relative paths are resolved against the metadata file without changing it; conflicting mappings are reported rather than guessed. Older magnetic manifests without an explicit CSV mapping cannot supply these conditions automatically. Existing same-name per-CSV metadata remains supported.

The **Signal** selector includes **Drag ratio X**, **Drag ratio Y** and **Drag ratio R**: saved `I_drag_X / I_drive_X`, `I_drag_Y / I_drive_Y` and `I_drag_R / I_drive_R`. These dimensionless, point-by-point ratios work with curves, maps, cuts and normalization. If R columns are absent, magnitudes are calculated from the saved X/Y components. Zero Drive, missing or nonfinite results remain gaps with a warning. Ratios are calculated in the analysis worker and never written into the original measurement CSV.

## Maps and measured cuts

For **2D Map**, choose the map's **X axis** and **Y axis** coordinates. **Map source** selects the checked map displayed on the left; **Fixed axis** and **Value** produce cuts from all checked compatible maps on the right. Only exact measured coordinates are used. **All rows** is the default: native `PassIndex` is a slow-axis row number. A specific row/pass in **Measured cut**, or a direction can isolate rows or resolve repeated coordinates. Duplicate points are never averaged, missing cells remain blank, and a file without the requested coordinate/channel is reported separately. Use **None (1D)** for a one-axis scan saved by 2D Map.

The live heatmap marks the displayed measured cut with a dashed line at its
fixed coordinate. Fixing Y selects a horizontal row. Fixing X selects a
vertical column. The guide follows the axes during zooming and reversal.

On narrow layouts, **Heatmap** and **Measured cut** tabs replace the side-by-side plots. A missing exact cut does not prevent exporting the available heatmap.

A measured coordinate with no finite X/signal pairs is reported separately from a coordinate that was never measured. Such an empty cut is excluded from displayed traces and disables **Measured cut** and **Heatmap + cut** export; **Heatmap** export remains available when its grid has usable data.

Type the exact measured coordinate in **Value** and press **Enter**, or click a heatmap cell to use its coordinate. Scientific notation is accepted. Focusing the field shows the full value, and pressing **Esc** discards an unfinished edit. Background updates preserve the text you are typing. The cut title uses enough digits to distinguish nearby measured coordinates.

### Axis and color ranges

In Quick Analysis, **Left Y → Follow map** makes the measured cut follow the
heatmap signal. Choose a named signal in **Left Y** to keep plotting it when
you change **Map signal**. You can also choose a second signal for the right Y
axis. Both traces use the same measured coordinate, row and direction filters.
Set the lower and upper bounds for each signal separately, or use
Auto on either axis. Click **Match Y spans** to give the right axis the same
numeric span (maximum minus minimum) as the left, centered on the right axis’s
current midpoint. Both ranges become fixed and can still be edited independently.
To offset the right axis, use **↑** to increase both limits or **↓** to decrease
both limits. Each click moves them by 10% of the current right Y span. Enter a
positive **Step** in the right axis’s units to use a custom increment, or clear
the field to return to 10%. For example, with limits 95–105 and a step of 2,
one click on **↑** sets the limits to 97–107. A shift fixes the right range.
The cut PNG and CSV use the selected cut signals. The heatmap PNG and CSV use
the map signal. Restore view reopens the selected signals and their display ranges.

On a heatmap, **Reverse** beside either coordinate flips that axis. Use **Palette** to choose a color scale such as **RdBu**, **RdBu_r** or **viridis**. **Reverse** beside **Color** swaps the colors assigned to low and high signal values. These controls work with either automatic or fixed bounds. Enter bounds from low to high in either direction. The PNG and restored view use the selected orientation and palette, and the CSV retains the measured values.

For 1D curves, **Axis ranges…** opens independent X and Y **Auto**/**Fixed** controls. Enter finite, increasing bounds in the displayed units. For restored multi-channel views, choose **Y channel** to edit each independent Y range; an overlay with a shared Y axis applies the same bounds to both channels. X remains shared. Switching back to Auto fits the data, and fixed ranges are retained by analysis view export/restore and session reload. Range changes affect the view, not the saved samples.

In Quick, **Map source** selects the original measurement file shown in the heatmap. The range headings above the plot show the measured coordinates and units, for example **X · Doping (V)** and **Y · Vds (V)**. **Color** shows the signal range. Each range has an **Auto** checkbox. Clear it to hold the current bounds, or type into either field and press **Enter** or **Tab**. A valid edit clears **Auto** for that range. Press **Esc** to discard a draft. Check **Auto** to fit the data again. The Widgets viewer calls the source selector **Source CSV** and places the range controls beside its X, Y and Signal selectors. Auto X/Y shows the full grid; pan/zoom makes that axis fixed. Auto color follows finite Z samples whose measured X/Y coordinates lie inside the current view, including reversed axes. Empty/all-missing views retain the previous color bounds; constant values receive a small display interval. Fixed color bounds stay fixed during zooming. Quick remembers the palette, color reversal, and Auto or Fixed color limits for each **Signal** in the current folder. A new signal starts in Auto with the RdBu_r palette. Returning to a signal restores its color settings, including after reopening Analysis. The Widgets viewer resets color to Auto when the signal changes. Both viewers retain the X/Y ranges. Enter bounds in the displayed units (scientific notation is accepted), then press Enter or leave the field to apply. Background redraws preserve unfinished edits. In the Widgets controls, automatic values are shown compactly, with full precision available in their tooltips. Settings survive reopening and Restore view. PNG export resolves the same visible-area color limits; CSV always retains the full selected grid/trace. Automatic export reuses that CSV when only these display settings change.

## Automatic measurement PNGs

**View → Save channel PNGs after measurements** is a persistent option in the Quick main window, enabled by default. In the Widgets frontend, the same preference is **Automatically save channel PNGs after measurements** on **Curve Compare**. After the acquisition thread or B-field controller completes its cleanup and closes storage, an independent below-normal-priority renderer saves each available `Ibias2_Keithley`, `Ids_DC`, `Ids_X`, `Ids_Y` and `Ids_Keithley` channel separately. `Keithley_current` is recognized as the Keithley alias. Empty/non-finite channels produce no image. Channel PNGs are saved directly beside their measurement CSV. Their filenames identify the run and the recorded channel. Photocurrent condition files and B-field series files use their saved run metadata/manifest; 1D maps use the saved resolved X axis. True 2D grids are not automatically flattened into lines.

When Drag/Drive channels are available, the renderer also supports their saved channels and a 2×2 Drag/Drive overview. See [Drag/Drive settings](drag-drive.md). Four-channel live-view snapshots are **2400 × 1800 pixels**; single-panel analysis images use the format below.

## Export the displayed Quick view

Click **Export PNG + CSV** once to save the current comparison. A 2D map exports its heatmap and measured cut as separate PNG/CSV pairs. If the cut has no usable data, the button saves the heatmap alone. On the first automatic Analysis export, the viewer creates one folder beside the primary map CSV, named after that measurement. For a curve comparison, it uses the first displayed source CSV. Further exports for that source reuse the same folder. The status line shows the saved paths.

Use the **…** menu beside **Export PNG + CSV** to export only the heatmap or only the measured cut. These choices use the same automatic folder. To choose a different name or destination, use **Save as…** in that menu. The save dialog remembers the last custom folder. If a chosen name is already in use, the viewer adds `_02`, `_03`, and so on.

A corresponding `_view.json` records source paths/fingerprints, metadata, display settings and output associations. **Restore view…** reloads those original CSVs and settings; changed-source fingerprints are reported. Exports use the arrays already displayed, so a file being appended or edited cannot silently change an in-flight export. Export actions wait for pending selection/axis changes to finish.

### Reopen a plot from DeckCraft on Windows

In the Transport Analysis window, choose **DeckCraft → Open presentation…** to
open a presentation with DeckCraft’s local control interface enabled. If the
presentation is already open in a control-enabled DeckCraft session, choose
**Connect to open DeckCraft**. If the deck was opened without the control interface,
save and close it in DeckCraft, then use **Open presentation…** in Analysis.
Insert the exported Analysis PNG as an ordinary
picture. Double-click that picture on the slide in DeckCraft’s editing view to
restore the saved plot in the same Transport Analysis window. Keep its view
JSON and original measurement CSVs available. Older PNGs can be matched
against saved views in the currently selected Analysis folder. **Disconnect**
ends the connection. After **Reload analysis**, choose **Connect to open DeckCraft**
again. This integration uses the installed DeckCraft application and runs
independently of PySide6 Data Plot.

### CSV format and Origin import

CSVs contain exactly three label rows: **Long Name**, **Units**, **Comments**, followed by numeric data. Comments contain the complete source filename/path, acquisition time, saved conditions, selection and normalization. Heatmaps are Y-by-X matrices: the first column holds Y, and the remaining Long Names hold numeric X coordinates. Signal values retain their physical units, full floating-point precision and missing values. Cuts use X/Y column pairs (one pair per compared trace, without aligning unequal grids). All selected samples are exported; plot zoom and colormap affect the PNG only. In Origin, map rows 1/2/3 to Long Name/Units/Comments if auto-detection does not do so, then plot a virtual matrix with X from Long Names and Y from the first column. No Origin scripts or additional data copies are generated.

The CSV describes the selected displayed analysis, including any requested curve/cut normalization. A map heatmap retains its physical signal units. This is separate from the original measurement CSV, which is never rewritten by the viewer.

### Image format

**2D Analysis heatmaps and measured cuts** use the MegaSweep slide format.
The canvas is 4.5 × 3.05 inches at 96 DPI, with a 3 × 2.25 inch plotting area
in the same position on both images. Axis labels use 9 pt text and ticks use
8 pt. The heatmap heading shows the map signal alone. The colorbar labels its
units, and the cut Y axes name their signals.
The visible cut heading shows its fixed coordinate, such as `Vds=−1.8 V`.
Stopped or failed acquisitions show a partial-data label. A saved `running`
status is recorded in the PNG metadata. The PNG metadata and CSV retain
source information and saved conditions.

Single-panel 1D Analysis exports use 1200 × 900 pixels at 150 DPI, with
22 pt axis labels, 20 pt ticks and a signal heading above the acquisition
conditions. Currents use engineering units across comparisons.

## Automatic export naming and reuse

For a source such as `map_2d/sample_20261122_184848.csv`, the automatic Analysis destination is `map_2d/sample_20261122_184848/`. The folder holds all signals and views exported for that source. The full map or curve uses the signal name, for example `I_drag_X.png` and `I_drag_X.csv`. A measured cut adds the fixed coordinate, for example `I_drag_X_Vds-1.8V.png` and `I_drag_X_Vds-1.8V.csv`. The view JSON records the outputs and exact source paths, including those in other directories. For long paths the exporter can shorten the measurement folder name to fit the 259-character path budget. The status line shows the saved paths. In Widgets, right-click the export button for **Save as…**.

If the shortened folder already exists and is empty, Analysis reuses it. If
two measurements need the same folder name, the next one gets a suffix such
as `_02`. The folder name still identifies the measurement.

Switching the heatmap signal while keeping the same measured cut reuses the
cut PNG and CSV when their data and display settings match. Each heatmap's
saved view records its association with those files.

Unchanged automatic PNGs and CSVs are reused independently; changing a cut does not duplicate its unchanged heatmap, and changing only the colormap/zoom does not duplicate numerical CSV data. Changed artifacts get readable `_v02`, `_v03` suffixes. Existing or externally edited files are preserved.

## Process isolation and reload

History discovery, CSV loading and native Quick plotting run in a separate Qt process (Python in a source checkout, the bundled worker in an EXE release) with lower CPU priority. The measurement app only sends directory, refresh, focus and close notifications; the viewer imports no instrument/control modules and never modifies measurement CSVs or metadata. Header indexing is cached; complete CSVs are loaded only when checked, with a bounded 64 MiB numeric cache. Visible history refreshes periodically and when measurements finish. This separates GUI work and failures from acquisition; CPU, RAM and disk remain shared resources. Large datasets can still contend for disk bandwidth, so this is not a hard real-time guarantee.

PNG rendering owns no instruments, runs in a serial detached process and never modifies source CSVs or measurement JSON. It does not block acquisition or the next batch run. Accepted jobs drain after a normal app close; the viewer hands its immutable snapshot to disk before Transport closes it. Rendering failures are reported separately from measurement state. CPU, RAM and disk are still shared with acquisition. The Widgets history plot-toolbar save action also uses automatic PNG + CSV export and creates a reproducible view sidecar. Quick uses the explicit export button above the plots.

**Reload analysis** in the View menu (or **Reload analysis** in its history window) reloads analysis and PNG-rendering Python code while Transport stays open. Accepted exports finish first; run exports submitted during reload are durably queued for the replacement renderer. The reopened viewer restores its folder/follow-current choice, checked files, measurement tab, filters, primary map, cuts, zoom, color scale, splitter and window geometry. If the current device changes while a following viewer reloads, it follows the new device rather than transplanting the previous device's view. A closed viewer stays closed. Reload errors are shown separately from measurement state. Main-window controls, acquisition/controller code and dependency/environment updates still require a full app restart.

In a source checkout, replacing analysis Python files before reloading lets the new viewer and renderer import those changes. An EXE release restarts its bundled analysis code; installing a new EXE version requires a normal application restart while idle.

[Documentation index](README.md) · [Project overview](../README.md)
