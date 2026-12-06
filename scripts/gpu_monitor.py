"""Sample NVIDIA framebuffer memory and Windows WDDM process memory."""

import csv
import ctypes as c
from datetime import datetime, timezone
import os
import struct
import subprocess
from threading import Event, Thread
import time

import psutil
import win32pdh as pdh


MIB = 1024 * 1024
NVSMI = os.path.join(os.environ["SystemRoot"], "System32", "nvidia-smi.exe")
WINDOW_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# Measured with this driver and adapter by cuda_memory_control.py, before any model load.
CUDA_CONTEXT_SHARED_BYTES = 77_594_624
# The CUDA compute context adds one 2 MiB WDDM segment while substantial dedicated memory is still available.
CUDA_COMPUTE_SHARED_BYTES = CUDA_CONTEXT_SHARED_BYTES + 2 * MIB


def cuda_luid():
    driver = c.WinDLL("nvcuda.dll")
    device = c.c_int()
    luid = c.create_string_buffer(8)
    node_mask = c.c_uint()
    if driver.cuInit(0) or driver.cuDeviceGet(c.byref(device), 0):
        raise RuntimeError("CUDA device 0 could not be enumerated")
    if driver.cuDeviceGetLuid(luid, c.byref(node_mask), device):
        raise RuntimeError("CUDA device 0 WDDM LUID could not be read")
    low, high = struct.unpack("<II", luid.raw)
    return f"luid_0x{high:08x}_0x{low:08x}"


class Counters:
    def __init__(self, luid):
        self.query = pdh.OpenQuery()
        self.handles = {}
        path = next(path for path in pdh.ExpandCounterPath(r"\GPU Adapter Memory(*)\Dedicated Usage")
                    if luid in path.lower())
        self.luid = luid
        self.add("adapter_dedicated_bytes", path)
        self.add("adapter_shared_bytes", path.removesuffix("Dedicated Usage") + "Shared Usage")

    def add(self, name, path):
        self.handles[name] = pdh.AddCounter(self.query, path)

    def sample(self, pid):
        prefix = f"gpu process memory(pid_{pid}_{self.luid}"
        if "server_shared_bytes" not in self.handles:
            paths = pdh.ExpandCounterPath(r"\GPU Process Memory(*)\Shared Usage")
            for path in paths:
                if prefix in path.lower():
                    self.add("server_shared_bytes", path)
                    self.add("server_dedicated_bytes", path.removesuffix("Shared Usage") + "Dedicated Usage")
                    self.add("server_nonlocal_bytes", path.removesuffix("Shared Usage") + "Non Local Usage")
                    self.add("server_local_bytes", path.removesuffix("Shared Usage") + "Local Usage")
                    break
        pdh.CollectQueryData(self.query)
        return {name: pdh.GetFormattedCounterValue(handle, pdh.PDH_FMT_LARGE)[1]
                for name, handle in self.handles.items()}

    def close(self):
        pdh.CloseQuery(self.query)


def framebuffer():
    result = subprocess.run([
        NVSMI, "--id=0",
        "--query-gpu=memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,power.draw",
        "--format=csv,noheader,nounits",
    ], capture_output=True, text=True, check=True, timeout=5, creationflags=WINDOW_FLAGS)
    total, used, free, utilization, temperature, power = next(csv.reader(result.stdout.splitlines()))
    return {"nvsmi_total_mib": int(total), "nvsmi_used_mib": int(used), "nvsmi_free_mib": int(free),
            "gpu_utilization_pct": int(utilization), "gpu_temperature_c": float(temperature),
            "gpu_power_w": None if "N/A" in power else float(power)}


def system_memory():
    memory = psutil.virtual_memory()
    return {"system_used_bytes": memory.total - memory.available, "system_available_bytes": memory.available}


class GpuMonitor:
    columns = (
        "utc", "phase", "nvsmi_total_mib", "nvsmi_used_mib", "nvsmi_free_mib", "gpu_utilization_pct",
        "gpu_temperature_c", "gpu_power_w", "adapter_dedicated_bytes", "adapter_shared_bytes",
        "server_dedicated_bytes", "server_shared_bytes", "server_local_bytes", "server_nonlocal_bytes",
        "server_working_set_bytes", "server_private_bytes",
        "system_used_bytes", "system_available_bytes",
    )

    def __init__(self, child, output_path, interval=0.75, min_free_mib=0):
        self.child = child
        self.path = output_path
        self.interval = interval
        self.min_free_mib = min_free_mib
        self.phase = "startup"
        self.error = None
        self.process_seen = False
        self.finished = Event()
        self.thread = Thread(target=self.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.finished.set()
        self.thread.join(timeout=8)

    def run(self):
        counters = None
        try:
            counters = Counters(cuda_luid())
            process = psutil.Process(self.child.pid)
            with self.path.open("w", newline="", encoding="utf-8") as output:
                writer = csv.DictWriter(output, self.columns)
                writer.writeheader()
                while not self.finished.is_set() and self.child.poll() is None:
                    phase = self.phase
                    now = datetime.now(timezone.utc).isoformat()
                    frame = framebuffer()
                    windows = counters.sample(process.pid)
                    memory = process.memory_info()
                    writer.writerow({
                        "utc": now, "phase": phase, **frame, **windows, **system_memory(),
                        "server_working_set_bytes": memory.rss, "server_private_bytes": memory.private,
                    })
                    output.flush()
                    if "server_shared_bytes" in windows:
                        self.process_seen = True
                        if windows["server_shared_bytes"] > CUDA_COMPUTE_SHARED_BYTES:
                            raise RuntimeError(f"WDDM attributes {windows['server_shared_bytes']:,} shared bytes "
                                               f"to llama-server PID {process.pid} during {phase}")
                    if frame["nvsmi_free_mib"] < self.min_free_mib:
                        raise RuntimeError(f"Dedicated GPU headroom fell below {self.min_free_mib} MiB during {phase}")
                    self.finished.wait(self.interval)
        except Exception as error:
            if self.child.poll() is None and not self.finished.is_set():
                self.error = error
                self.child.terminate()
        finally:
            if counters is not None:
                counters.close()

    def assert_healthy(self, *, verify_pid=False):
        if self.error:
            raise RuntimeError(f"GPU memory guard stopped the server: {self.error}") from self.error
        if verify_pid and not self.process_seen:
            raise RuntimeError("WDDM never exposed a per-process GPU memory counter for llama-server")


def summarize(path, phase):
    with path.open(newline="", encoding="utf-8") as source:
        samples = [row for row in csv.DictReader(source) if row["phase"] == phase]
    fields = ("nvsmi_used_mib", "adapter_shared_bytes", "server_dedicated_bytes", "server_shared_bytes",
              "server_working_set_bytes", "server_private_bytes", "system_used_bytes")
    summary = {"samples": len(samples)}
    for field in fields:
        values = [int(row[field]) for row in samples if row[field]]
        summary[f"peak_{field}"] = max(values, default=None)
    amount = summary["peak_server_shared_bytes"]
    summary["shared_spill"] = None if amount is None else amount > CUDA_COMPUTE_SHARED_BYTES
    return summary
