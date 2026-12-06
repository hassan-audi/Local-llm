# Qwen4 35B-A3B on RTX 5090

## Host and artifacts

The tests ran December 5–6, 2026 on Windows 11 Pro build 26300, an AMD Ryzen 9 9950X3D, 128 GiB system RAM, and an RTX 5090 in WDDM mode. `nvidia-smi` reported 32,607 MiB of framebuffer and driver 621.40 with CUDA 13.5 support. Other desktop processes used about 3 GiB of dedicated VRAM before inference. No existing Qwen4 GGUF, OpenWork install, or standalone OpenCode executable appeared in the inspected locations.

| Component | Version or revision | Windows artifact |
| --- | --- | --- |
| llama.cpp | b13023 / `7258196bf3df9cd7d78e8a00111f5412cf8c55da`, December 5 | `llama-b13023-bin-win-cuda-13.5-x64.zip` and `cudart-llama-bin-win-cuda-13.5-x64.zip` |
| Unsloth Qwen4 | `85a51187d937d87d799be9a10fa30732ee31432c` | `Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf` and `Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf`, each with its `-00002-of-00002.gguf` shard |
| OpenWork Desktop | 0.18.76 / `1e0766fe7af2fe5cdb7743b9f0e241a1fdf4ad9b` | `openwork-win-x64-0.18.76.exe`, SHA-256 verified and Authenticode signed by Different Ai Inc |
| OpenCode V2 | 2.4.3 / `4e517ca4987fd57daffef1b47dd16c31c165b114` | Bundled `opencode2.exe` and isolated test package `@opencode/cli-windows-x64-baseline@2.4.3` |
| OpenCode V2 candidate | 2.4.5 / `891bb1ba27226896e237752663fa4d9e5067ed1d` | `opencode-windows-x64.zip` and `@opencode/cli-windows-x64@2.4.5`. The desktop-matched experiment used 2.4.3. |
| DCP | 3.2.2 / `4ceee97d8ad7dc1b776f13128a9e9a5fdd8d0d0a` | `@tarquinen/opencode-dcp@3.2.2` |
| Sleev | 1.8.18 | `sleev@1.8.18`, `sleev-windows-x64@1.8.18` |

