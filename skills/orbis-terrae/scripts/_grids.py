"""Load the world grids of data/geoprior, plain (.npz) or gzipped (.npz.gz).

The zip made by tools/build_claude_skill.py ships them gzipped: claude.ai refuses a skill that contains a zip, and an .npz is one."""
from __future__ import annotations

import gzip
import io
from pathlib import Path


def _gz(path: Path) -> Path:
    return path.with_name(path.name + ".gz")


def exists(path: Path) -> bool:
    return path.exists() or _gz(path).exists()


def load(path: Path):
    """np.load of `path`, or of its gzipped copy when only that is there."""
    import numpy as np   # board.py imports plants.py, and with it this file, without numpy
    return np.load(path if path.exists() else io.BytesIO(gzip.decompress(_gz(path).read_bytes())))
