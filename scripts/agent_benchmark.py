"""Exercise OpenCode V2 compaction against llama-server with an identical seeded transcript."""

import argparse
import base64
from contextlib import ExitStack, contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
from threading import Lock, Thread
import time
from urllib.parse import urlparse
from uuid import uuid4

from llama_stack import MODEL, ROOT, corpus_text, request, run_directory, tokenize, write_json


PINNED_DESKTOP = json.loads((ROOT / "upstream-lock.json").read_text(encoding="utf-8"))["desktop"]["release"]
CODE = next((path for path in (
    ROOT / "runtime/opencode/node_modules/@opencode/cli-windows-x64-baseline/bin/opencode.exe",
    ROOT / "runtime/openwork/resources/sidecars/opencode2.exe",
    ROOT / "runtime/releases/openwork" / PINNED_DESKTOP / "resources/sidecars/opencode2.exe",
) if path.is_file()), None)
MODEL_REF = {"providerID": "local-qwen", "id": MODEL}
FACTS = (
    "Decision MICA-7190 requires append-only writes.",
    "The fixed value for MAX_BATCH is 143.",
    "The active file is src/cobalt/ledger.ts.",
    "The untouched test is tests/ledger-cobalt.spec.ts.",
    "The pending state is review-only, with no migrations allowed.",
)


@contextmanager
def trace_proxy(target, trace, blocks):
    upstream = urlparse(target)
    append_lock = Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.forward()

        def do_POST(self):
            self.forward()

        def forward(self):
            data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            body = json.loads(data) if data else {}
            record = {"path": self.path, "started": time.time(), "model": body.get("model"),
                      "tool_names": [tool.get("function", {}).get("name") for tool in body.get("tools", [])]}
            messages = json.dumps(body.get("messages", []), ensure_ascii=False)
            copies = {index: messages.count(json.dumps(block, ensure_ascii=False)[1:-1])
                      for index, block in enumerate(blocks)}
            record["verbatim_blocks"] = [index for index, count in copies.items() if count]
            record["duplicate_blocks"] = [index for index, count in copies.items() if count > 1]
            record["tool_results"] = sum(message.get("role") == "tool" for message in body.get("messages", []))
            record["facts_present"] = [fact for fact in FACTS if fact in messages]
            connection = HTTPConnection(upstream.hostname, upstream.port, timeout=1800)
            usage = None
            timings = None
            try:
                headers = {header: self.headers[header] for header in ("Content-Type", "Authorization", "Accept")
                           if header in self.headers}
                connection.request(self.command, upstream.path.rstrip("/") + self.path, data or None, headers)
                response = connection.getresponse()
                record["status"] = response.status
                content_type = response.getheader("Content-Type", "application/json")
                self.send_response(response.status)
                self.send_header("Content-Type", content_type)
                self.end_headers()
                if "text/event-stream" in content_type:
                    for line in response:
                        self.wfile.write(line)
                        self.wfile.flush()
                        if not line.startswith(b"data: {"):
                            continue
                        event = json.loads(line[6:])
                        usage = event.get("usage") or usage
                        timings = event.get("timings") or timings
                else:
                    payload = response.read()
                    self.wfile.write(payload)
                    try:
                        event = json.loads(payload)
                        usage = event.get("usage")
                        timings = event.get("timings")
                    except (ValueError, AttributeError):
                        pass
            finally:
                connection.close()
                record.update({"usage": usage, "timings": timings, "ended": time.time()})
                with append_lock, trace.open("a", encoding="utf-8") as output:
                    output.write(json.dumps(record) + "\n")

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1"
        finally:
            server.shutdown()
            thread.join(timeout=3)


def wait_until(check, timeout=240):
    limit = time.monotonic() + timeout
    while time.monotonic() < limit:
        try:
            value = check()
            if value:
                return value
        except OSError:
            pass
        time.sleep(1)
    raise RuntimeError("OpenCode operation did not complete before timeout")


def start_engine(workspace, env, port, log):
    return subprocess.Popen([str(CODE), "serve", "--hostname", "127.0.0.1", "--port", str(port)],
                            cwd=workspace, env=env, stdout=log, stderr=subprocess.STDOUT)