The IQ4_XS first shard is 20,516,282,464 bytes. The Q4_K_XL first shard is 24,719,106,144 bytes. Both use the same 11,520,258,240-byte embedding shard. The IQ4_XS filename for that shard is a hard link to the Q4_K_XL filename and both matched the upstream SHA-256. Exact hashes are in the [dependency lock](upstream-lock.json) and [verification evidence](benchmarks/EVIDENCE.md#package-fingerprints). [llama.cpp release](https://github.com/ggml-org/llama.cpp/releases/tag/b13023) · [Unsloth model revision](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/tree/85a51187d937d87d799be9a10fa30732ee31432c) · [OpenWork release](https://github.com/different-ai/openwork/releases/tag/v0.18.76) · [OpenCode release](https://github.com/anomalyco/opencode/releases/tag/v2.4.3)

## Windows memory guard

NVAPI initially found no explicit policy. Screening runs logged driver-controlled fallback and required at least 768 MiB of free dedicated VRAM. The authorized elevated run on December 6 saved and independently read back application-profile value `2`, the **Prefer No Sysmem Fallback** setting, for `llama-server.exe`. The default PowerShell launcher requires this read-back before loading the model. [NVIDIA fallback setting](https://nvidia.custhelp.com/app/answers/detail/a_id/5490)

Each run recorded dedicated framebuffer use from `nvidia-smi`, WDDM adapter and `llama-server.exe` PID counters, and Windows process and system memory. `nvidia-smi` exposes framebuffer use under WDDM. WDDM provides the shared and nonlocal accounting. The control measured zero shared bytes before creating a CUDA context and 77,594,624 bytes after initialization. An explicit 64 MiB `cuMemAlloc` raised dedicated use by 64 MiB while shared use stayed unchanged. The small-context llama-server control established a 79,691,776-byte compute-context allowance while the GPU still had several GiB free. The guard aborts for any sample above that allowance and records the raw counts alongside the spill verdict.

## Inference architecture

The profiles run one `llama-server` process, one slot and a stable `qwen4-35b-a3b` alias on `127.0.0.1:8080/v1`. The app advertises 524,288 context tokens with a separate 8,192-token output budget. The launcher synchronizes the input limit to context minus output. The CUDA backend, context size, KV precision, physical and logical batch sizes, CPU placement and MTP flags are specified in the launch record. [Profile definitions](profiles.json) · [Launch and benchmark harness](scripts/llama_stack.py)

The Unsloth embedding tensor `per_layer_token_embd` is assigned to the CPU. This deliberate allocation keeps expert weights on CUDA in the all-GPU expert profiles. CPU-expert candidates additionally set `--n-cpu-moe`. CUDA unified memory, CUDA host pinning, and automatic llama.cpp fit are disabled in the harness. Flash Attention, the GGUF Jinja template and active-slot prompt caching are enabled. Context shift and positional cache shifting are disabled. [Unsloth embedding placement](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/blob/85a51187d937d87d799be9a10fa30732ee31432c/engram/README.md) · [Pinned llama-server flags](https://github.com/ggml-org/llama.cpp/blob/b13023/tools/server/README.md)

## Inference measurements

Cold requests used exact tokenizer IDs, fixed seed and temperature, and 128 generated tokens with EOS ignored. Prefill and decode are llama-server timings. Memory columns are sampled peaks during each request, and system RAM is host-wide physical memory in use. The raw per-run CSV also records the server’s working set and private commit separately.

| Profile | Prompt tokens | Prefill tok/s | Decode tok/s | Dedicated MiB | System RAM GiB | Shared spill observed |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Daily IQ4_XS, Q8 KV, MTP off | 32,768 | 5,452.6 | 98.7 | 27,213 | 59.45 | No |
| Daily IQ4_XS, Q8 KV, MTP off | 131,072 | 5,371.5 | 78.9 | 27,498 | 60.81 | No |
| Full IQ4_XS, Q4 KV, MTP off | 32,768 | 6,002.3 | 114.9 | 28,619 | 60.70 | No |
| Full IQ4_XS, Q4 KV, MTP off | 131,072 | 5,878.2 | 84.8 | 28,619 | 60.70 | No |
| Full IQ4_XS, Q4 KV, MTP off | 262,144 | 5,212.2 | 62.0 | 28,619 | 60.76 | No |
| Full IQ4_XS, Q4 KV, MTP off | 512,000 | 4,301.6 | 42.1 | 28,640 | 60.78 | No |
| Full IQ4_XS, Q8 KV, MTP off | Startup | — | — | 31,649 | 60.06 | No, headroom stop |

The 512,000-token cold request took 119.03 seconds to prefill and 3.02 seconds to decode. The Q8 KV attempt at the full context left 539 MiB free, which triggered the 768 MiB screening threshold. The Q4 KV full run kept at least 3,548 MiB free across the measured requests.

[All screening and depth runs](benchmarks/RESULTS.md) include the attempted load modes, model quants, cache precision, CPU expert placements and MTP depths. The exact command and memory evidence live next to each row. The standalone Q4_K_XL/F16 attempt hit 480,247,808 process shared bytes and the guard stopped it before accepting a timing row.

### Selected profile settings

| Profile | Weights and cache | Context | MTP | Recorded outcome |
| --- | --- | ---: | ---: | --- |
| Daily | UD-IQ4_XS, Q8_0 K and V | 270,336 | 3 | At 32K it decoded at 146.5 and 150.6 tok/s in two runs. At 128K it decoded at 115.2 tok/s and at 256K at 79.4 tok/s. Peak dedicated VRAM across those depths was 29,141 MiB. |
| Full | UD-IQ4_XS, Q4_0 K and V | 524,288 | 0 | At 512,000 tokens it decoded at 42.1 tok/s and left 3,548 MiB or more of dedicated headroom. |

Daily prioritizes decode on successive coding turns. MTP depth 1 reached 115.5 tok/s at 32K. The larger Q4_K_XL daily quant reached 112.5 tok/s at the same depth and used 30,927 MiB. The two supported profiles keep every MoE expert on CUDA and place the embedding table on the CPU.

At 512,000 tokens, Full with MTP 3 raised decode from 42.1 to 60.3 tok/s. Prefill fell from 4,301.6 to 3,280.8 tok/s, cold request time rose from 122.4 to 158.5 seconds, and the dedicated VRAM peak rose by 1,520 MiB. The Full preset favors cold prefill and VRAM margin. Moving four IQ4_XS expert layers to RAM made Q8 KV feasible at the full allocation but cut 32K prefill to 1,831.2 tok/s. Moving six Q4_K_XL expert layers to RAM with Q4 KV reduced it to 1,288.1 tok/s. The mixed Q8 K and Q4 V candidate reached 6,028.4 tok/s prefill and 99.7 tok/s decode at 32K with a 29,947 MiB peak. [CPU experts and mixed KV in the comparison table](benchmarks/RESULTS.md)

Mapped loading with lazy embedding access is selected on this Windows build using `--load-mode auto --lazy-mode auto`. The full Q4 KV/MTP 3 screen with resident loading (`--load-mode none --lazy-mode off`) reached 118.3 tok/s decode and 41.56 GiB of private server commit at 32K. The corresponding mapped run reached 131.4 tok/s and 30.54 GiB. The old `--mmap` and `--no-mmap` aliases were rejected by b13023. Those attempts were retried with `--load-mode`.

## API probes

The OpenAI tool sequence passed. Qwen called `read_fixture` with `{"key":"cobalt"}`, called `double_number` with `{"value":37}` after seeing the tool result, and returned `74`. The three calls reused 0, 300 and 341 prompt tokens.

The native completion cache probe reused 32,764 tokens after a nine-token append and evaluated 13 fresh tokens. An insertion after token 1,536 produced zero reuse and evaluated all 32,786 tokens again. `timings.cache_n` measures the prefix actually reused. The top-level `tokens_cached` field reports tokens held in the slot at response time.

At 512,000 input tokens with the needle at 50% depth, the first run recovered `FG-08AEE16D78FE` and added an unrelated footer. Exact recall passed and the original output-format criterion failed. The strict rerun used a newline stop and returned the exact code with the CUDA fallback policy verified. The appended follow-up returned the code again, reused 511,996 tokens, and prefilled 28 fresh tokens in 177 ms.

## OpenWork and context management

The desktop `Local-LLM` workspace loaded the project config and listed Qwen4 35B-A3B under Local Qwen4. OpenWork’s saved engine state has V2 enabled with chat routing on, and its bundled `opencode2.exe` reports 2.4.3. The desktop read-tool task returned the exact fixture value. The agent benchmark uses the same V2 version and traces provider requests and cached-token usage on loopback. [Workspace config](opencode.jsonc) · [Agent benchmark](scripts/agent_benchmark.py) · [OpenWork smoke result](benchmarks/openwork-smoke.md)

OpenCode’s native summary compaction is configured with a 65,536-token retention target, a 16,384-token buffer and an 8,192-token output allowance. For the full profile the intended trigger is about 499,712 input tokens. Retention is estimated by OpenCode and rounds to conversation boundaries. Summary compaction changes the old prefix and can require a fresh prefill after the checkpoint is applied. Appended turns between compactions can reuse the stable prefix. Foreground compaction keeps the summary request on the same single inference slot used by the current turn. [OpenCode V2 compaction](https://opencode.ai/docs/compaction/)

DCP 3.2.2 uses model-called range compression and turn-count protection. The experiment kept eight recent turns and protected decision and work-state files by pattern. It exposed `compress` alongside the working read tool. A request to compress blocks 00–04 produced a tool call covering 39 messages, including later blocks. DCP’s summary preserved all seven scored facts after both native compactions. The second native checkpoint sent none of the original filler blocks verbatim. The range override and config remain available for evaluation. [DCP rules](.opencode/dcp.jsonc) · [Range prompt](.opencode/dcp-prompts/overrides/compress-range.md)

Sleev 1.8.18 was inspected through its CLI and documentation. At the user's direction the comparison stopped before guest registration and gateway setup. The documented upstream supports a custom OpenAI-compatible route. The public config documents cache experiments and routing settings. The documentation reviewed did not specify a 64K verbatim tail or an editable compression prompt. [Custom provider routing](https://sleev.ai/docs/config/custom-providers) · [Sleev privacy](https://sleev.ai/privacy)

### Compaction experiment

Each mode started with 20 verbatim fixture blocks totaling 108,767 Qwen tokens, an early decision log and a file-read tool turn. The probe requested two consecutive native compactions and then asked for the exact original decisions and file state. The `continuity` run explicitly marked the same decision log as a user retention record. Tail counts below are the original test-block bodies. The request also includes retained assistant responses, tool exchanges, tool schemas and system text.

| Mode | Exact facts after each compaction | Verbatim body tokens after each compaction | Read tool | Before-compaction cache reuse | First request after checkpoint |
| --- | --- | --- | --- | ---: | ---: |
| Native | 0/7, 0/7 | 54,547, 0 | Pass | 116,933 of 117,525 | 7,515 of 62,772 |
| DCP plus native | 7/7, 7/7 | 54,547, 0 | Pass | 118,466 of 119,063 | 8,413 of 64,490 |
| Continuity initial run | 7/7, 7/7 | 65,406, 65,406 | Pass | 116,954 of 117,605 | 7,519 of 129,045 |
| Continuity with duplicate-tail fix and restart | 7/7, 7/7 | 65,406, 65,406 | Pass | 116,949 of 117,600 | 7,519 of 74,089 |
| Sleev | Live test skipped at the user's direction | — | — | — | — |

The continuity run exposed redundant input from OpenCode’s serialized native `<recent-context>` plus the manually restored turns. The active extension removes that native duplicate from the outgoing checkpoint. It leaves OpenCode’s stored transcript and tool schemas intact, retains the recent turns in local plugin storage and inserts exact user-pinned records beside the checkpoint. The summary request adds instructions for stable decisions, requirements, file paths, symbols, tool results and pending state.

The strict rerun terminated and restarted OpenCode between compactions. Both post-compaction requests carried 12 original body blocks exactly once and included the original read-tool result. The first replay was 74,089 total input tokens, down from 129,045 in the initial test. The next append reused 74,165 of 74,934 tokens. The second replay after restart had 74,238 total input tokens and zero duplicate blocks. Export returned all 20 original blocks in a 538,942-byte transcript. The test covered repeat compaction, restart and export of that fixture.

## Portable stack verification

The pinned b13023 launcher passed start, restart and terminate using separate Windows Jobs for inference and the OpenWork/OpenCode tree. Each job emptied before the next launch. On the final pinned stop, dedicated VRAM dropped from 28,433 MiB while serving to 3,536 MiB, below its 3,672 MiB pre-launch level. Port 8080 closed. The normal update path then staged and health-checked b13024 with the same local model and OpenWork 0.18.76. The b13024 check covered startup and shutdown. The depth benchmarks above use b13023. [Verification evidence](benchmarks/EVIDENCE.md) · [Lifecycle commands](README.md)
