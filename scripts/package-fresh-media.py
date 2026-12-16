#!/usr/bin/env python3
"""Build a ZIP and manifest.json; never publish automatically."""
import argparse
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlparse
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "wordpress" / "fresh-media-optimalizer"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ROOT / "build" / "fresh-media")
    parser.add_argument("--package-url", help="Verified public HTTPS ZIP URL. Omit for an install-only build.")
    args = parser.parse_args()
    if args.package_url:
        u = urlparse(args.package_url)
        if u.scheme != "https" or not u.hostname or u.username or u.password or not u.path.endswith(".zip"):
            parser.error("--package-url must be a public HTTPS ZIP URL")
    version = re.search(r"^ \* Version: (.+)$", (PLUGIN / "fresh-media-optimalizer.php").read_text(), re.M).group(1).strip()
    args.output.mkdir(parents=True, exist_ok=True)
    package = args.output / "fresh-media-optimalizer.zip"
    with zipfile.ZipFile(package, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for path in sorted(PLUGIN.rglob("*")):
            if path.is_file() and not path.is_symlink() and (path.suffix in (".php", ".css", ".js", ".md") or path.name == "readme.txt"):
                z.write(path, "fresh-media-optimalizer/" + path.relative_to(PLUGIN).as_posix())
    with zipfile.ZipFile(package) as z:
        assert z.testzip() is None
        assert "fresh-media-optimalizer/fresh-media-optimalizer.php" in z.namelist()
    manifest = {"slug": "fresh-media-optimalizer", "version": version, "sha256": hashlib.sha256(package.read_bytes()).hexdigest(),
                "requires": "6.2", "requires_php": "7.4",
                "homepage": "https://freshcrackers.cz/nase-pluginy/fresh-media-optimalizer/",
                "description": "Pilot AI Engine; ruční vzorek, žádná lokální komprese.",
                "changelog": "Testovací sestavení – pouze pro izolované pilotní weby."}
    if args.package_url:
        manifest["package"] = args.package_url
        name = "manifest.json"
    else:
        # Deliberately non-publishable: the existing updater rejects this manifest.
        name = "manifest.json"
    (args.output / name).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    print(package, manifest["sha256"])


if __name__ == "__main__":
    main()
