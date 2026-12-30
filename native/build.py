"""Fetch just the pinned sources, never the 1.3GB model archive."""

import hashlib
import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import urlopen

root = Path(__file__).resolve().parent
rev = json.loads((root.parent / "app/catalog.json").read_text())["revision"]
dest = root / "build"


def fetch(pair):
    name, digest = pair
    data = (
        (Path(os.environ["UPSTREAM"]) / name).read_bytes()
        if "UPSTREAM" in os.environ
        else urlopen(
            f"https://raw.githubusercontent.com/dkaraush/tinyasr/{rev}/{name}",
            timeout=90,
        ).read()
    )
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(name)
    path = dest / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


with ThreadPoolExecutor(5) as pool:
    list(pool.map(fetch, json.loads((root / "sources.json").read_text()).items()))
cargo = dest / "Cargo.toml"
cargo.write_text(cargo.read_text().replace('["rlib", "staticlib"]', '["cdylib"]'))
with (dest / "src/ffi.rs").open("a") as f:
    f.write((root / "phrases.rs").read_text())
subprocess.run(
    ["cargo", "build", "--offline", "--release", "--features", "c-api"],
    cwd=dest,
    check=True,
)
shutil.copy(dest / "target/release/libtinyasr.so", root.parent / "app")
