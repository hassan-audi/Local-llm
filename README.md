# Local Qwen4 with OpenWork

This Windows stack runs Qwen4 35B-A3B in llama-server and opens the cloned folder as a local OpenWork workspace. It uses the project [OpenCode V2 config](opencode.jsonc) and the model `local-qwen/qwen4-35b-a3b`.

## Start the stack

```powershell
./start-app.bat
./restart-app.bat
./terminate-app.bat
```

Use Windows x64, a CUDA 13.5-capable NVIDIA driver on a GPU with about 32 GiB of dedicated VRAM, sufficient system RAM and at least 55 GiB of free disk. The benchmarked host used an RTX 5090 and 128 GiB RAM. Initial setup installs pinned Python packages in `runtime/python` and verifies the vendor binaries and about 32 GB of model files. If Python is missing, the launcher uses Windows Package Manager to install Python 3.12. Windows can prompt once for the executable-specific CUDA fallback policy.

Normal start checks the upstream default branches and stages newer published Windows binaries alongside the known-good runtime. Use `start-app.bat -SkipUpdate` to reuse the saved runtime. `start-app.bat -SourceUpdate` follows the llama.cpp default-branch commit and builds it locally with Git, CMake, the CUDA toolkit and Visual Studio C++ Build Tools. A source checkout already under `runtime/upstream/llama.cpp` is tracked by subsequent normal starts. OpenWork updates use the publisher’s signed Windows installer. Failed update candidates fall back through the last healthy runtime and the [pinned baseline](upstream-lock.json).

`Full` reserves 524,288 tokens. `restart-app.bat -Profile Daily` selects the 270,336-token profile with MTP depth 3. Both profiles use `http://127.0.0.1:8080/v1`, with the embeddings on the CPU and all experts on CUDA. The launcher updates model limits in `opencode.jsonc` once the backend is ready. Restart defaults to the known-good runtime and skips update checks. Terminate closes the two owned Windows process trees and checks port 8080 and the dedicated VRAM baseline.

Runtime packages, the managed OpenWork profile, conversation data and shutdown records are under `runtime/`. Inference traces go under `benchmarks/runs/`. The project-level `.gitignore` excludes both locations and the model files. For a foreground backend alone, use `Start-LocalQwen.ps1 -Profile Full`.

## Keep decisions through compaction

OpenCode compacts near the configured input limit. The [continuity extension](.opencode/continuity/index.ts) retains recent whole turns around the 65,536-token target, including paired tool calls and tool results. It restores that tail at the next checkpoint and strips the overlapping native tail from the outgoing request. OpenCode retains the complete original session for export. Continuity state lives in OpenCode’s local plugin storage.

Place critical state in named records when exact recall matters. A later message with the same slot name replaces that record at the next compaction.

```text
[retain release-state]
The worker migration is review-only. Keep MAX_BATCH at 143.
```

An empty record with the same slot removes it at compaction. Automatic summaries cover the rest of the earlier conversation. Large individual turns can make the verbatim window exceed the target because tool exchanges and whole turns are preserved together.

## Evidence

[Benchmark and architecture report](BENCHMARK.md) · [Measured runs](benchmarks/RESULTS.md) · [OpenWork smoke test](benchmarks/openwork-smoke.md)
