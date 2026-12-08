"""Own the repository's server and OpenWork process trees using Windows Jobs."""

import argparse
import base64
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.parse import quote
import urllib.request
from uuid import uuid4

import psutil
import lan
import openwork_protocol
import pywintypes
import win32api
import win32con
import win32event
import win32file
import win32gui
import win32job
import win32process

from bootstrap import RUNTIME, prepare
from gpu_monitor import WINDOW_FLAGS, framebuffer
from llama_stack import HTTP, MODEL, ROOT, request, write_json
from nvidia_policy import Driver, verified


STATE_DIR = RUNTIME / "stack"
STATE = STATE_DIR / "state.json"
KNOWN = STATE_DIR / "known-good.json"
RELEASE = STATE_DIR / "last-release.json"
PROFILE_DIR = STATE_DIR / "openwork-profile"
OPENWORK_SERVER = STATE_DIR / "openwork-server"
BASE = "http://127.0.0.1:8080"
PROFILES = {"full": "full-iq4-q4", "daily": "daily-iq4-q8-264k-mtp3"}
ACCOUNTING = win32job.JobObjectBasicAccountingInformation
PYTHON = Path(sys.executable).with_name("python.exe")
PYTHONW = PYTHON.with_name("pythonw.exe")


def load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save(path, value):
    temporary = path.with_name(path.name + f".{os.getpid()}.partial")
    write_json(temporary, value)
    temporary.replace(path)


def wait_for(check, timeout, description):
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        value = check()
        if value:
            return value
        time.sleep(0.5)
    raise RuntimeError(f"Timed out waiting for {description}")


@contextmanager
def controller_lock():
    workspace = hashlib.sha256(str(ROOT).casefold().encode()).hexdigest()[:24]
    lock = win32event.CreateMutex(None, False, f"Local\\LocalQwen-{workspace}")
    result = win32event.WaitForSingleObject(lock, 5000)
    if result not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
        lock.Close()
        raise RuntimeError("Another start, restart or terminate is in progress for this clone")
    try:
        yield
    finally:
        win32event.ReleaseMutex(lock)
        lock.Close()


class ProcessJob:
    def __init__(self):
        self.handle = win32job.CreateJobObject(None, "")
        kind = win32job.JobObjectExtendedLimitInformation
        limits = win32job.QueryInformationJobObject(self.handle, kind)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(self.handle, kind, limits)
        self.process = None
        self.pid = None

    def start(self, argv, *, env, output, visible=False):
        inheritable = pywintypes.SECURITY_ATTRIBUTES()
        inheritable.bInheritHandle = True
        std_out = win32file.CreateFile(str(output), win32con.GENERIC_WRITE, win32con.FILE_SHARE_READ,
                                       inheritable, win32con.CREATE_ALWAYS, 0, None)
        std_in = win32file.CreateFile("NUL", win32con.GENERIC_READ, win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE,
                                      inheritable, win32con.OPEN_EXISTING, 0, None)
        startup = win32process.STARTUPINFO()
        startup.dwFlags = win32con.STARTF_USESTDHANDLES
        startup.hStdInput, startup.hStdOutput, startup.hStdError = std_in, std_out, std_out
        flags = win32process.CREATE_SUSPENDED | (0 if visible else WINDOW_FLAGS)
        try:
            process, thread, pid, _ = win32process.CreateProcess(argv[0], subprocess.list2cmdline(argv), None, None,
                                                                 True, flags, env, str(ROOT), startup)
            try:
                win32job.AssignProcessToJobObject(self.handle, process)
                win32process.ResumeThread(thread)
            except Exception:
                win32api.TerminateProcess(process, 1)
                process.Close()
                raise
            finally:
                thread.Close()
            self.process, self.pid = process, pid
        finally:
            std_in.Close()
            std_out.Close()

    def alive(self):
        return self.process is not None and win32event.WaitForSingleObject(self.process, 0) == win32event.WAIT_TIMEOUT

    def remaining(self):
        return win32job.QueryInformationJobObject(self.handle, ACCOUNTING)["ActiveProcesses"]

    def close(self, graceful=False):
        if graceful and self.alive():
            def close_window(hwnd, _):
                if win32process.GetWindowThreadProcessId(hwnd)[1] == self.pid and win32gui.IsWindowVisible(hwnd):
                    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                return True

            win32gui.EnumWindows(close_window, None)
            win32event.WaitForSingleObject(self.process, 5000)
        try:
            if self.remaining():
                win32job.TerminateJobObject(self.handle, 0)
                wait_for(lambda: self.remaining() == 0, 15, "the owned process tree to exit")
        finally:
            self.handle.Close()
            if self.process is not None:
                self.process.Close()


