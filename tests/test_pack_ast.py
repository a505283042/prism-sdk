import contextlib
import io
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import pack_ast


class AssetPackaging(unittest.TestCase):
    def test_asset_blob_larger_than_64kb_is_packaged(self):
        payload = bytes((i % 251 for i in range(96 * 1024)))

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = root / "manifest.json"
            wasm = root / "app.wasm"
            asset = root / "large.bin"
            package = root / "large-assets.ast"

            manifest.write_text(json.dumps({"id": "test.large-assets"}), encoding="utf-8")
            wasm.write_bytes(b"\x00asm\x01\x00\x00\x00")
            asset.write_bytes(payload)

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                result = pack_ast.main([
                    "--manifest", str(manifest),
                    "--wasm", str(wasm),
                    "--asset", f"assets/large.bin={asset}",
                    "--out", str(package),
                ])

            self.assertEqual(result, 0)
            self.assertEqual(stderr.getvalue(), "")

            packed = package.read_bytes()
            self.assertEqual(packed[:4], b"ASTP")
            header_size = struct.unpack_from("<H", packed, 6)[0]
            self.assertEqual(header_size, pack_ast.HDR_SIZE_ASSETS)

            assets_off, assets_len = struct.unpack_from("<II", packed, 64)
            self.assertGreater(assets_len, 64 * 1024)
            self.assertEqual(assets_off + assets_len, len(packed))

            blob = packed[assets_off:assets_off + assets_len]
            self.assertEqual(blob[:4], b"ASTR")
            version, count = struct.unpack_from("<HH", blob, 4)
            self.assertEqual(version, 1)
            self.assertEqual(count, 1)

            path_off, data_off, data_len = struct.unpack_from("<III", blob, 16)
            path_end = blob.index(b"\x00", path_off)
            self.assertEqual(blob[path_off:path_end].decode(), "assets/large.bin")
            self.assertEqual(data_len, len(payload))
            self.assertEqual(blob[data_off:data_off + data_len], payload)


if __name__ == "__main__":
    unittest.main()
