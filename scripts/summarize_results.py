"""Render the recorded hardware benchmark runs into a Markdown comparison table."""

import csv
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "benchmarks/runs"
OUTPUT = ROOT / "benchmarks/RESULTS.md"


def rows(path):
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def show(value, places=0):
    return f"{value:,.{places}f}" if value is not None else "—"


def show_gib(value):
    return show(value / (1024 ** 3), 2) if value is not None else "—"


def show_spill(value):
    return "—" if value is None else ("Yes" if value else "No")


def main():
    lines = [
        "# Measured inference runs", "",
        "Rates come from `llama-server` per-request timing. Dedicated VRAM is total framebuffer use from `nvidia-smi`. "
        "RAM columns report host-wide physical use and the server’s private commit. All memory peaks are sampled.", "",
        "| Profile and run | Context | Prompt | Prefill tok/s | Decode tok/s | Dedicated MiB | "
        "System RAM GiB | Server private GiB | Spill above control | MTP accepted | Result |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- |",
    ]
    for run in sorted(RUNS.iterdir()):
        launch = run / "launch.json"
        if not launch.is_file():
            continue
        config = json.loads(launch.read_text(encoding="utf-8"))
        name = run.name.split("Z-", 1)[1]
        label = f"`{name}` ({run.name.split('Z-', 1)[0]}Z)"
        depth = show(config["profile"]["context"])
        performance = rows(run / "performance.jsonl")
        for row in performance:
            ticks = row.get("timings", {})
            drafts = f"{ticks['draft_n_accepted']}/{ticks['draft_n']}" if ticks.get("draft_n") else "—"
            lines.append("| " + " | ".join([
                label, depth, show(row["requested_prompt_tokens"]), show(ticks.get("prompt_per_second"), 1),
                show(ticks.get("predicted_per_second"), 1), show(row.get("peak_nvsmi_used_mib")),
                show_gib(row.get("peak_system_used_bytes")), show_gib(row.get("peak_server_private_bytes")),
                show_spill(row.get("shared_spill")), drafts, row["status"],
            ]) + " |")
        error_file = run / "error.json"
        if (performance or (run / "cache.json").exists()) and not error_file.exists():
            continue
        sample_file = run / "memory.csv"
        if not sample_file.exists():
            continue
        with sample_file.open(newline="", encoding="utf-8") as file:
            samples = list(csv.DictReader(file))
        if not error_file.exists() and any(sample["phase"] == "serving" for sample in samples):
            continue

        def peak(field):
            return max((int(sample[field]) for sample in samples if sample.get(field)), default=None)

        error = json.loads(error_file.read_text(encoding="utf-8"))["error"] if error_file.exists() else ""
        amount = peak("server_shared_bytes")
        baseline = config.get("compute_shared_bytes", 79_691_776)
        log = (run / "server.log").read_text(encoding="utf-8", errors="replace")
        if "invalid argument:" in log:
            verdict = "CLI argument rejected"
        elif "attributes" in error or (amount is not None and amount > baseline):
            verdict = "shared-memory guard stop"
        elif "headroom" in error or (name == "full-iq4-q8" and not performance):
            verdict = "dedicated-memory headroom stop"
        elif not error and name.startswith("control-"):
            verdict = "startup control"
        elif performance or (run / "cache.json").exists():
            verdict = "server stopped after recorded requests"
        else:
            verdict = "startup stopped"
        lines.append("| " + " | ".join([
            label, depth, "—", "—", "—", show(peak("nvsmi_used_mib")), show_gib(peak("system_used_bytes")),
            show_gib(peak("server_private_bytes")), show_spill(None if amount is None else amount > baseline),
            "—", verdict,
        ]) + " |")
    lines += ["", "Local run bundles contain launch arguments and Windows memory traces under `benchmarks/runs/`. "
             "[Portable verification evidence](EVIDENCE.md) includes the API and compaction verdicts.", ""]
    OUTPUT.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