def model_ready():
    try:
        health = request(BASE, "/health", timeout=3)
        if health.get("status") == "ok":
            return any(model["id"] == MODEL for model in request(BASE, "/v1/models", timeout=3)["data"])
    except (OSError, RuntimeError, KeyError):
        pass
    return False


def openwork_env():
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    OPENWORK_SERVER.mkdir(parents=True, exist_ok=True)
    workspace_file = PROFILE_DIR / "openwork-workspaces.json"
    saved = load(workspace_file)
    workspaces = saved.get("workspaces") or []
    workspace = next((item for item in workspaces
                      if item.get("workspaceType", "local") == "local" and item.get("path")
                      and Path(item["path"]).resolve() == ROOT), None)
    if workspace is None:
        workspace_id = "ws_" + hashlib.sha256(str(ROOT).encode()).hexdigest()[:12]
        workspace = {"id": workspace_id, "name": ROOT.name, "displayName": ROOT.name, "path": str(ROOT),
                     "preset": "starter", "workspaceType": "local"}
        workspaces = [*workspaces, workspace]
    workspace_id = workspace["id"]
    ids = {item["id"] for item in workspaces}
    repaired = {**saved, "workspaces": workspaces}
    for key in ("selectedId", "activeId", "watchedId", "selectedWorkspaceId", "watchedWorkspaceId"):
        if repaired.get(key) not in ids:
            repaired[key] = workspace_id
    if repaired != saved:
        save(workspace_file, repaired)

    server_file = OPENWORK_SERVER / "server.json"
    server = load(server_file)
    registered = server.get("workspaces") or []
    roots = server.get("authorizedRoots") or []
    if not any(item.get("id") == workspace_id for item in registered):
        server["workspaces"] = [*registered, workspace]
    if not any(Path(path).resolve() == ROOT for path in roots):
        server["authorizedRoots"] = [*roots, str(ROOT)]
    if server.get("workspaces") != registered or server.get("authorizedRoots") != roots:
        save(server_file, server)

    env = {
        **os.environ,
        "OPENWORK_ELECTRON_USERDATA": str(PROFILE_DIR),
        "OPENWORK_ELECTRON_DISABLE_PROTOCOL_REGISTRATION": "1",
        "OPENWORK_SERVER_CONFIG": str(server_file),
        "OPENWORK_RUNTIME_DB": str(OPENWORK_SERVER / "runtime.sqlite"),
        "OPENWORK_DESKTOP_BOOTSTRAP_PATH": str(PROFILE_DIR / "desktop-bootstrap.json"),
        "OPENWORK_ENGINE_V2_PREVIEW": "chat",
        "XDG_CONFIG_HOME": str(OPENWORK_SERVER / "xdg/config"),
        "XDG_DATA_HOME": str(OPENWORK_SERVER / "xdg/data"),
        "XDG_CACHE_HOME": str(OPENWORK_SERVER / "xdg/cache"),
        "XDG_STATE_HOME": str(OPENWORK_SERVER / "xdg/state"),
    }
    return env, workspace_id


def desktop_port():
    state = load(PROFILE_DIR / "openwork-server-state.json")
    match = next((port for path, port in state.get("workspacePorts", {}).items()
                  if path.replace("/", "\\").casefold() == str(ROOT).casefold()), None)
    return match or state.get("preferredPort")


