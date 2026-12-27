"""Shared JSON storage for the poller and trap processes."""

import json
import logging
import os
import tempfile
from pathlib import Path

log = logging.getLogger("storage")


def read_json(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise TypeError("expected a JSON object")
        return data
    except FileNotFoundError:
        return {}
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Cannot read JSON {path}: {exc}") from exc


def save_json(path, data):
    """Replace only after a complete write on the same filesystem."""
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as f:
            tmp = Path(f.name)
            json.dump(data, f, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except (OSError, ValueError, TypeError) as exc:
        if tmp:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                log.exception("Cannot clean up temporary file %s", tmp)
        raise OSError(f"Cannot write JSON {path}: {exc}") from exc
