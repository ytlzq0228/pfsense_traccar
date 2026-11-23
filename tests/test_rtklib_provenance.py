"""A new application package must not silently reuse the old RTKLIB binary."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('rtklib_provenance',
    Path(__file__).resolve().parents[1]/'tools/rtklib_provenance.py')
provenance = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provenance)


class ProvenanceTests(unittest.TestCase):
    def test_rejects_old_solver_and_changed_binary(self):
        with tempfile.TemporaryDirectory() as td:
            native = Path(td)/'rtkrcv'
            native.write_bytes(b'candidate binary')
            info = dict(repository=provenance.REPOSITORY, version=provenance.VERSION,
                        commit=provenance.COMMIT,
                        sha256=hashlib.sha256(native.read_bytes()).hexdigest())
            sidecar = native.with_suffix('.json')
            sidecar.write_text(json.dumps(info))
            self.assertEqual(provenance.verify_native(native), info)
            for key in ('repository', 'version', 'commit', 'sha256'):
                with self.subTest(key=key):
                    sidecar.write_text(json.dumps(dict(info, **{key: 'old'})))
                    with self.assertRaisesRegex(ValueError, key):
                        provenance.verify_native(native)
            sidecar.write_text(json.dumps(info))
            native.write_bytes(b'other binary')
            with self.assertRaisesRegex(ValueError, 'sha256'):
                provenance.verify_native(native)

    def test_missing_provenance_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            native = Path(td)/'rtkrcv'
            native.write_bytes(b'old binary without provenance')
            with self.assertRaises(FileNotFoundError):
                provenance.verify_native(native)