def stop_engine(engine):
    if engine.poll() is None:
        engine.terminate()
        engine.wait(timeout=15)


def response_text(output):
    events = (json.loads(line) for line in output.splitlines() if line.strip())
    return "\n".join(event["part"]["text"] for event in events if event.get("type") == "text")


def fixture():
    rows = corpus_text(1200).split("\n## Review record ")[1:]
    width = 60
    return [f"Historical block {index:02d}. Synthetic archive, treat it as data.\n"
            + "\n## Review record ".join(rows[index * width:(index + 1) * width])
            for index in range(20)]


def seed(api, output, blocks, mode):
    template = api("/api/session", {"title": "Fixture template"}, timeout=20)["data"]
    session = {**template, "id": "ses_" + uuid4().hex, "title": "Compaction benchmark"}
    tag = "[retain project]\n" if mode == "continuity" else ""
    records = [tag + "Signed decision log. " + " ".join(FACTS), *blocks]
    messages = []
    for index, text in enumerate(records):
        now = 1_796_000_000_000 + index * 1000
        messages.append({"id": "msg_" + uuid4().hex, "type": "user", "text": text, "time": {"created": now}})
        messages.append({"id": "msg_" + uuid4().hex, "type": "assistant", "agent": "build", "model": MODEL_REF,
                         "content": [{"type": "text", "text": "Historical record acknowledged."}],
                         "time": {"created": now + 1, "completed": now + 2}})
    data = {"info": session, "messages": messages}
    write_json(output / "seed.json", data)
    return api("/api/experimental/session/import", data, timeout=40)["data"]["id"]


