"""Ordinary Windows paths for exported files consumed by desktop applications."""
from pathlib import Path

EXPORT_PATH_LIMIT = 259
EXPORT_COMPONENT_LIMIT = 255


def windows_path_length(value):
    """Count UTF-16 code units as Windows does when validating paths."""
    return len(str(value).encode('utf-16-le')) // 2


def ordinary_path(path):
    """Remove filesystem-only extended prefixes from application-facing paths."""
    value = str(path)
    if value.startswith('\\\\?\\UNC\\'):
        value = '\\\\' + value[8:]
    elif value.startswith('\\\\?\\'):
        value = value[4:]
    return Path(value).absolute()


def validate_export_path(path, *, label='Export'):
    path = ordinary_path(path)
    length = windows_path_length(path)
    if length > EXPORT_PATH_LIMIT:
        raise ValueError(f'{label} path is {length} characters; compatibility limit is {EXPORT_PATH_LIMIT}. '
                         f'Use a shorter filename or parent folder: {path}')
    if any(windows_path_length(part) > EXPORT_COMPONENT_LIMIT for part in path.parts):
        raise ValueError(f'Export filename or folder exceeds {EXPORT_COMPONENT_LIMIT} characters: {path}')
    return path
