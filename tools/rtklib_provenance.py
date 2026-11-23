"""Pinned solver identity shared by the native and package builders."""
import hashlib
import json
from pathlib import Path

REPOSITORY = 'https://github.com/rtklibexplorer/RTKLIB'
VERSION = '2.5.1'
COMMIT = '62d4677ed8425a4e2748c6d390b500d1afb493fc'
URL = f'https://codeload.github.com/rtklibexplorer/RTKLIB/tar.gz/{COMMIT}'
PATCH = 'portable make link recipe; FreeBSD default declarations in rtkcmn.c and stream.c; no algorithm changes'


def verify_native(native):
    """Reject stale or mismatched helpers instead of relabelling them as 2.5.1."""
    native = Path(native)
    info = json.loads(native.with_suffix('.json').read_text())
    expected = dict(repository=REPOSITORY, version=VERSION, commit=COMMIT,
                    sha256=hashlib.sha256(native.read_bytes()).hexdigest())
    for key, value in expected.items():
        if info.get(key) != value:
            raise ValueError(f'RTKLIB provenance mismatch: {key}; rebuild the native helper')
    return info