def desktop_ready():
    port = desktop_port()
    credentials = load(PROFILE_DIR / "openwork-server-tokens.json").get("credentials", {})
    token = credentials.get("ownerToken")
    if not port or not token:
        return None
    base = f"http://127.0.0.1:{port}"
    auth = {"Authorization": f"Bearer {token}"}
    try:
        request(base, "/health", timeout=3, headers=auth)
        status = request(base, "/experimental/engine-v2-preview/status", timeout=3, headers=auth)
        if status.get("running") and status.get("chatRouting"):
            return base, auth, status.get("version")
    except (OSError, RuntimeError):
        pass
    return None


def select_default(base, auth, workspace):
    path = f"/workspace/{quote(workspace)}/default-model"
    current = request(base, path, timeout=8, headers=auth)
    if current.get("model"):
        return
    payload = json.dumps({"model": {"providerID": "local-qwen", "modelID": MODEL}}).encode()
    req = urllib.request.Request(base + path, data=payload, method="PUT",
                                 headers={"Content-Type": "application/json", **auth})
    with HTTP.open(req, timeout=8) as response:
        if response.status != 200:
            raise RuntimeError("OpenWork rejected the local workspace model")


def listen_available():
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind(("127.0.0.1", 8080))
        except OSError:
            return False
    return True


def ready_or_exited(job, check, signal, label):
    if signal.exists():
        raise RuntimeError("Startup canceled")
    if not job.alive():
        raise RuntimeError(f"{label} exited during startup")
    return check()


def supervisor(plan_file):
    plan = load(plan_file)
    nonce = plan["nonce"]
    signal = STATE_DIR / f"stop-{nonce}"
    baseline = framebuffer()
    state = {"pid": os.getpid(), "created": psutil.Process().create_time(), "nonce": nonce,
             "profile": plan["profile"], "status": "starting", "baseline": baseline, "lan": plan.get("lan")}
    save(STATE, state)
    final_error = None
    for runtime in plan["candidates"]:
        inference = ProcessJob()
        desktop = ProcessJob()
        stage = STATE_DIR / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
        stage.mkdir()
        listeners = ExitStack()
        try:
            env = {**os.environ, "LOCAL_QWEN_SERVER": runtime["server"]}
            inference.start([str(PYTHON), "-u", str(ROOT / "scripts/llama_stack.py"), "serve",
                             PROFILES[plan["profile"]], "--sync-opencode"], env=env, output=stage / "inference.log")
            wait_for(lambda: ready_or_exited(inference, model_ready, signal, "llama-server"), 240, "the local model")
            env, workspace = openwork_env()
            listeners.enter_context(openwork_protocol.registration(runtime["desktop"]))
            desktop.start([runtime["desktop"], "--disable-gpu"], env=env, output=stage / "openwork.log", visible=True)
            base, auth, engine_version = wait_for(lambda: ready_or_exited(desktop, desktop_ready, signal, "OpenWork"),
                                                 180, "OpenWork and OpenCode V2")
            select_default(base, auth, workspace)
            if plan.get("lan"):
                endpoint = listeners.enter_context(lan.serve(plan["lan"], lan.ManagedEngine(base, auth, desktop.pid)))
                lan.ready(endpoint)
                state["lan_url"] = endpoint
            save(KNOWN, runtime)
            state.update(status="ready", openwork=base, engine=engine_version, logs=str(stage),
                         inference_pid=inference.pid, desktop_pid=desktop.pid)
            save(STATE, state)
            while desktop.alive() and not signal.exists():
                if not inference.alive():
                    raise RuntimeError("The managed inference process exited")
                time.sleep(0.5)
            if not signal.exists() and (code := win32process.GetExitCodeProcess(desktop.process)):
                raise RuntimeError(f"OpenWork exited with code {code}")
            final_error = None
            break
        except Exception as error:
            final_error = f"{error}. Logs: {stage.relative_to(ROOT)}"
            if state.get("status") == "ready" or signal.exists():
                break
        finally:
            try:
                listeners.close()
            finally:
                try:
                    desktop.close(graceful=True)
                finally:
                    inference.close()
        print(f"Candidate did not start. {final_error}", file=sys.stderr, flush=True)

    wait_for(listen_available, 20, "port 8080 to be released")
    check_lan_released(state)
    free = framebuffer()
    deadline = time.monotonic() + 12
    while free["nvsmi_used_mib"] > baseline["nvsmi_used_mib"] + 512 and time.monotonic() < deadline:
        time.sleep(0.5)
        free = framebuffer()
    save(RELEASE, {"nonce": nonce, "before": baseline, "after": free, "port_released": True,
                   "owned_jobs_empty": True, "lan_port_released": bool(state.get("lan")), "error": final_error})
    state.update(status="failed" if final_error else "stopped", error=final_error)
    save(STATE, state)
    signal.unlink(missing_ok=True)
    return int(final_error is not None)


