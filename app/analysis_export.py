"""Automatic per-source analysis exports, with independent image/data reuse."""
from __future__ import annotations

import hashlib
from itertools import count
import json
import re
from pathlib import Path

from app.analysis_csv_export import csv_bytes, cut_has_traces, validate_csv_path, write_bytes_atomic
from app.curve_history import SIGNAL_COLUMNS, X_COLUMNS
from app.export_paths import EXPORT_COMPONENT_LIMIT, EXPORT_PATH_LIMIT, ordinary_path, validate_export_path, windows_path_length
from app.plot_export_labels import measured_cut_signal


_SOURCE_TIMESTAMP = re.compile(r'_(\d{8}_\d{6}(?:_\d+)?)$')


def _safe_name(value):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', '-', str(value)).strip(' .') or 'plot'


def condition_stem(source):
    name = _SOURCE_TIMESTAMP.sub('', Path(source).stem)
    name = re.sub(r'_(?:LIA[0-9.eE+\-]+[fpnumkMG]?V|Pre[0-9.eE+\-]+[fpnumkMG]?A)(?=_|$)', '', name)
    name = re.sub(r'_lia_[0-9.eE+\-]+[fpnumkMG]?V_preamp_[0-9.eE+\-]+[fpnumkMG]?A(?=_|$)', '', name)
    return compact_stem(name)


def compact_stem(name):
    name = re.sub(r'(^|_)Doping(?=_|$|[+\-\d.])', r'\1D', name)
    name = re.sub(r'(^|_)DragDrive(?=_|$)', r'\1DD', name)
    name = re.sub(r'ACout([^_]+)_VacEst([^_]+)', r'AC\1-est\2', name)
    return _safe_name(name)


def _view_source(payload):
    return ordinary_path(payload.get('automatic_source') or payload['view'].get('primary_path')
                         or payload['sources'][0]['path']).resolve()


def _folder_owners(folder):
    owners = set()
    for path in folder.glob('*_view.json'):
        try:
            payload = json.loads(path.read_text(encoding='utf-8'))
            if payload.get('schema') == 'transport_plot_view_v1':
                owners.add(_view_source(payload))
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            continue
    return owners


def _descriptive_name(source, available):
    stem = condition_stem(source)
    timestamp = _SOURCE_TIMESTAMP.search(source.stem)
    stamp = timestamp[0] if timestamp else ''
    tokens = stem.split('_')
    while tokens and windows_path_length('_'.join(tokens) + stamp) > available:
        tokens.pop()
    if tokens:
        return '_'.join(tokens) + stamp
    # A long device/sample name can be a single token. Keep its leading
    # characters and, when space permits, the run timestamp.
    if windows_path_length(stamp) >= available:
        stamp = ''
    room = max(0, available - windows_path_length(stamp))
    prefix = stem.encode('utf-16-le')[:room * 2].decode('utf-16-le', errors='ignore').rstrip(' ._')
    return prefix + stamp if prefix else None


def export_folder(source):
    source = ordinary_path(source)
    owner = source.resolve()
    # Reserve space for supported signals, even if the first export is only a
    # short-named heatmap. Later cuts and versions should stay in this folder.
    signal = max(SIGNAL_COLUMNS, key=windows_path_length)
    axis = max(X_COLUMNS, key=windows_path_length)
    probe = f'{signal}_{axis}-1.23456789012e-308mV_v02.csv'
    available = min(EXPORT_COMPONENT_LIMIT, EXPORT_PATH_LIMIT - windows_path_length(source.parent)
                    - windows_path_length(probe) - 2)
    exact = source.stem
    names = tuple(dict.fromkeys(name for name in
                                (exact, compact_stem(exact), _descriptive_name(source, available))
                                if name))
    candidates = [source.parent / name for name in names]
    owners = {folder: _folder_owners(folder) for folder in candidates if folder.is_dir()}
    for folder in candidates:
        if owners.get(folder) == {owner}:
            return folder

    def numbered_folder(suffix):
        room = available - len(suffix)
        base = exact if windows_path_length(exact) <= room else _descriptive_name(source, room)
        return source.parent / (base + suffix) if base else None

    # Keep using this run's numbered folder even if a previous collision
    # has since been moved or removed. Inspect only possible matching folders.
    for folder in source.parent.glob('*_[0-9][0-9]*'):
        suffix = re.search(r'_\d{2,}$', folder.name)
        if suffix and numbered_folder(suffix[0]) == folder and folder.is_dir() and _folder_owners(folder) == {owner}:
            return folder
    for folder in candidates:
        if windows_path_length(folder.name) > available:
            continue
        other_source = folder.with_name(folder.name + source.suffix)
        if folder.name != exact and other_source.is_file() and other_source != source:
            continue
        if folder not in owners and not folder.exists():
            return folder
        if folder in owners and not owners[folder] and (folder.name == exact or not any(folder.iterdir())):
            # Legacy exports with no sidecar used the unaltered source stem.
            # An empty compact folder is also safe to reuse after an interrupted export.
            return folder
    for number in count(2):
        folder = numbered_folder(f'_{number:02d}')
        if folder is None:
            raise ValueError(f'Not enough room for a measurement-named export folder beside {source}. Use a shorter parent path.')
        if folder.with_name(folder.name + source.suffix).is_file():
            continue
        if folder.is_dir() and (_folder_owners(folder) == {owner} or not any(folder.iterdir())):
            return folder
        if not folder.exists():
            return folder


