"""Self-describing analysis CSVs with exactly three Origin-style label rows."""
from __future__ import annotations

import csv
import io
import json
import os
import tempfile
from itertools import zip_longest
from pathlib import Path

import numpy as np

from app.plot_export_labels import conditions, measured_cut_signal


def _comment(**fields):
    # JSON quoting keeps commas, quotes and embedded newlines in one CSV row.
    return '; '.join(f'{key}={json.dumps(value, ensure_ascii=False)}' for key, value in fields.items())


def _source_comment(record, **fields):
    metadata = record.get('metadata', {})
    return _comment(ExportFormat='transport_analysis_csv_v1', SourceFile=Path(record['path']).name, SourcePath=record['path'],
                    CreatedAt=record.get('created_at', ''), Status=record.get('status', ''),
                    Device=metadata.get('save_root', {}).get('device_id', ''),
                    Conditions=conditions(record), Parameters=metadata.get('params', {}),
                    SignalChain=metadata.get('signal_chain') or metadata.get('validation', {}).get('calibration', {}).get('signal_chain', {}),
                    InstrumentSettings=metadata.get('lockin_settings', {}),
                    ExperimentContext=metadata.get('experiment_context', {}), **fields)


def cut_has_traces(snapshot):
    return bool(snapshot.get('traces') or (snapshot.get('cut_secondary') or {}).get('traces'))


def csv_bytes(snapshot, kind):
    """Export all selected samples, independent of zoom, color scale and display units."""
    if snapshot.get('panels') and kind != 'heatmap':
        # Four native panels share one self-describing wide CSV. Each trace
        # retains its own channel/unit labels and full measured data.
        traces = []
        for channel in snapshot['view'].get('channel_order', list(snapshot['panels'])):
            panel = snapshot['panels'][channel]
            traces.extend({**trace, 'signal': panel['signal'], 'y_unit': panel['y_unit']}
                          for trace in panel['traces'])
        snapshot = {**snapshot, 'traces': traces}
    elif kind == 'cut' and (secondary := snapshot.get('cut_secondary')):
        traces = list(snapshot['traces'])
        traces.extend({**trace, 'signal': secondary['signal'],
                       'x_name': trace.get('x_name') or secondary['x_name'],
                       'x_unit': secondary['x_unit'], 'y_unit': secondary['y_unit']}
                      for trace in secondary['traces'])
        snapshot = {**snapshot, 'traces': traces}
    stream = io.StringIO(newline='')
    writer = csv.writer(stream, lineterminator='\r\n')
    records = {record['path']: record for record in snapshot['records']}
    view = snapshot['view']
    selection = {'direction': view.get('direction', 'All'), 'pass': view.get('pass', 'All rows')}
    if kind == 'heatmap':
        data = snapshot['map']
        x, y, z = (np.asarray(data[key], dtype=float) for key in ('x', 'y', 'z'))
        if x.ndim != 1 or y.ndim != 1 or z.shape != (len(y), len(x)):
            raise ValueError('Heatmap matrix shape does not match its coordinates')
        record = records[data['path']]
        info = dict(Signal=snapshot['signal'], X=data['x_name'], XUnit=data['x_unit'],
                    Y=data['y_name'], YUnit=data['y_unit'], SignalUnit=data['signal_unit'],
                    Selection=selection, Normalization='raw',
                    Processing='measured-coordinate grid; no interpolation; full selected grid')
        writer.writerow([data['y_name'], *map(float, x)])
        writer.writerow([data['y_unit'], *([data['signal_unit']] * len(x))])
        writer.writerow([_source_comment(record, **info),
                         *[_comment(Signal=snapshot['signal'], X=data['x_name'], XUnit=data['x_unit'],
                                    XValue=float(value), Normalization='raw') for value in x]])
        for coordinate, row in zip(y, z):
            writer.writerow([float(coordinate), *map(float, row)])
    else:
        names, units, comments, columns = [], [], [], []
        default_signal = measured_cut_signal(snapshot) if kind == 'cut' else snapshot['signal']
        for trace in snapshot['traces']:
            x, y = (np.asarray(trace[key], dtype=float) for key in ('x', 'y'))
            if x.ndim != 1 or y.ndim != 1 or len(x) != len(y):
                raise ValueError('Trace coordinates and signal values must have matching lengths')
            signal = trace.get('signal', default_signal)
            signal_unit = trace.get('y_unit', snapshot['y_unit'])
            x_name = trace.get('x_name') or snapshot['x_name']
            x_unit = trace.get('x_unit', snapshot['x_unit'])
            info = dict(Signal=signal, X=x_name, XUnit=x_unit,
                        SignalUnit=signal_unit, Selection=selection,
                        Direction=trace.get('direction', ''), Condition=trace.get('condition', ''),
                        Normalization=view.get('normalization', 'raw'), Processing='full selected trace')
            if kind == 'cut':
                data = snapshot['map']
                fixed_axis = view.get('fixed_axis', data['y_name'])
                info['FixedAxis'] = fixed_axis
                info['FixedValue'] = view['fixed_value']
                info['FixedUnit'] = data['y_unit'] if fixed_axis == data['y_name'] else data['x_unit']
            names.extend([x_name, signal])
            units.extend([x_unit, signal_unit])
            comments.extend([_source_comment(records[trace['path']], **info), _comment(**info)])
            columns.extend([map(float, x), map(float, y)])
            # Field-quality flags follow their trace only when a point is
            # flagged, so unflagged exports keep the plain X/Y layout.
            reversal = np.asarray(trace.get('reversal_warning', []), dtype=float).reshape(-1)
            if reversal.size == x.size and np.any(np.isfinite(reversal) & (reversal != 0)):
                names.append('Readback reversal')
                units.append('')
                comments.append(_comment(Flag='Field_reversal_warning', Signal=signal, Meaning='1 = readback reversal at this point'))
                columns.append(int(np.isfinite(value) and value != 0) for value in reversal)
            quality = [str(value or '') for value in trace.get('quality_warning', ())]
            if len(quality) == x.size and any(quality):
                names.append('Field quality warning')
                units.append('')
                comments.append(_comment(Flag='Field_quality_warning', Signal=signal, Meaning='saved warning reasons; blank = none'))
                columns.append(quality)
        writer.writerows([names, units, comments])
        writer.writerows(zip_longest(*columns, fillvalue=''))
    return stream.getvalue().encode('utf-8-sig')


def validate_csv_path(path):
    """Origin compatibility budget: absolute UTF-16 path, including the extension."""
    from app.export_paths import validate_export_path
    return validate_export_path(path, label='CSV (Origin)')


def temporary_path(target):
    """Stage beside the target without exposing a file type to directory scanners."""
    target = Path(target)
    descriptor, name = tempfile.mkstemp(prefix='.export-', suffix='.tmp', dir=target.parent)
    os.close(descriptor)
    return Path(name)


def write_bytes_atomic(path, content):
    temporary = temporary_path(path)
    try:
        temporary.write_bytes(content)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
