# Drag / Drive with two lock-ins

In the default interface, open **Instruments → Setup → Signal chain** and choose
**Two lock-ins: Drag / Drive** under **Signal chain mode**. New configurations
start in **Ordinary**, which uses the primary lock-in. The app remembers your choice.

Under **Drive current conversion**, enter Rs in ohms (initial value **100000 Ω**)
and select the amplifier setting for your wiring as described below. Connect or
apply the connection changes under **Setup → Connections** after changing mode.
Reconnecting registers AI4 in the DAQ task. The original GPIB
interface is retained: Drag defaults to `GPIB1::08::INSTR`, Drive to
`GPIB1::09::INSTR`. Change the interface if hardware discovery reports another one.
Each instrument has its own controls under **Instruments → Controls**.

In the Widgets interface, **Signal chain → Measurement mode** also contains the
Drive amplifier checkbox and Rs. In Drag / Drive mode, the page shows separate read-only **Drag sensitivity**
and **Drive sensitivity** values, with each connected address and readback status.
Values use readable voltage units (for example, 50 mV and 100 mV). Each **Refresh**
button runs that instrument's existing background panel refresh. Refresh, Apply,
and Auto readbacks update only the corresponding row; pending edits do not.
After a disconnect, reconnect, or failed read, `--` and an explicit status replace
the unverified value. Ordinary mode retains the original single-instrument field.
These rows display instrument readbacks; run-start calibration still independently
reads and freezes both sensitivities for current conversion.

In Widgets, changing the Rs display unit converts the numeric value without changing the
actual resistance: **100 kΩ = 100000 Ω = 0.1 MΩ**. The last resistance and display
unit are remembered; existing saved resistance settings still load in kΩ.
Calculations and metadata continue to use Ω. All units retain the existing
0.001 Ω resolution and 0.001 Ω–10¹² Ω input range. Both the value and unit controls
are locked during measurement.

| DAQ input | Signal |
| --- | --- |
| AI0 | Drag lock-in CH1 / X |
| AI1 | Drag lock-in CH2 / Y |
| AI2 | Existing DC signal |
| AI3 | Drive lock-in CH1 / X |
| AI4 | Drive lock-in CH2 / Y |

The Drag branch uses the manually configured SR570 sensitivity. For Drive,
open **Instruments → Setup → Signal chain** and choose **Two lock-ins: Drag / Drive**
or **Single lock-in: Drive**. Under **Drive current conversion**, enter the value
of the series resistor (Rs) and set **Drive input uses a 10× voltage amplifier (SR551)**
to match the wiring. The second lock-in control page also links to this setting.

| Voltage path | Checkbox | How the software calculates Drive current |
| --- | --- | --- |
| Rs → SR551 → Drive lock-in | Checked (default) | Divide the lock-in input voltage by 10, then by Rs. Connect both SR551 outputs and select A-B. |
| Rs → Drive lock-in directly | Unchecked | Divide the lock-in input voltage by Rs. Select A or A-B to match the wiring. |

The checkbox changes software conversion. The app remembers the selection
and records the effective gain with each Drive measurement.

Set Drive to **External reference** using the common reference from Drag. Both
lock-ins must report matching frequency and harmonic, CH1/CH2 X/Y routing,
zero X/Y offset, and unity expansion. The app reads these settings and each
instrument's own Sensitivity before starting. It rejects a missing instrument,
duplicate addresses, stale connection, missing AI4, or unsupported output
configuration. No phase, reference, or output settings are changed automatically.

For each average the app makes one DAQ acquisition, then obtains AI0–AI4 from
that reading. This gives corresponding channels at each scan point; it does not
make a multiplexed DAQ into simultaneous-sampling hardware.

With zero offset and unity expansion, let Sdrag and Sdrive be the respective
lock-in input sensitivities in volts, and G570 the preamp gain in V/A:

```
I_drag_X/Y  = V_AI0/1 * Sdrag / (10 * G570)
I_drive_X/Y = V_AI3/4 * Sdrive / (10 * Gdrive * Rs_ohm)
Ids_DC      = V_AI2 / G570
I_drag_R    = hypot(I_drag_X, I_drag_Y)
I_drive_R   = hypot(I_drive_X, I_drive_Y)
```

The fixed 10 converts the lock-in's 10 V full-scale analog output.
Gdrive is the external voltage gain selected above (10 or 1).