def _digest(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True).encode('utf-8')
    return hashlib.sha256(value).hexdigest()


def _label(snapshot, kind):
    label = _safe_name(measured_cut_signal(snapshot) if kind == 'cut' else snapshot['signal'])
    if kind == 'cut':
        data, view = snapshot['map'], snapshot['view']
        axis = view.get('fixed_axis', data['y_name'])
        unit = data['y_unit'] if axis == data['y_name'] else data['x_unit']
        label += f'_{axis}{float(view["fixed_value"]):.12g}{unit}'
    return compact_stem(label)


def _reserve(base, reserved, *, view=False):
    number = 1
    while True:
        if number == 1:
            path = base
        elif view:
            path = base.with_name(f'{base.stem.removesuffix("_view")}_v{number:02d}_view.json')
        else:
            path = base.with_name(f'{base.stem}_v{number:02d}{base.suffix}')
        path = validate_export_path(path)
        if path.suffix == '.csv':
            validate_csv_path(path)
        try:
            with path.open('xb'):
                pass
            reserved.append(path)
            return path
        except FileExistsError:
            number += 1


def _saved_exports(folder, source):
    source = source.resolve()
    saved = []
    for path in sorted(folder.glob('*_view.json')):
        try:
            payload = json.loads(path.read_text(encoding='utf-8'))
            if (isinstance(payload, dict) and payload.get('schema') == 'transport_plot_view_v1'
                    and payload.get('automatic_signal')
                    and _view_source(payload) == source
                    and payload.get('export_key')
                    and payload.get('export_key') == _view_key(payload)):
                saved.append((path, payload))
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            continue
    return saved


def _view_key(payload):
    try:
        images, csv_files = payload['images'], payload['csv_files']
        if len(images) != len(csv_files):
            return ''
        artifacts = [(image['path'], image['key'], data['path'], data['key'])
                     for image, data in zip(images, csv_files)]
        return _digest({'view': payload['view'], 'sources': payload['sources'], 'artifacts': artifacts})
    except (KeyError, TypeError, ValueError):
        return ''


def _reusable(saved, folder, group, kind, key, checked):
    for _view_path, payload in saved:
        entries = payload.get(group, [])
        if not isinstance(entries, list):
            continue
        for item in entries:
            if not isinstance(item, dict) or item.get('kind') != kind or item.get('key') != key:
                continue
            try:
                path = validate_export_path(item['path'])
                if path.parent.resolve() != folder.resolve():
                    continue
                if path not in checked:
                    checked[path] = _digest(path.read_bytes())
                if checked[path] == item.get('sha256'):
                    return path
            except (OSError, ValueError, KeyError, TypeError):
                continue
    return None


_MAP_IMAGE_RENDERER = 2


