"""Run the pinned Qwen4 server or collect guarded inference benchmarks."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

from gpu_monitor import CUDA_COMPUTE_SHARED_BYTES, CUDA_CONTEXT_SHARED_BYTES, GpuMonitor, WINDOW_FLAGS, framebuffer, summarize
from nvidia_policy import Driver, verified


ROOT = Path(__file__).resolve().parent.parent
PINNED_LLAMA = json.loads((ROOT / "upstream-lock.json").read_text(encoding="utf-8"))["llama"]["release"]
INSTALLED_SERVER = ROOT / "runtime/llama.cpp/llama-server.exe"
PINNED_SERVER = ROOT / "runtime/releases/llama" / PINNED_LLAMA / "llama-server.exe"
SERVER = Path(os.environ.get("LOCAL_QWEN_SERVER", INSTALLED_SERVER if INSTALLED_SERVER.is_file() else PINNED_SERVER))
MODELS = ROOT / "models/Qwen4-35B-A3B"
MODEL = "qwen4-35b-a3b"
RESULTS = ROOT / "benchmarks/runs"
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
DEPTHS = (32768, 131072, 262144, 512000)


def request(base, path, payload=None, timeout=14400, headers=None):
    data = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(base + path, data=data, headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with HTTP.open(req, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"{path} returned HTTP {error.code}: {error.read(1300).decode(errors='replace')}") from error


def server_arguments(profile, port):
    quant = profile["quant"]
    model = MODELS / quant / f"Qwen4-35B-A3B-{quant}-00001-of-00002.gguf"
    if not model.is_file() or not model.with_name(model.name.replace("00001-of", "00002-of")).is_file():
        raise RuntimeError(f"Missing a model shard for {model}")
    flags = [
        "--model", str(model), "--alias", MODEL, "--host", "127.0.0.1", "--port", str(port),
        "--device", "CUDA0", "--fit", "off", "--n-gpu-layers", "999", "--jinja", "--flash-attn", "on",
        "--parallel", "1", "--no-context-shift", "--cache-prompt", "--cache-reuse", "0",
        "--no-cache-idle-slots", "--override-tensor", "per_layer_token_embd=CPU",
        "--ctx-size", str(profile["context"]), "--threads", str(profile.get("threads", 16)),
        "--threads-batch", str(profile.get("threads_batch", 16)),
        "--batch-size", str(profile.get("batch", 1024)), "--ubatch-size", str(profile.get("ubatch", 512)),
        "--cache-type-k", profile["kv_k"], "--cache-type-v", profile["kv_v"],
        "--cache-ram", str(profile.get("cache_ram", 0)), "--ctx-checkpoints", str(profile.get("checkpoints", 32)),
        "--metrics", "--slots",
    ]
    if profile.get("cpu_expert_layers", 0):
        flags.extend(["--n-cpu-moe", str(profile["cpu_expert_layers"])])
    flags.extend(["--load-mode", profile.get("load_mode", "auto"),
                  "--lazy-mode", profile.get("lazy_mode", "auto")])
    depth = profile.get("mtp", 0)
    if depth:
        flags.extend(["--spec-type", "draft-mtp", "--spec-draft-n-max", str(depth),
                      "--spec-draft-type-k", profile["kv_k"], "--spec-draft-type-v", profile["kv_v"]])
    else:
        flags.extend(["--spec-type", "none"])
    return [str(SERVER), *flags]


def run_directory(label):
    path = RESULTS / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + label)
    path.mkdir(parents=True)
    return path


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def sync_opencode(profile, port):
    path = ROOT / "opencode.jsonc"
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as exception:
        raise RuntimeError(f"Preserving edited JSONC at {path}. Set its provider limit and baseURL for this profile.") from exception
    provider = config["providers"]["local-qwen"]
    model = provider["models"][MODEL]
    context = profile["context"]
    output = model["limit"]["output"]
    limit = {"context": context, "input": context - output, "output": output}
    address = f"http://127.0.0.1:{port}/v1"
    tokenizer = f"http://127.0.0.1:{port}/tokenize"
    continuity = next((plugin for plugin in config.get("plugins", [])
                       if isinstance(plugin, dict) and plugin.get("package") == "./.opencode/continuity"), None)
    matching_plugin = not continuity or continuity["options"].get("tokenizer") == tokenizer
    if model["limit"] == limit and provider["settings"]["baseURL"] == address and matching_plugin:
        return
    model["limit"] = limit
    provider["settings"]["baseURL"] = address
    if continuity:
        continuity["options"]["tokenizer"] = tokenizer
    temp = path.with_suffix(".jsonc.tmp")
    write_json(temp, config)
    temp.replace(path)


@contextmanager
def running(profile, output, port, allow_flagged_policy=False):
    args = server_arguments(profile, port)
    with Driver() as driver:
        _, inspection = driver.inspect(str(SERVER))
    policy_ok = verified(inspection)
    baseline = framebuffer()
    min_free_mib = 0 if policy_ok else 768
    write_json(output / "launch.json", {"argv": args, "profile": profile, "policy": inspection,
                                      "verified_no_sysmem": policy_ok, "prelaunch": baseline,
                                      "control_shared_bytes": CUDA_CONTEXT_SHARED_BYTES,
                                      "compute_shared_bytes": CUDA_COMPUTE_SHARED_BYTES,
                                      "min_free_mib": min_free_mib})
    if not policy_ok:
        if not allow_flagged_policy:
            raise RuntimeError("NVIDIA CUDA sysmem fallback policy has not been verified for llama-server.exe")
        print("CUDA sysmem fallback policy is driver-controlled. WDDM shared-memory guard is active.", flush=True)
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", port))
    env = {key: value for key, value in os.environ.items() if not key.startswith("LLAMA_ARG_")}
    env.update({"GGML_CUDA_NO_PINNED": "1", "GGML_CUDA_REGISTER_HOST": "0",
                "GGML_CUDA_ENABLE_UNIFIED_MEMORY": "0", "CUDA_VISIBLE_DEVICES": "0"})
    with (output / "server.log").open("wb") as log:
        child = subprocess.Popen(args, cwd=SERVER.parent, env=env, stdout=log, stderr=subprocess.STDOUT,
                                 creationflags=WINDOW_FLAGS)
        base = f"http://127.0.0.1:{port}"
        try:
            with GpuMonitor(child, output / "memory.csv", min_free_mib=min_free_mib) as monitor:
                try:
                    deadline = time.monotonic() + 600
                    while time.monotonic() < deadline:
                        monitor.assert_healthy()
                        if child.poll() is not None:
                            raise RuntimeError(f"llama-server exited with code {child.returncode}. See {log.name}")
                        try:
                            if request(base, "/health", timeout=3).get("status") == "ok" and monitor.process_seen:
                                break
                        except (RuntimeError, OSError):
                            pass
                        time.sleep(0.75)
                    else:
                        raise RuntimeError(f"llama-server failed to become ready with GPU telemetry. See {log.name}")
                    monitor.assert_healthy(verify_pid=True)
                    yield base, child, monitor
                    monitor.assert_healthy(verify_pid=True)
                except Exception:
                    monitor.assert_healthy()
                    raise
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=15)


def tokenize(base, text):
    return request(base, "/tokenize", {"content": text, "add_special": False, "parse_special": False})["tokens"]


def corpus_text(repetitions=800):
    components = ("parser", "scheduler", "logger", "validator", "renderer", "index", "database", "worker")
    return "".join(
        f"\n## Review record {n}\n"
        f"The {components[n % len(components)]} team validated version {n % 97}.{n % 19}. "
        f"Fixture {n * 104729 % 10000019:07} covers an empty input and a failed lookup. "
        "The integration test records start time, message count, elapsed seconds, and the observed exit status. "
        "Reproduce locally with an isolated temporary directory and compare the final log to the expected snapshot. "
        "The implementation tracks only the current request and stores completed records in append order.\n"
        for n in range(repetitions)
    )


def fill(corpus, count):
    return (corpus * (count // len(corpus) + 1))[:count]


def complete(base, prompt, length=128, cache=False, force_length=True, stop=None):
    params = {"prompt": prompt, "n_predict": length, "cache_prompt": cache,
              "ignore_eos": force_length, "temperature": 0, "seed": 12345}
    if stop:
        params["stop"] = stop
    return request(base, "/completion", params)


def performance(base, monitor, output, profile, depths, repetitions, decode):
    corpus = tokenize(base, corpus_text())
    for depth in depths:
        for repetition in range(1, repetitions + 1):
            phase = f"p{depth}-r{repetition}"
            if depth + decode >= profile["context"]:
                row = {"phase": phase, "requested_prompt_tokens": depth, "status": "outside context budget"}
            else:
                monitor.phase = phase
                start = time.monotonic()
                result = complete(base, fill(corpus, depth), decode)
                elapsed = time.monotonic() - start
                monitor.assert_healthy(verify_pid=True)
                timing = result.get("timings", {})
                row = {"phase": phase, "requested_prompt_tokens": depth, "wall_seconds": elapsed,
                       "status": "pass" if timing.get("prompt_n") == depth and timing.get("predicted_n") == decode
                       else "token count mismatch", "timings": timing,
                       "tokens_evaluated": result.get("tokens_evaluated"), "tokens_cached": result.get("tokens_cached"),
                       **summarize(output / "memory.csv", phase)}
            with (output / "performance.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row) + "\n")
            print(json.dumps(row), flush=True)


def probe_needle(base, depth, corpus, fraction):
    label = f"{fraction:.2f}"
    secret = "FG-" + hashlib.sha256(f"qwen4-depth-{depth}-{label}".encode()).hexdigest()[:12].upper()
    start = tokenize(base, "Read this technical review archive. Remember the authorization code for Boreal Lantern.\n")
    needle = tokenize(base, f"\nRELEASE RECORD: The authorization code for Boreal Lantern is {secret}.\n")
    end = tokenize(base, "\nQuestion: What is the exact authorization code for Boreal Lantern? Output only the code.\nAnswer:")
    left = int(depth * fraction) - len(start)
    right = depth - len(start) - left - len(needle) - len(end)
    next_passage = (left + 137) % len(corpus)
    right_corpus = corpus[next_passage:] + corpus[:next_passage]
    prompt = start + fill(corpus, left) + needle + fill(right_corpus, right) + end
    result = complete(base, prompt, length=36, force_length=False, stop=["\n"])
    text = result["content"].strip()
    suffix = tokenize(base, f"{text}\nFollow-up: Repeat the code exactly.\nAnswer:")
    appended = complete(base, prompt + suffix, length=20, cache=True, force_length=False, stop=["\n"])
    return {"depth": depth, "position": fraction, "expected": secret, "received": text,
            "pass": text == secret, "recall_pass": secret in text, "timings": result.get("timings"),
            "append_timings": appended.get("timings"), "append_received": appended["content"].strip()}


def probe_cache(base, corpus):
    head = fill(corpus, 32768)
    tail = tokenize(base, "\nAppend the next dated review record.\n")
    first = complete(base, head, length=8, cache=False)
    second = complete(base, head + tail, length=8, cache=True)
    rewritten = complete(base, head[:1536] + tail + head[1536:] + tail, length=8, cache=True)
    return [{"request": label, "tokens_evaluated": item.get("tokens_evaluated"),
             "tokens_cached": item.get("tokens_cached"), "timings": item.get("timings")}
            for label, item in [("cold", first), ("append", second), ("rewrite", rewritten)]]


def probe_tools(base):
    def tool(name, description, parameters):
        return {"type": "function", "function": {"name": name, "description": description,
                "parameters": {"type": "object", "properties": {k: {"type": v} for k, v in parameters.items()},
                               "required": list(parameters), "additionalProperties": False}}}

    tools = [tool("read_fixture", "Look up the integer in a test fixture", {"key": "string"}),
             tool("double_number", "Double the integer given as value", {"value": "integer"})]
    messages = [{"role": "user", "content": "Call read_fixture with key cobalt. Next call double_number with the "
                 "integer returned by read_fixture. Finally answer with only the result of double_number. "
                 "Make exactly one tool call at a time."}]
    evidence = []
    for expected_name, expected_args, answer in [("read_fixture", {"key": "cobalt"}, "37"),
                                                 ("double_number", {"value": 37}, "74"),
                                                 (None, None, None)]:
        result = request(base, "/v1/chat/completions", {"model": MODEL, "messages": messages, "tools": tools,
                         "temperature": 0, "seed": 12345, "max_tokens": 512, "parallel_tool_calls": False,
                         "chat_template_kwargs": {"enable_thinking": False}})
        choice = result["choices"][0]
        message = choice["message"]
        calls = message.get("tool_calls", [])
        evidence.append({"message": message, "finish_reason": choice["finish_reason"], "usage": result.get("usage"),
                         "timings": result.get("timings")})
        if expected_name is None:
            success = not calls and (message.get("content") or "").strip() == "74"
            return {"pass": success, "requests": evidence}
        if len(calls) != 1 or choice["finish_reason"] != "tool_calls":
            return {"pass": False, "requests": evidence}
        function = calls[0]["function"]
        if function["name"] != expected_name or json.loads(function["arguments"]) != expected_args:
            return {"pass": False, "requests": evidence}
        messages.append(message)
        messages.append({"role": "tool", "tool_call_id": calls[0]["id"], "content": answer})
    raise AssertionError("Tool test did not produce a verdict")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["serve", "bench", "probe", "startup"])
    parser.add_argument("profile")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--depths", type=int, nargs="+", default=DEPTHS)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--decode", type=int, default=128)
    parser.add_argument("--needle-depth", type=int, default=512000)
    parser.add_argument("--positions", type=float, nargs="+", default=[0.1, 0.5, 0.9])
    parser.add_argument("--skip-needle", action="store_true")
    parser.add_argument("--serve-after", action="store_true")
    parser.add_argument("--sync-opencode", action="store_true")
    parser.add_argument("--flag-driver-policy", action="store_true",
                        help="log unverified policy and terminate if WDDM shared use exceeds the measured CUDA baseline")
    profiles = json.loads((ROOT / "profiles.json").read_text(encoding="utf-8"))
    args = parser.parse_args()
    if args.profile not in profiles:
        parser.error(f"unknown profile {args.profile}; choose from {', '.join(profiles)}")
    profile = profiles[args.profile]
    output = run_directory(args.profile)
    print(f"Run artifacts: {output}", flush=True)
    try:
        with running(profile, output, args.port, args.flag_driver_policy) as (base, child, monitor):
            monitor.phase = "ready"
            if args.sync_opencode:
                sync_opencode(profile, args.port)
            print(f"llama-server ready at {base}, PID {child.pid}", flush=True)
            if args.action == "startup":
                time.sleep(2)
                return
            if args.action == "bench":
                performance(base, monitor, output, profile, args.depths, args.repeat, args.decode)
            if args.action == "probe":
                monitor.phase = "cache"
                corpus = tokenize(base, corpus_text())
                write_json(output / "cache.json", probe_cache(base, corpus))
                monitor.phase = "tools"
                write_json(output / "tools.json", probe_tools(base))
                if not args.skip_needle:
                    if args.needle_depth + 36 >= profile["context"]:
                        raise RuntimeError("Needle prompt would exceed the profile's context budget")
                    monitor.phase = "needle"
                    for fraction in args.positions:
                        result = probe_needle(base, args.needle_depth, corpus, fraction)
                        write_json(output / f"needle-{fraction:.2f}.json", result)
                        print(json.dumps(result), flush=True)
            if args.action == "serve" or args.serve_after:
                monitor.phase = "serving"
                print("Listening for OpenWork and OpenCode requests", flush=True)
                while child.poll() is None:
                    time.sleep(0.75)
                monitor.assert_healthy(verify_pid=True)
                raise RuntimeError(f"llama-server stopped with code {child.returncode}")
    except (RuntimeError, OSError) as exception:
        write_json(output / "error.json", {"error": str(exception)})
        print(str(exception), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