def process_for(state):
    try:
        owner = psutil.Process(state["pid"])
        if abs(owner.create_time() - state["created"]) < 0.01:
            return owner
    except (KeyError, psutil.NoSuchProcess, psutil.AccessDenied):
        pass
    return None


def check_lan_released(state):
    if state.get("lan"):
        address = state["lan"]["address"]

        def released():
            with socket.socket() as client:
                client.settimeout(1)
                return client.connect_ex((address, lan.PORT)) != 0

        wait_for(released, 15, f"LAN web port {lan.PORT} to be released")


def terminate():
    state = load(STATE)
    owner = process_for(state)
    if not owner:
        openwork_protocol.restore()
        print("The repository-managed stack is stopped.", flush=True)
        return
    signal = STATE_DIR / f"stop-{state['nonce']}"
    signal.touch()
    try:
        owner.wait(timeout=30)
    except psutil.TimeoutExpired:
        owner.terminate()
        owner.wait(timeout=15)
        openwork_protocol.restore()
        wait_for(listen_available, 20, "the GPU job and port 8080 to close")
        check_lan_released(state)
        record = {"nonce": state["nonce"], "before": state["baseline"], "after": framebuffer(),
                  "port_released": True, "owned_jobs_empty": True, "forced_supervisor_stop": True,
                  "lan_port_released": bool(state.get("lan"))}
        save(RELEASE, record)
    release = load(RELEASE)
    if release.get("nonce") != state["nonce"] or not release.get("port_released") or not release.get("owned_jobs_empty"):
        raise RuntimeError("Shutdown finished without a matching process and VRAM release record")
    before = release["before"]["nvsmi_used_mib"]
    if state.get("lan") and not release.get("lan_port_released"):
        raise RuntimeError("Shutdown did not verify release of the LAN listener")
    after = release["after"]["nvsmi_used_mib"]
    if after > before + 512:
        raise RuntimeError(f"Stack jobs are empty and port 8080 closed, but VRAM is {after - before} MiB above baseline")
    print(f"Stack stopped. Port 8080 released. Dedicated VRAM {before} MiB before startup, {after} MiB after shutdown.",
          flush=True)
    if state.get("lan"):
        print(f"LAN web port {lan.PORT} released.", flush=True)


def ensure_policy(server):
    with Driver() as driver:
        _, inspection = driver.inspect(server)
    if verified(inspection):
        return
    paths = [sys.executable, str(ROOT / "scripts/nvidia_policy.py"), server]
    literals = " ".join("'" + path.replace("'", "''") + "'" for path in paths)
    inner = f"& {literals} --enforce; exit $LASTEXITCODE"
    encoded = base64.b64encode(inner.encode("utf-16-le")).decode("ascii")
    command = ("$p = Start-Process powershell.exe -Verb RunAs -WindowStyle Hidden -Wait -PassThru "
               f"-ArgumentList '-NoProfile','-EncodedCommand','{encoded}'; exit $p.ExitCode")
    print("Windows approval is required to set Prefer No Sysmem Fallback for llama-server.exe.", flush=True)
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", command], check=True, timeout=180)
    with Driver() as driver:
        _, inspection = driver.inspect(server)
    if not verified(inspection):
        raise RuntimeError("Could not verify the saved NVIDIA CUDA policy")