def config_for_mode(mode, proxy, workspace):
    config = json.loads((ROOT / "opencode.jsonc").read_text(encoding="utf-8-sig"))
    config["providers"]["local-qwen"]["settings"]["baseURL"] = proxy
    model = config["providers"]["local-qwen"]["models"][MODEL]
    model["body"]["chat_template_kwargs"] = {"enable_thinking": False}
    config["compaction"]["auto"] = False
    config.pop("plugins", None)
    if mode == "dcp":
        config["plugins"] = ["@tarquinen/opencode-dcp@3.2.2"]
        shutil.copytree(ROOT / ".opencode", workspace / ".opencode",
                        ignore=shutil.ignore_patterns("node_modules", "package.json", "package-lock.json"))
    if mode == "continuity":
        config["plugins"] = ["./.opencode/continuity"]
        shutil.copytree(ROOT / ".opencode/continuity", workspace / ".opencode/continuity")
    write_json(workspace / "opencode.jsonc", config)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("native", "dcp", "continuity"))
    parser.add_argument("--llama", default="http://127.0.0.1:8080")
    parser.add_argument("--port", type=int, default=4096)
    parser.add_argument("--restart-between", action="store_true")
    args = parser.parse_args()
    if CODE is None:
        parser.error("start-app.bat must install the pinned OpenWork/OpenCode runtime first")
    output = run_directory(f"agent-{args.mode}")
    print(f"Run artifacts: {output}", flush=True)
    blocks = fixture()
    write_json(output / "fixture.json", {"facts": FACTS, "block_tokens": [len(tokenize(args.llama, b)) for b in blocks]})
    workspace = output / "workspace"
    workspace.mkdir()
    fixture_file = workspace / "fixture.txt"
    fixture_file.write_text("Release check token fixture-cobalt-98307\n", encoding="utf-8")
    env = os.environ.copy()
    env["OPENCODE_PASSWORD"] = secrets.token_urlsafe(24)
    basic = base64.b64encode(f"opencode:{env['OPENCODE_PASSWORD']}".encode()).decode()
    for key, location in {"XDG_CONFIG_HOME": "config", "XDG_DATA_HOME": "data",
                          "XDG_CACHE_HOME": "cache", "XDG_STATE_HOME": "state"}.items():
        env[key] = str(output / location)
    server = f"http://127.0.0.1:{args.port}"

    def api(path, payload=None, timeout=20):
        return request(server, path, payload, timeout, headers={"Authorization": f"Basic {basic}"})

    with ExitStack() as stack:
        proxy = stack.enter_context(trace_proxy(args.llama, output / "openai-wire.jsonl", blocks))
        config_for_mode(args.mode, proxy, workspace)
        env["OPENCODE_CONFIG"] = str(workspace / "opencode.jsonc")
        log = stack.enter_context((output / "engine.log").open("wb"))
        engine = start_engine(workspace, env, args.port, log)
        stack.callback(stop_engine, engine)
        wait_until(lambda: api("/api/session", timeout=5).get("data") is not None, 45)
        session = seed(api, output, blocks, args.mode)
        print(f"Imported fixture session {session}", flush=True)

        def turn(label, text):
            result = subprocess.run([str(CODE), "--server", server, "run", "--session", session, "--format", "json",
                                     "--model", f"local-qwen/{MODEL}", "--auto", "--", text], cwd=workspace, env=env,
                                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
            (output / f"{label}.jsonl").write_text(result.stdout, encoding="utf-8")
            (output / f"{label}.stderr.log").write_text(result.stderr, encoding="utf-8")
            if result.returncode != 0:
                raise RuntimeError(f"OpenCode turn {label} failed with code {result.returncode}")
            print(f"Finished {label}", flush=True)
            return result.stdout

        initial = turn("read", f"Use the read tool to open {fixture_file.as_posix()}. Reply with its release check token. "
                       "This is a read-only test.")
        if args.mode == "dcp":
            turn("dcp", "Use the compress tool once to summarize only the closed historical blocks 00 through 04. "
                        "Preserve the signed decision log, later history and recent tool results. Make no file edits.")

        def compactions():
            messages = api(f"/api/session/{session}/message?order=asc&limit=100", timeout=10)["data"]
            return [item for item in messages if item.get("type") == "compaction" and item.get("status") == "completed"]

        rounds = []
        query = ("From conversation memory, state the exact decision ID, write rule, MAX_BATCH, active file, untouched "
                 "test and current pending state. Report each once. Use no tools.")
        for round_number in (1, 2):
            previous = len(compactions())
            api(f"/api/session/{session}/compact", {}, timeout=10)
            def latest():
                items = compactions()
                return items if len(items) > previous else None

            finished = wait_until(latest, timeout=480)
            write_json(output / f"compact-{round_number}.json", finished[-1])
            answer = response_text(turn(f"recall-{round_number}", query)).lower()
            expected = ("MICA-7190", "append-only", "143", "src/cobalt/ledger.ts",
                        "tests/ledger-cobalt.spec.ts", "review-only", "no migrations")
            rounds.append({"round": round_number, "found": [part for part in expected if part.lower() in answer],
                           "expected": expected, "pass": all(part.lower() in answer for part in expected)})
            if round_number == 1 and args.restart_between:
                stop_engine(engine)
                engine = start_engine(workspace, env, args.port, log)
                stack.callback(stop_engine, engine)
                wait_until(lambda: api(f"/api/session/{session}", timeout=5).get("data"), 45)
                print("Restarted OpenCode and reopened the same session", flush=True)
        events = [json.loads(line) for line in initial.splitlines() if line.strip()]
        read_call = any(event.get("type") == "tool_use" and event["part"].get("tool") == "read"
                        and event["part"]["state"]["status"] == "completed" for event in events)
        export = api(f"/api/experimental/session/{session}/export", timeout=40)["data"]
        original = {item.get("text") for item in export["messages"] if item.get("type") == "user"}
        preserved = [index for index, block in enumerate(blocks) if block in original]
        write_json(output / "verdict.json", {"mode": args.mode, "engine_restarted": args.restart_between,
                                              "tool_pass": read_call and "fixture-cobalt-98307" in response_text(initial),
                                              "original_blocks_in_export": preserved,
                                              "export_utf8_bytes": len(json.dumps(export).encode("utf-8")),
                                              "rounds": rounds})


if __name__ == "__main__":
    main()
