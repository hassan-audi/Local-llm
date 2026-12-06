"""Measure WDDM counter traffic from a small, explicit CUDA device allocation."""

import ctypes as c
import json
import os
import time

from gpu_monitor import Counters, MIB, cuda_luid, framebuffer
from llama_stack import SERVER


def check(status, function):
    if status:
        raise RuntimeError(f"{function} returned status {status}")


def main():
    luid = cuda_luid()
    driver = c.WinDLL("nvcuda.dll")
    wddm = Counters(luid)
    device = c.c_int()
    context = c.c_void_p()
    pointer = c.c_uint64()
    cublas_handle = c.c_void_p()
    free = c.c_size_t()
    total = c.c_size_t()
    cublas = None

    def snapshot(label):
        time.sleep(1.25)
        print(json.dumps({"phase": label, **framebuffer(), **wddm.sample(os.getpid())}), flush=True)

    try:
        snapshot("cuda-enumeration")
        check(driver.cuDeviceGet(c.byref(device), 0), "cuDeviceGet")
        check(driver.cuDevicePrimaryCtxRetain(c.byref(context), device), "cuDevicePrimaryCtxRetain")
        check(driver.cuCtxSetCurrent(context), "cuCtxSetCurrent")
        check(driver.cuMemGetInfo_v2(c.byref(free), c.byref(total)), "cuMemGetInfo_v2")
        if free.value < 4096 * MIB:
            raise RuntimeError("CUDA control requires 4 GiB available before allocating 64 MiB")
        snapshot("cuda-context")
        check(driver.cuMemAlloc_v2(c.byref(pointer), c.c_size_t(64 * MIB)), "cuMemAlloc_v2")
        check(driver.cuMemsetD8_v2(pointer, 21, c.c_size_t(64 * MIB)), "cuMemsetD8_v2")
        check(driver.cuCtxSynchronize(), "cuCtxSynchronize")
        snapshot("cuda-64MiB-device-allocation")
        runtime = SERVER.parent
        with os.add_dll_directory(str(runtime)):
            cublas = c.WinDLL(str(runtime / "cublas64_13.dll"))
            check(cublas.cublasCreate_v2(c.byref(cublas_handle)), "cublasCreate_v2")
        snapshot("cuda-cublas-context")
    finally:
        if cublas_handle.value:
            cublas.cublasDestroy_v2(cublas_handle)
        if pointer.value:
            driver.cuMemFree_v2(pointer)
        if context.value:
            driver.cuDevicePrimaryCtxRelease_v2(device)
        wddm.close()


if __name__ == "__main__":
    main()