def configured_lan_scheme(state):
    config = state.get("lan")
    return config.get("scheme", "https") if config else None


def start(profile, skip_update, source_update, lan_scheme):
    state = load(STATE)
    if process_for(state):
        same_profile = profile is None or state.get("profile") == profile
        same_lan = lan_scheme is None or configured_lan_scheme(state) == (lan_scheme or None)
        if state.get("status") == "ready" and same_profile and same_lan:
            print(f"Stack is already running at {BASE}/v1.", flush=True)
            print_lan(state)
            return
        raise RuntimeError("The stack is already running. Use restart-app.bat to change the model profile or LAN mode.")
    profile = profile or "full"
    if not listen_available():
        raise RuntimeError("Port 8080 is already in use. Close the other local inference server first.")
    candidates = prepare(load(KNOWN), skip_update, source_update)
    ensure_policy(candidates[0]["server"])
    lan_config = lan.network() if lan_scheme else None
    if lan_config:
        lan_config["scheme"] = lan_scheme
        lan.firewall(lan_config, elevate=True)
    nonce = uuid4().hex
    plan = STATE_DIR / f"launch-{nonce}.json"
    save(plan, {"nonce": nonce, "profile": profile, "candidates": candidates, "lan": lan_config})
    log = STATE_DIR / f"supervisor-{nonce}.log"
    with log.open("wb") as output:
        supervisor_process = subprocess.Popen([str(PYTHONW), "-u", str(Path(__file__).resolve()), "supervise", str(plan)],
                                              cwd=ROOT, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                              creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)

    def result():
        current = load(STATE)
        if supervisor_process.poll() is not None:
            if current.get("nonce") == nonce and current.get("error"):
                raise RuntimeError(current["error"])
            raise RuntimeError(f"The supervisor exited. See {log.relative_to(ROOT)}")
        return current if current.get("nonce") == nonce and current.get("status") == "ready" else None

    try:
        running = wait_for(result, 930, "the local stack to get ready")
    except BaseException:
        if supervisor_process.poll() is None:
            (STATE_DIR / f"stop-{nonce}").touch()
        raise
    print(f"Qwen ready at {BASE}/v1. OpenWork ready at {running['openwork']} with OpenCode V2 {running['engine']}.",
          flush=True)
    print_lan(running)


def print_lan(state):
    if state.get("lan_url"):
        url = state["lan_url"]
        if configured_lan_scheme(state) == "http":
            print(f"iPhone Safari: http://{lan.local_hostname()}:{lan.PORT} (IPv4: {url})\n"
                  "HTTP is unencrypted. Use it only on a trusted private network.", flush=True)
        else:
            print(f"iPhone Safari: {url}\nInstall and trust this public certificate profile on iPhone: {lan.PROFILE}", flush=True)
        print(f"Username: {lan.USER}\nPassword file: {lan.PASSWORD}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "restart", "terminate", "supervise"])
    parser.add_argument("plan", type=Path, nargs="?")
    parser.add_argument("--profile", choices=PROFILES)
    parser.add_argument("--skip-update", action="store_true")
    parser.add_argument("--source-update", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--lan", dest="lan_scheme", action="store_const", const="https")
    mode.add_argument("--lan-http", dest="lan_scheme", action="store_const", const="http")
    mode.add_argument("--no-lan", dest="lan_scheme", action="store_const", const="")
    args = parser.parse_args()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if args.action == "supervise":
        return supervisor(args.plan)
    with controller_lock():
        lan_scheme = args.lan_scheme
        if args.action == "restart" and lan_scheme is None:
            lan_scheme = configured_lan_scheme(load(STATE))
        if args.action in ("restart", "terminate"):
            terminate()
        if args.action in ("start", "restart"):
            start(args.profile, args.skip_update, args.source_update, lan_scheme)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, subprocess.SubprocessError, pywintypes.error) as error:
        print(error, file=sys.stderr, flush=True)
        sys.exit(1)
