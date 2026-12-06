"""Verify the NVIDIA DRS CUDA sysmem policy for llama-server.exe on Windows."""

import argparse
import ctypes as c
import json
from pathlib import Path


DWORD = c.c_uint32
HANDLE = c.c_void_p
TEXT = c.c_wchar * 2048
STATUSES = {-137: "Administrator privileges required", -160: "setting absent",
            -163: "profile absent", -166: "application absent"}
SETTING_ID = 0x10FB3A1C
NO_SYSMEM = 2
PROFILE_NAME = "Local Qwen llama-server"


class Value(c.Union):
    _pack_ = 4
    _fields_ = [("value", DWORD), ("binary", c.c_ubyte * 4100)]


class Setting(c.Structure):
    _pack_ = 4
    _fields_ = [
        ("version", DWORD), ("name", TEXT), ("id", DWORD), ("type", DWORD),
        ("location", DWORD), ("predefined", DWORD), ("default_valid", DWORD),
        ("default", Value), ("current", Value),
    ]


class Application(c.Structure):
    _fields_ = [
        ("version", DWORD), ("predefined", DWORD), ("name", TEXT),
        ("friendly", TEXT), ("launcher", TEXT), ("file_in_folder", TEXT),
        ("flags", DWORD), ("command_line", TEXT),
    ]


class Profile(c.Structure):
    _fields_ = [
        ("version", DWORD), ("name", TEXT), ("gpu_support", DWORD),
        ("predefined", DWORD), ("apps", DWORD), ("settings", DWORD),
    ]


def structure(kind, version=1):
    result = kind()
    result.version = c.sizeof(kind) | version << 16
    return result


class Driver:
    def __init__(self):
        self.library = c.CDLL("nvapi64.dll")
        self.query = self.library.nvapi_QueryInterface
        self.query.argtypes = [DWORD]
        self.query.restype = HANDLE
        self.session = HANDLE()

    def call(self, name, function_id, types, *args, allowed=()):
        address = self.query(function_id)
        if not address:
            raise RuntimeError(f"NVAPI omitted {name}")
        function = c.CFUNCTYPE(c.c_int, *types)(address)
        status = function(*args)
        if status and status not in allowed:
            raise RuntimeError(f"{name} failed ({status}: {STATUSES.get(status, 'NVAPI error')})")
        return status

    def drs(self, name, function_id, types=(), *args, allowed=()):
        return self.call(name, function_id, (HANDLE, *types), self.session, *args, allowed=allowed)

    def __enter__(self):
        self.call("Initialize", 0x0150E828, ())
        self.call("CreateSession", 0x0694D52E, (c.POINTER(HANDLE),), c.byref(self.session))
        try:
            self.drs("LoadSettings", 0x375DBD6B)
        except Exception:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *_):
        self.drs("DestroySession", 0xDAD9CFF8)

    def setting(self, profile):
        entry = structure(Setting)
        status = self.drs("GetSetting", 0x73BF8338, (HANDLE, DWORD, c.POINTER(Setting)),
                          profile, SETTING_ID, c.byref(entry), allowed=(-160,))
        if status:
            return None
        if entry.type != 0:
            raise RuntimeError(f"Unexpected CUDA policy setting type {entry.type}")
        return {"value": entry.current.value, "location": entry.location, "name": entry.name}

    def inspect(self, executable):
        application = structure(Application, 4)
        profile = HANDLE()
        status = self.drs("FindApplicationByName", 0xEEE566B2,
                          (c.c_wchar_p, c.POINTER(HANDLE), c.POINTER(Application)),
                          executable, c.byref(profile), c.byref(application), allowed=(-166,))
        if status:
            status = self.drs("FindApplicationByName", 0xEEE566B2,
                              (c.c_wchar_p, c.POINTER(HANDLE), c.POINTER(Application)),
                              Path(executable).name, c.byref(profile), c.byref(application), allowed=(-166,))
        base = HANDLE()
        self.drs("GetBaseProfile", 0xDA8466A0, (c.POINTER(HANDLE),), c.byref(base))
        return profile, {
            "executable": executable,
            "application": None if status else application.name,
            "application_policy": None if status else self.setting(profile),
            "global_policy": self.setting(base),
        }

    def enforce(self, executable, profile, inspection):
        if profile.value:
            profile_info = structure(Profile)
            self.drs("GetProfileInfo", 0x61CD6FD6, (HANDLE, c.POINTER(Profile)),
                     profile, c.byref(profile_info))
            if profile_info.name != PROFILE_NAME or profile_info.apps != 1:
                raise RuntimeError(f"Existing profile {profile_info.name!r} belongs to another setup")
        else:
            profile_info = structure(Profile)
            profile_info.name = PROFILE_NAME
            self.drs("CreateProfile", 0xCC176068, (c.POINTER(Profile), c.POINTER(HANDLE)),
                     c.byref(profile_info), c.byref(profile))
            application = structure(Application, 4)
            application.name = Path(executable).name
            application.friendly = "Local Qwen llama-server"
            self.drs("CreateApplication", 0x4347A9DE, (HANDLE, c.POINTER(Application)),
                     profile, c.byref(application))
        entry = structure(Setting)
        entry.id = SETTING_ID
        entry.current.value = NO_SYSMEM
        self.drs("SetSetting", 0x577DD202, (HANDLE, c.POINTER(Setting)), profile, c.byref(entry))
        self.drs("SaveSettings", 0xFCBC7E14)


def verified(inspection):
    effective = inspection["application_policy"] or inspection["global_policy"] or {}
    return effective.get("value") == NO_SYSMEM


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable")
    parser.add_argument("--enforce", action="store_true", help="set an executable-specific policy")
    args = parser.parse_args()
    executable = str(Path(args.executable).resolve())
    with Driver() as driver:
        profile, inspection = driver.inspect(executable)
        if args.enforce and not verified(inspection):
            print(json.dumps({"before": inspection}), flush=True)
            driver.enforce(executable, profile, inspection)
    if args.enforce:
        with Driver() as driver:
            _, inspection = driver.inspect(executable)
    print(json.dumps({**inspection, "verified_no_sysmem": verified(inspection)}))
    return 0 if verified(inspection) else 2


if __name__ == "__main__":
    raise SystemExit(main())
