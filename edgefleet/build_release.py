"""Build a release bundle: a tarball with manifest.json and a stand-in OS image.

    python -m edgefleet.build_release releases/specs/1.1.0.json --out artifacts --base-url http://artifact-server:8000

Writes artifacts/edge-bundle-<version>.tar.gz and releases/<version>.json, the
small descriptor the controller rolls out (version, url, sha256).
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path


def build(spec_path: Path, out_dir: Path, base_url: str, releases_dir: Path, image_mb: int) -> dict:
    spec = json.loads(spec_path.read_text())
    version = spec["version"]
    out_dir.mkdir(parents=True, exist_ok=True)
    releases_dir.mkdir(parents=True, exist_ok=True)
    bundle = out_dir / f"edge-bundle-{version}.tar.gz"

    # Deterministic filler so the bundle has a realistic size for download drills.
    seed = hashlib.sha256(version.encode()).digest()
    image = bytearray()
    while len(image) < image_mb * 1024 * 1024:
        seed = hashlib.sha256(seed).digest()
        image += seed

    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, data in (
            ("manifest.json", json.dumps(spec, indent=2).encode()),
            ("rootfs.img", bytes(image)),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = 0
            tar.addfile(info, io.BytesIO(data))
    # mtime=0 makes the bundle byte-for-byte reproducible, so the sha256 in
    # releases/<version>.json stays valid when anyone rebuilds it
    bundle.write_bytes(gzip.compress(raw.getvalue(), compresslevel=1, mtime=0))

    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    descriptor = {
        "version": version,
        "url": f"{base_url.rstrip('/')}/{bundle.name}",
        "sha256": digest,
        "components": spec["components"],
        "notes": spec.get("notes", ""),
    }
    (releases_dir / f"{version}.json").write_text(json.dumps(descriptor, indent=2) + "\n")
    return descriptor


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("spec", type=Path)
    ap.add_argument("--out", type=Path, default=Path("artifacts"))
    ap.add_argument("--releases", type=Path, default=Path("releases"))
    ap.add_argument("--base-url", default="http://artifact-server:8000")
    ap.add_argument("--image-mb", type=int, default=8)
    args = ap.parse_args()
    d = build(args.spec, args.out, args.base_url, args.releases, args.image_mb)
    print(f"built {d['version']} sha256={d['sha256'][:16]}… -> {d['url']}")


if __name__ == "__main__":
    main()
