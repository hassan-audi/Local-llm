"""Download pinned GitHub assets with resumable byte ranges and verify SHA-256."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import subprocess


CHUNK_SIZE = 16 * 1024 * 1024


def digest(path):
    checksum = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(8 * 1024 * 1024), b""):
            checksum.update(block)
    return checksum.hexdigest()


def fetch_chunk(url, part, start, stop):
    length = stop - start + 1
    for _ in range(8):
        offset = part.stat().st_size if part.exists() else 0
        if offset == length:
            return part
        if offset > length:
            raise RuntimeError(f"Unexpected size for {part}")
        command = [
            "curl.exe", "--fail", "--location", "--silent", "--show-error",
            "--connect-timeout", "15", "--max-time", "90", "--max-filesize", str(length - offset),
            "--range", f"{start + offset}-{stop}", "--write-out", "%{http_code}", url,
        ]
        # Keep the headers in stdout and append a partial response only after verifying its status.
        scratch = part.with_suffix(".incoming")
        command[1:1] = ["--output", str(scratch)]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.stdout == "206" and scratch.exists():
            with scratch.open("rb") as source, part.open("ab") as output:
                shutil.copyfileobj(source, output)
        if scratch.exists():
            scratch.unlink()
    if part.exists() and part.stat().st_size == length:
        return part
    raise RuntimeError(f"Unable to download range {start}-{stop} for {url}")


def fetch(asset, destination, workers):
    url = asset["browser_download_url"]
    path = destination / asset["name"]
    size = asset["size"]
    expected = asset["digest"].removeprefix("sha256:")
    if path.exists() and path.stat().st_size == size and digest(path) == expected:
        print(f"Verified {path.name} {expected}", flush=True)
        return
    parts = destination / f"{path.name}.parts"
    parts.mkdir(exist_ok=True)
    jobs = [(url, parts / f"{start:012d}.part", start, min(start + CHUNK_SIZE, size) - 1)
            for start in range(0, size, CHUNK_SIZE)]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        tasks = [pool.submit(fetch_chunk, *job) for job in jobs]
        with (parts / "assembled.partial").open("wb") as output:
            for index, task in enumerate(tasks, 1):
                with task.result().open("rb") as source:
                    shutil.copyfileobj(source, output)
                print(f"{path.name}: {index}/{len(tasks)} parts", flush=True)
    assembled = parts / "assembled.partial"
    if assembled.stat().st_size != size or digest(assembled) != expected:
        raise RuntimeError(f"Release verification failed for {path.name}")
    assembled.replace(path)
    for _, part, _, _ in jobs:
        part.unlink()
    parts.rmdir()
    print(f"Verified {path.name} {expected}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("assets", nargs="+")
    parser.add_argument("--workers", type=int, default=16)
    args = parser.parse_args()
    manifest = {asset["name"]: asset for asset in json.loads(args.manifest.read_text(encoding="utf-8-sig"))}
    for name in args.assets:
        fetch(manifest[name], args.manifest.parent, args.workers)


if __name__ == "__main__":
    main()
