# Verification evidence

This report transcribes results from the Windows test host. The full prompt captures, process traces and logs stay in local run storage.

## Package fingerprints

The shipping dependency lock lists the GGUF revision, SHA-256 values, current binary assets and release commits. The screen also used `Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf`, SHA-256 `c70ce391c1a6bb464837e52c5c5648292cb48b7ab38fb01b2238ed0676b97cb8`. Its second shard matched the IQ4_XS embedding shard byte for byte. The isolated comparison additionally downloaded `opencode-windows-x64.zip` for OpenCode 2.4.5, SHA-256 `81c16317fe4edc8cdc550219b059cf57baa585bbf63c0233700add9eefe04c20`. The app-matched tests ran OpenCode 2.4.3. [Dependency lock](../upstream-lock.json)

## CUDA policy and residency

| Check | Result |
| --- | --- |
| Application policy before elevation | Absent |
| Independent NVAPI read after approval | Application `llama-server.exe`, DWORD `2`, `verified_no_sysmem: true` |
| Empty CUDA context | 77,594,624 process shared bytes |
| Explicit 64 MiB device allocation | Dedicated use increased by 64 MiB, shared use stayed at 77,594,624 bytes |
| llama-server 4K startup control | 79,691,776 process shared bytes |
| Strict 512,000-token needle and append | Peak dedicated 28,751 MiB, peak process shared 79,691,776 bytes, zero observed excess over the control |

## Inference and tool requests

| Test | Result | Details |
| --- | --- | --- |
| 512,000-token needle, 50% position, unrestricted output | Recall pass, strict format fail | First line contained `FG-08AEE16D78FE`, followed by an unrelated footer |
| 512,000-token needle, 50% position, newline stop | Pass | Expected and actual `FG-08AEE16D78FE`, cold prefill 119,873 ms |
| Append after strict 512K needle | Pass | Exact code repeated. 511,996 reused tokens, 28 fresh tokens, prefill 177 ms |
| 32K append | Pass | 32,764 reused tokens and 13 fresh tokens |
| 32K early rewrite | Cache miss as expected | Zero reused tokens and 32,786 fresh tokens |
| OpenAI tool round trip | Pass | `read_fixture({"key":"cobalt"})` → `37` → `double_number({"value":37})` → `74`. Cached tokens per request were 0, 300 and 341. |
| OpenWork V2 desktop read | Pass | Selected local Qwen4 and returned `read-ok-local-qwen-cobalt-3741` from the checked-in test fixture |

## Compaction replay after engine restart

The 20 source blocks contain 108,767 Qwen tokens. Twelve blocks retained after both compactions contain 65,406 body tokens. Replay includes recent assistant messages and the original read tool exchange in addition to those block bodies.

| Request | Source blocks | Duplicate blocks | Pinned facts in prompt | Original tool result present | Total prompt tokens | Cached tokens |
| --- | ---: | ---: | ---: | --- | ---: | ---: |
| Initial read | 20 | 0 | 5 | No | 116,787 | 0 |
| Tool result turn | 20 | 0 | 5 | Yes | 116,930 | 116,851 |
| First summary | 20 | 0 | 5 | Yes | 117,600 | 116,949 |
| First compacted replay | 12 | 0 | 5 | Yes | 74,089 | 7,519 |
| Second summary, after OpenCode restart | 12 | 0 | 5 | Yes | 74,934 | 74,165 |
| Second compacted replay | 12 | 0 | 5 | Yes | 74,238 | 7,519 |

The model answered all seven scored values after both compactions. The original 20 blocks remained in the 538,942-byte session export. The fixture proves replay, restart and export behavior at its tested size.

## Windows lifecycle

| Command | Result |
| --- | --- |
| `start-app.bat -SkipUpdate` | Passed. Isolated Python installed, GGUF hashes verified, the stable model alias became ready, and the selected workspace launched in OpenWork with OpenCode V2 2.4.3. |
| `restart-app.bat -SkipUpdate` | Passed. Both original process trees exited. Port 8080 closed before restart. Dedicated use was 28,562 MiB while active and 3,672 MiB after stopping the first instance. The replacement stack passed its health checks. |
| `terminate-app.bat` | Passed. Both managed jobs were empty and port 8080 closed. Dedicated use fell from 28,433 MiB active to 3,536 MiB at shutdown, with a 3,672 MiB pre-launch baseline. |
| `start-app.bat` with updates enabled | Passed. Observed llama.cpp `master` at `2ed8d0971bdc7b488dd58d21fd6ce1a0dc2b5737`, downloaded and verified the b13024 Windows asset, then passed inference and OpenWork health checks. OpenWork remained on its signed 0.18.76 release. Subsequent shutdown measured 3,437 MiB before startup and 3,454 MiB after cleanup. |
| Fresh local clone in a path with spaces | Passed. Started from the parent working directory, created a separate virtual environment, verified the staged model shards, opened the clone's OpenWork workspace and served `qwen4-35b-a3b`. Shutdown released port 8080 and measured 3,450 MiB before startup and 3,454 MiB after cleanup. The clone's Git status was clean. |

The portability smoke test staged verified publisher packages and weights locally. The optional source-build route is outside this verification matrix.

## LAN web access

On OpenWork 0.18.76 with its managed OpenCode V2 2.4.3 process, the authenticated native web UI loaded through HTTPS on the PC's Private IPv4 in mobile-sized Chromium. The root page and session API returned HTTP 401 without credentials. Wrong credentials also returned 401, while a cross-origin request returned 403. Valid credentials loaded the UI and the managed config.

A browser-created chat returned `WEB-LAN-OK` and appeared in OpenWork Desktop. A follow-up sent from Desktop returned `DESKTOP-LAN-OK` and appeared at the same browser session URL. After restart, the browser loaded both turns from that session. A compaction requested through the LAN endpoint completed and wrote the Desktop follow-up to the continuity plugin's storage in the managed engine database.

The firewall rule was verified in the effective store with its Private profile, selected interface, IPv4 and subnet, application and TCP port scope. The listeners were bound to the LAN IPv4 on 8443 and to `127.0.0.1` on 8080. Restart and terminate recorded release of both ports and empty managed jobs. At the terminate check, dedicated use fell from 29,316 MiB while serving to 4,282 MiB, against a 4,029 MiB pre-launch baseline. The physical iPhone trust and Home Screen steps remain device-side verification.