def export_automatic(snapshot, *, cut_only=False, heatmap_only=False):
    # Lazy import: PNG rendering imports this module only for automatic exports.
    from app.png_export import (_cut_y_limits, _description, _heatmap_snapshot, _write_png,
                                analysis_image_info, build_analysis_figure)
    from app.plot_export_labels import captions

    primary = snapshot.get('map', {}).get('path') or snapshot['records'][0]['path']
    source = ordinary_path(primary)
    folder = export_folder(source)
    if snapshot.get('map'):
        kinds = ['cut'] if cut_only else ['heatmap'] if heatmap_only or not cut_has_traces(snapshot) else ['heatmap', 'cut']
    else:
        kinds = ['curve']
    plans = []
    for kind in kinds:
        label = _label(snapshot, kind)
        png = validate_export_path(folder / f'{label}.png')
        data_path = validate_csv_path(folder / f'{label}.csv')
        content = csv_bytes(snapshot, kind)
        data_key = _digest(content)
        rendered = _heatmap_snapshot(snapshot) if kind == 'heatmap' else snapshot
        title, detail, _ = captions(rendered, cut_only=kind == 'cut')
        description = _description(rendered, detail)
        properties = ('map_xlim', 'map_ylim', 'clim', 'cmap') if kind == 'heatmap' else ('xlim', 'ylim', 'xscale', 'yscale', 'legend', 'four_channels', 'channel_order', 'channel_views')
        if kind != 'heatmap' and snapshot['view'].get('layout') in ('overlay', 'two'):
            properties += ('layout', 'overlay_channels', 'overlay_axis')
        rendered_view = {name: snapshot['view'].get(name) for name in properties}
        if kind == 'heatmap':
            rendered_view['heading'] = snapshot['signal']
        if kind in ('heatmap', 'cut') and any(r.get('status') == 'running' for r in rendered['records']):
            # Previous compact PNGs printed Running on the canvas.
            rendered_view['running_status_in_metadata_only'] = True
        if kind == 'cut':
            left = measured_cut_signal(snapshot)
            rendered_view['ylim'] = _cut_y_limits(snapshot, left)
            if secondary := snapshot.get('cut_secondary'):
                channels = (left, secondary['signal'])
                rendered_view['cut_y_views'] = {channel: _cut_y_limits(snapshot, channel) for channel in channels}
        image_key = _digest({'renderer': _MAP_IMAGE_RENDERER if kind in ('heatmap', 'cut') else 1, 'data': data_key,
                             'title': title, 'description': description,
                             'view': rendered_view})
        plans.append({'kind': kind, 'png': png, 'csv': data_path, 'bytes': content,
                      'data_key': data_key, 'image_key': image_key, 'rendered': rendered,
                      'title': title, 'description': description})
    view_base = validate_export_path(folder / f'{_safe_name(snapshot["signal"])}_view.json')
    folder.mkdir(parents=True, exist_ok=True)
    saved = _saved_exports(folder, source)
    checked, reserved, reused = {}, [], []
    try:
        for plan in plans:
            for group, field, key_name in (('images', 'png', 'image_key'), ('csv_files', 'csv', 'data_key')):
                old = _reusable(saved, folder, group, plan['kind'], plan[key_name], checked)
                plan[field + '_new'] = old is None
                plan[field] = old if old else _reserve(plan[field], reserved)
                if old:
                    reused.append(str(old))
        view = {**snapshot['view'], 'signal': snapshot['signal'],
                'x': snapshot.get('map', {}).get('x_name', snapshot['x_name']), 'kind': snapshot['kind'],
                'map_y': snapshot.get('map', {}).get('y_name', 'None (1D)'),
                'cut_only': bool(cut_only), 'heatmap_only': bool(heatmap_only)}
        if snapshot.get('map'):
            view['primary_path'] = str(source)
        export_key = _digest({'view': view, 'sources': snapshot['records'],
                              'artifacts': [(str(p['png']), p['image_key'], str(p['csv']), p['data_key']) for p in plans]})
        view_path = next((path for path, payload in saved if payload.get('export_key') == export_key
                          and len(str(ordinary_path(path)).encode('utf-16-le')) // 2 <= 259), None)
        new_view = view_path is None
        if new_view:
            view_path = _reserve(view_base, reserved, view=True)
        for plan in plans:
            if plan['png_new']:
                kind = plan['kind']
                figure = build_analysis_figure(plan['rendered'], cut_only=kind == 'cut', map_only=kind == 'heatmap')
                _write_png(figure, plan['png'], plan['title'], plan['description'],
                           [record['path'] for record in plan['rendered']['records']], view_path=view_path)
            if plan['csv_new']:
                write_bytes_atomic(plan['csv'], plan['bytes'])
        if new_view:
            images = [{'path': str(p['png']), 'kind': p['kind'], 'key': p['image_key'],
                       'sha256': _digest(p['png'].read_bytes())} for p in plans]
            csv_files = [{'path': str(p['csv']), 'kind': p['kind'], 'key': p['data_key'],
                          'sha256': p['data_key']} for p in plans]
            payload = {'schema': 'transport_plot_view_v1', 'automatic_signal': snapshot['signal'],
                       'automatic_source': str(source),
                       'export_key': export_key, 'sources': snapshot['records'], 'view': view,
                       'images': images, 'csv_files': csv_files, 'image': analysis_image_info(snapshot),
                       'warnings': snapshot.get('warnings', [])}
            write_bytes_atomic(view_path, json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8'))
        return {'outputs': [str(p['png']) for p in plans], 'csv_outputs': [str(p['csv']) for p in plans],
                'view_path': str(view_path), 'reused_outputs': reused, 'warnings': snapshot.get('warnings', [])}
    except Exception:
        for path in reserved:
            path.unlink(missing_ok=True)
        raise
