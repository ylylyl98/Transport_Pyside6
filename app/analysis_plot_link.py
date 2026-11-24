"""Resolve an embedded Analysis PNG to its saved view without modifying the deck."""
import hashlib
from io import BytesIO
import json
from pathlib import Path

from PIL import Image


def _matches_view(path, digest):
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        if payload.get("schema") != "transport_plot_view_v1":
            return False
        for entry in payload.get("images", []):
            if entry.get("sha256") == digest:
                return True
            if "sha256" not in entry:
                # Older Save as manifests recorded the PNG path without its hash.
                image_path = Path(entry["path"])
                sibling = path.parent / image_path.name
                if (sibling.suffix.lower() == ".png" and sibling.is_file()
                        and hashlib.sha256(sibling.read_bytes()).hexdigest() == digest):
                    return True
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        pass
    return False


def view_for_png(image_bytes, root_folder):
    if not image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    try:
        with Image.open(BytesIO(image_bytes), formats=["PNG"]) as image:
            if "TransportRunPlot" in image.info:
                return None
            original = image.info.get("TransportAnalysisView")
            if not original and "SourceFiles" not in image.info:
                return None
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    digest = hashlib.sha256(image_bytes).hexdigest()
    if isinstance(original, str) and original:
        # Untrusted slide metadata must never initiate access to a network share.
        path = Path(original)
        if (path.is_absolute() and not str(path).startswith(("\\\\", "//"))
                and path.name.endswith("_view.json") and _matches_view(path, digest)):
            return path
    # The selected Analysis folder also supports moved exports and older PNGs.
    # An identical heatmap can be reused by several cuts. Its embedded link,
    # when present, identifies the view that first rendered it.
    matches = []
    if root_folder:
        for candidate in Path(root_folder).rglob("*_view.json"):
            if _matches_view(candidate, digest):
                matches.append(candidate)
                if len(matches) == 2:
                    raise ValueError("Multiple saved views use this image. Choose the intended one in Restore view.")
    if matches:
        return matches[0]
    if original:
        raise ValueError("Saved view for this image was not found. Select its export folder in Analysis and retry.")
    return None
