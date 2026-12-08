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

Opening `start-app.bat` again reports the running stack. A second launch during startup reports that a lifecycle operation is already in progress. Use `restart-app.bat` to explicitly change the model profile or LAN mode. The launcher prints status in its terminal, then hands off to a background supervisor that runs without a console window.

OpenWork reuses `runtime/stack/openwork-profile` across launches. Cloud sign-in can open your browser. While the stack is running, Windows returns the OpenWork link to that same desktop profile. When the stack stops, the launcher restores the previous Windows handler. If you previously signed in to a separate OpenWork window, sign in once more from the launcher-managed window.

OpenWork Desktop stores its own new-session model preference for each workspace. In the `Local-LLM` workspace, open the model picker, right-click **Qwen4 35B-A3B** under **Local Qwen4**, and choose **Set as workspace default**. This saves the preference across restarts. A session that already has its own model can still use that selection.

## iPhone Safari on your LAN

Choose the LAN mode when you start or restart on Windows. Approve the Windows prompt if needed to add the Private firewall rule.

- **HTTP over trusted home Wi-Fi.** Run `./start-app.bat -LanHttp` or `./restart-app.bat -LanHttp`. Open the printed `http://<PC-name>.local:8443` URL. If your Wi-Fi does not resolve the hostname, use the printed IPv4 URL. HTTP requires no certificate profile. Your password and chats travel unencrypted on the local network.
- **Encrypted HTTPS.** Run `./start-app.bat -Lan` or `./restart-app.bat -Lan`. Transfer only `runtime/lan/install-on-iphone.mobileconfig` to the iPhone using a trusted transfer method. Open the profile and install **Local Qwen LAN** in **Settings › General › VPN & Device Management**. In **Settings › General › About › Certificate Trust Settings**, enable full trust for **Local Qwen LAN**, then open the printed `https://<LAN-IP>:8443` URL. [Apple certificate trust instructions](https://support.apple.com/en-us/102390)

1. Connect your iPhone to Wi-Fi on the same private subnet as the PC. Open the printed URL in Safari and sign in as `opencode` with the password in `runtime/lan/password.txt` on the PC. The existing project and sessions appear on Home. To start a chat in the mobile layout, open **Tabs › New session**.
2. In Safari, tap **Share › Add to Home Screen**, enable **Open as Web App** if shown, then tap **Add**. Enter the same credentials if the Home Screen app prompts again. [Apple Home Screen instructions](https://support.apple.com/en-az/guide/iphone/iphea86e5236/ios)

LAN access is opt-in. A plain restart preserves the selected mode. Use `./restart-app.bat -NoLan` to return to desktop-only mode. `./terminate-app.bat` releases web port 8443 and inference port 8080. The firewall rule is scoped to the selected interface, local IPv4, subnet, Python executable, and **Private** profile. If Windows assigns a different IPv4, restart and use the newly printed URL. The iPhone certificate profile remains valid for that PC.

The LAN proxy serves the bundled OpenCode V2 web UI from the managed loopback process OpenWork Desktop uses. Desktop and Safari share the same live workspace, session store, and continuity hook. The proxy has its own password and keeps the managed service credentials internal. It binds only to the selected Private IPv4. llama-server remains at `127.0.0.1:8080`. [OpenCode web architecture](https://opencode.ai/docs/cli/web)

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