In dual mode the Y-axis menu includes Drag and Drive X/Y/R currents and the AI2
DC current (`Ids_DC`). The first use of dual mode selects **4-Channel Compare**:

| Left | Right |
| --- | --- |
| Drag X | Drive X |
| Drag Y | Drive Y |

All four panels show converted current in amperes, share the X axis, and have
independent Y axes. Choose **View → Single Plot** to view any single current,
including DC. Every measurement tab remembers its layout separately for Ordinary
and Drag/Drive modes, including across app restarts. Switching modes restores that
mode's layout; sampling and settings refreshes do not change the chosen layout.
Existing layout preferences are inherited by Ordinary mode only.

B-field Sweep uses the same selection and layout rules. CSVs append raw Drive
X/Y voltages and all six
currents; original `Ids_X/Y` remain aliases of Drag X/Y. History and applicable
PNG exports recognize the new current columns. R is the magnitude of the averaged
X/Y components. Data Analysis offers **Drag ratio X**, **Drag ratio Y** and
**Drag ratio R** in the Signal selector, computed point by point as Drag/Drive
from the saved currents. R uses saved magnitudes, or `hypot(X, Y)` when R columns
are absent. Zero Drive and missing/nonfinite inputs remain gaps. These ratios
are dimensionless, support normalization and PNG comparison exports, and do
not change acquired CSV files or the automatic measurement overview.

With automatic channel PNG export enabled (the default; in Quick it is **View →
Save channel PNGs after measurements**, in the retained Widgets viewer the
**Automatically save channel PNGs after measurements** checkbox on the Curve Compare
page), the background exporter waits for acquisition cleanup,
then writes images directly into the folder containing each condition’s measurement CSV.

- 1D runs produce an image per available current channel and a `DD_2x2` overview
  with Drag X/Y on the left and Drive X/Y on the right.
- 2D runs add `_heatmap` to the channel and overview names and use the saved fast/slow scan coordinates.
  Each panel has its own current scale and colorbar. Serpentine rows are placed at
  their measured coordinates, and missing points remain blank.

The exported channels include Drag/Drive X/Y/R, DC from AI2, and other recorded
current channels. Existing `Ids_X/Y` alias exports are retained. Single images are
1200×900 pixels and overviews are 2400×1800 pixels, all at 150 dpi. Currents use
appropriate A/mA/µA/nA/pA units without changing the saved values. Each condition
CSV in a multi-condition run gets its own images. Stopped/failed runs export the
available data and mark the images as partial; unavailable channels are reported
and shown as blank panels in the overview.

Automatic exports do not use the displayed layout, selected Y channel, zoom, or
live plot buffers. Choosing Single Plot or viewing DC does not omit other channels.
All CSV columns and rows, including raw DAQ values, remain untouched. Duplicate
2D coordinates are reported instead of silently averaging or dropping samples.

Mode and Rs cannot change during a run. The verified snapshot freezes both
sensitivities, Rs, preamp assumptions, channel map, and both instrument identities,
addresses, and supported settings in metadata. Filenames include `DragDrive` and
Rs. Front-panel changes made directly on hardware during a scan are not tracked;
finish the scan and begin a new one after changing calibration.

Verification is offline, with simulated instruments and blocked real VISA/DAQ
access. Hardware acceptance still requires checking the actual CH1/CH2 routing
and a known resistor signal after restarting the app when idle.

References: [SR850 manual](https://www.thinksrs.com/downloads/PDFs/Manuals/SR850m.pdf),
[SR830 manual](https://www.thinksrs.com/downloads/PDFs/Manuals/SR830m.pdf),
[SR551 manual](https://www.thinksrs.com/downloads/pdfs/manuals/SR550551552m.pdf).


## Single lock-in measurement

A run may use one lock-in for either Drag or Drive. Select the role to match the physical wiring and reconnect the cables manually before starting; the application does not switch them. The selected role, calibration and DAQ mapping are frozen for the run. In either single-instrument role, X and Y use DAQ ai0 and ai1. Drive uses the selected voltage gain and series resistance. Drag uses the current preamplifier calibration. The unmeasured role has no current values.

DAQ ai2 is a separate DC signal: enable it only when it is wired and set its own preamplifier gain. AC excitation source and measurement role are separate. An external or unspecified excitation is not inferred from the measuring lock-in's Sine Out, and no sample AC estimate is calculated from that output.
