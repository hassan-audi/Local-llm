"""Prepare a verified local runtime and stage upstream updates beside the working build."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import urllib.request
import zipfile

import win32api

from fetch_releases import digest, fetch
from llama_stack import MODELS, ROOT, write_json


RUNTIME = ROOT / "runtime"
DOWNLOADS = RUNTIME / "downloads"
LOCK = json.loads((ROOT / "upstream-lock.json").read_text(encoding="utf-8"))
REQUIRED_FLAGS = ("--load-mode", "--lazy-mode", "draft-mtp", "--jinja", "--cache-prompt")


def version(executable):
    result = subprocess.run([str(executable), "--version"], capture_output=True, text=True, timeout=20, check=True)
    return (result.stdout + result.stderr).strip().splitlines()[0]


def file_version(executable):
    info = win32api.GetFileVersionInfo(str(executable), "\\")
    first, second = info["FileVersionMS"], info["FileVersionLS"]
    return f"{first >> 16}.{first & 0xFFFF}.{second >> 16}"


def candidate_ok(path):
    result = subprocess.run([str(path), "--help"], capture_output=True, text=True, timeout=30, check=True)
    if any(flag not in result.stdout for flag in REQUIRED_FLAGS):
        raise RuntimeError(f"llama-server has an incompatible CLI: {path.name}")


def github(repo, suffix):
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/{suffix}",
                                 headers={"User-Agent": "Local-LLM-runtime", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=15) as response:
        return json.load(response)


def download(asset, package):
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    url = f"https://github.com/{package['repo']}/releases/download/{package['release']}/{asset['name']}"
    fetch({**asset, "browser_download_url": url}, DOWNLOADS, workers=12)
    return DOWNLOADS / asset["name"]


def install_llama(package, directory):
    executable = directory / "llama-server.exe"
    if executable.is_file() and (directory / "installed.json").is_file():
        candidate_ok(executable)
        return executable
    assets = [download(asset, package) for asset in package["assets"]]
    directory.mkdir(parents=True, exist_ok=True)
    for asset in assets:
        with zipfile.ZipFile(asset) as archive:
            root = directory.resolve()
            for member in archive.namelist():
                (directory / member).resolve().relative_to(root)
            archive.extractall(directory)
    candidate_ok(executable)
    write_json(directory / "installed.json", {"release": package["release"], "version": version(executable)})
    return executable


def install_desktop(package, directory):
    executable = directory / "OpenWork.exe"
    if executable.is_file() and file_version(executable) == package["release"].lstrip("v"):
        return executable
    installer = download(package["assets"][0], package)
    command = ("Import-Module (Join-Path $PSHOME 'Modules/Microsoft.PowerShell.Security/Microsoft.PowerShell.Security.psd1'); "
               "$signature = Get-AuthenticodeSignature -LiteralPath $env:LOCAL_QWEN_INSTALLER; "
               "if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'Different Ai Inc') { exit 3 }")
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", command],
                   env={**os.environ, "LOCAL_QWEN_INSTALLER": str(installer)}, check=True, timeout=30)
    subprocess.run([str(installer), "/S", f"/D={directory}"], check=True, timeout=300)
    if not executable.is_file() or file_version(executable) != package["release"].lstrip("v"):
        raise RuntimeError("OpenWork installer did not produce the expected desktop version")
    return executable


def ensure_model():
    spec = LOCK["model"]
    quant = spec["quant"]
    records = {}
    stamp = MODELS / "verified.json"
    previous = json.loads(stamp.read_text(encoding="utf-8")) if stamp.is_file() else {}
    for shard in spec["shards"]:
        name = shard["name"]
        path = MODELS / quant / name
        if not path.is_file() or path.stat().st_size != shard["size"]:
            os.environ.setdefault("HF_XET_CACHE", str(RUNTIME / "xet"))
            os.environ.setdefault("HF_XET_HIGH_PERFORMANCE", "1")
            os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
            from huggingface_hub import hf_hub_download
            hf_hub_download(spec["repo"], f"{quant}/{name}", revision=spec["revision"], local_dir=MODELS,
                            token=False, force_download=path.exists())
        info = path.stat()
        proof = {"size": info.st_size, "mtime_ns": info.st_mtime_ns, "sha256": shard["sha256"]}
        if previous.get(name) != proof:
            print(f"Verifying {name}", flush=True)
            if info.st_size != shard["size"] or digest(path) != shard["sha256"]:
                raise RuntimeError(f"GGUF integrity check failed: {name}")
        records[name] = proof
    if records != previous:
        write_json(stamp, records)


def release_package(repo, release, names):
    assets = {asset["name"]: asset for asset in release["assets"] if (asset.get("digest") or "").startswith("sha256:")}
    if any(name not in assets for name in names):
        return None
    chosen = [{key: assets[name][key] for key in ("name", "size", "digest")} for name in names]
    return {"repo": repo, "release": release["tag_name"], "assets": chosen}


def head(repo):
    command = ["git", "ls-remote", "--symref", f"https://github.com/{repo}.git", "HEAD"]
    result = subprocess.run(command, capture_output=True, text=True, timeout=20, check=True)
    lines = result.stdout.splitlines()
    branch = next(line.split()[1].removeprefix("refs/heads/") for line in lines if line.startswith("ref:"))
    commit = next(line.split()[0] for line in lines if not line.startswith("ref:"))
    print(f"{repo} {branch} HEAD {commit[:12]}", flush=True)
    return branch, commit


def build_source(branch, commit):
    repo = LOCK["llama"]["repo"]
    source = RUNTIME / "upstream/llama.cpp"
    build = RUNTIME / "build" / commit[:12]
    executable = build / "bin/Release/llama-server.exe"
    if executable.is_file():
        candidate_ok(executable)
        return executable
    if not all(shutil.which(name) for name in ("git", "cmake", "nvcc")):
        raise RuntimeError("Source updates require Git, CMake, a CUDA toolkit and Visual Studio C++ Build Tools")
    if not source.exists():
        source.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--depth", "1", "--branch", branch,
                        f"https://github.com/{repo}.git", str(source)], check=True, timeout=180)
    status = subprocess.check_output(["git", "-C", str(source), "status", "--porcelain"], text=True)
    if status.strip():
        raise RuntimeError("The local upstream source has edits. Preserving them and using the verified binary.")
    subprocess.run(["git", "-C", str(source), "fetch", "--depth", "1", "origin", branch], check=True, timeout=120)
    subprocess.run(["git", "-C", str(source), "checkout", "--detach", commit], check=True, timeout=30)
    subprocess.run(["cmake", "-S", str(source), "-B", str(build), "-A", "x64", "-DGGML_CUDA=ON",
                    "-DLLAMA_BUILD_TESTS=OFF", "-DLLAMA_BUILD_EXAMPLES=OFF", "-DLLAMA_BUILD_SERVER=ON"],
                   check=True, timeout=600)
    subprocess.run(["cmake", "--build", str(build), "--target", "llama-server", "--config", "Release", "--parallel"],
                   check=True, timeout=3600)
    candidate_ok(executable)
    return executable


def prepare(known, skip_update, source_update):
    llama = LOCK["llama"]
    desktop = LOCK["desktop"]
    existing_server = RUNTIME / "llama.cpp/llama-server.exe"
    existing_app = RUNTIME / "openwork/OpenWork.exe"
    if not existing_server.is_file() or llama["release"][1:] not in version(existing_server):
        existing_server = install_llama(llama, RUNTIME / "releases/llama" / llama["release"])
    candidate_ok(existing_server)
    if not existing_app.is_file() or file_version(existing_app) != desktop["release"].lstrip("v"):
        existing_app = install_desktop(desktop, RUNTIME / "releases/openwork" / desktop["release"])
    ensure_model()
    fallback = {"server": str(existing_server), "desktop": str(existing_app)}
    if known and all(Path(known.get(key, "")).is_file() for key in fallback):
        verified = {key: known[key] for key in fallback}
    else:
        verified = fallback
    if skip_update:
        return [verified, fallback] if verified != fallback else [verified]

    latest = dict(verified)
    try:
        branch, commit = head(llama["repo"])
        if source_update or (RUNTIME / "upstream/llama.cpp/.git").exists():
            latest["server"] = str(build_source(branch, commit))
        else:
            current_build = re.search(r"\bbuild (\d+)\b", version(Path(verified["server"])))
            minimum = max(int(llama["release"][1:]), int(current_build[1]) if current_build else 0)
            for release in github(llama["repo"], "releases?per_page=12"):
                tag = release["tag_name"]
                if not tag.startswith("b") or not tag[1:].isdigit() or int(tag[1:]) <= minimum:
                    continue
                names = (f"llama-{tag}-bin-win-cuda-13.5-x64.zip", "cudart-llama-bin-win-cuda-13.5-x64.zip")
                candidate = release_package(llama["repo"], release, names)
                if candidate:
                    latest["server"] = str(install_llama(candidate, RUNTIME / "releases/llama" / tag))
                    break
    except Exception as error:
        print(f"llama.cpp update unavailable. Retaining the verified runtime. {error}", flush=True)
    try:
        head(desktop["repo"])
        release = github(desktop["repo"], "releases/latest")
        tag = release["tag_name"]
        current = tuple(map(int, file_version(Path(verified["desktop"])).split(".")))
        if tag.startswith("v") and tuple(map(int, tag.removeprefix("v").split("."))) > current:
            candidate = release_package(desktop["repo"], release, (f"openwork-win-x64-{tag[1:]}.exe",))
            if candidate:
                latest["desktop"] = str(install_desktop(candidate, RUNTIME / "releases/openwork" / tag))
    except Exception as error:
        print(f"OpenWork update unavailable. Retaining the verified runtime. {error}", flush=True)
    candidates = [latest]
    for runtime in (verified, fallback):
        if runtime not in candidates:
            candidates.append(runtime)
    return candidates
