"""Verify the portable build is reproducible and runs without the checkout."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from tools.build_zipapp import ROOT, build


class ZipappBuildTests(unittest.TestCase):
    def test_reproducible_portable_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            archives = []
            for index, timestamp in enumerate((946684800, 978307200)):
                # Identical source bytes, different checkout paths and mtimes.
                source = tmp / f"source-{index}"
                runtime = source / "http_release_gate"
                shutil.copytree(ROOT / "http_release_gate", runtime)
                shutil.copyfile(ROOT / "LICENSE", source / "LICENSE")
                cache = runtime / "__pycache__"
                cache.mkdir(exist_ok=True)
                (cache / "fixture.pyc").write_bytes(b"not a runtime file")
                for file in source.rglob("*"):
                    if file.is_file():
                        os.utime(file, (timestamp, timestamp))

                app = tmp / f"release-{index}.pyz"
                with patch("tools.build_zipapp.ROOT", source):
                    build(app)
                archives.append(app)

            self.assertEqual(archives[0].read_bytes(), archives[1].read_bytes())
            required = {
                "__main__.py", "LICENSE", "http_release_gate/__init__.py",
                "http_release_gate/__main__.py", "http_release_gate/cli.py",
                "http_release_gate/lab.py", "http_release_gate/report.py",
                "http_release_gate/request.py",
            }
            sources = {p.relative_to(ROOT).as_posix(): p.read_bytes()
                       for p in (ROOT / "http_release_gate").glob("*.py")}
            sources["LICENSE"] = (ROOT / "LICENSE").read_bytes()
            with ZipFile(archives[0]) as archive:
                names = archive.namelist()
                self.assertTrue(required.issubset(names))
                self.assertCountEqual(names, ["__main__.py", *sources])
                for name, content in sources.items():
                    self.assertEqual(archive.read(name), content)
                self.assertFalse(any("__pycache__" in name or name.endswith(".pyc")
                                     for name in names))

            run_directory = tmp / "run"
            run_directory.mkdir()
            result = subprocess.run(
                [sys.executable, "-I", "-S", str(archives[0]),
                 "--demo", "healthy", "--format", "json"],
                cwd=run_directory, text=True, capture_output=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["decision"], "pass")
            self.assertEqual(report["ready"], "ok")
            self.assertEqual(report["samples"], 20)
            self.assertEqual(report["outcomes"], {"ok": 20})
            self.assertEqual(report["failures"], [])
