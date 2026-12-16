"""Verify the checked-in install ZIP matches the canonical source and updater."""
import hashlib
import json
from pathlib import Path
import re
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "wordpress/fresh-media-optimalizer"
DIST = ROOT / "download/fresh-media"
PUBLIC = "https://www.freshcrackers.cz/wp-content/uploads/fresh-crackers/fresh-media-optimalizer/"


class DistributionTests(unittest.TestCase):
    def test_committed_distribution(self):
        manifest = json.loads((DIST / "manifest.json").read_text())
        archive = DIST / "fresh-media-optimalizer.zip"
        source = (PLUGIN / "fresh-media-optimalizer.php").read_text()
        version = re.search(r"^ \* Version: (.+)$", source, re.M).group(1).strip()
        self.assertEqual(manifest["version"], version)
        self.assertIn("define('FMO_VERSION', '" + version + "')", source)
        self.assertEqual(manifest["package"], PUBLIC + archive.name)
        self.assertEqual(manifest["sha256"], hashlib.sha256(archive.read_bytes()).hexdigest())
        self.assertIn(PUBLIC + "manifest.json", (PLUGIN / "includes/class-fmo-updater.php").read_text())
        self.assertFalse((DIST / "manifest-pilot.json").exists())
        with zipfile.ZipFile(archive) as z:
            self.assertIsNone(z.testzip())
            expected = {"fresh-media-optimalizer/" + p.relative_to(PLUGIN).as_posix(): p
                        for p in PLUGIN.rglob("*") if p.is_file() and not p.is_symlink()
                        and (p.suffix in (".php", ".css", ".js", ".md") or p.name == "readme.txt")}
            self.assertEqual(set(z.namelist()), set(expected))
            self.assertEqual(len(z.namelist()), len(expected))
            for name, path in expected.items():
                self.assertEqual(z.read(name), path.read_bytes(), name)
