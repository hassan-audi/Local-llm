# Measured inference runs

Rates come from `llama-server` per-request timing. Dedicated VRAM is total framebuffer use from `nvidia-smi`. RAM columns report host-wide physical use and the server’s private commit. All memory peaks are sampled.

| Profile and run | Context | Prompt | Prefill tok/s | Decode tok/s | Dedicated MiB | System RAM GiB | Server private GiB | Spill above control | MTP accepted | Result |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- |
| `daily-iq4-q8` (20261206T013546852574Z) | 262,144 | — | — | — | 3,808 | 40.05 | 0.93 | No | — | startup stopped |
| `daily-iq4-q8` (20261206T013708156980Z) | 262,144 | — | — | — | 27,069 | 58.08 | 24.58 | No | — | startup stopped |
| `control-iq4-q8` (20261206T013752174942Z) | 4,096 | — | — | — | 22,815 | 58.10 | 20.53 | No | — | startup control |
| `daily-iq4-q8` (20261206T013813634797Z) | 262,144 | 32,768 | 5,452.6 | 98.7 | 27,213 | 59.45 | 25.28 | No | — | pass |
| `daily-iq4-q8` (20261206T013813634797Z) | 262,144 | 131,072 | 5,371.5 | 78.9 | 27,498 | 60.81 | 25.30 | No | — | pass |
| `full-iq4-q8` (20261206T014005846874Z) | 524,288 | — | — | — | 31,649 | 60.06 | 29.18 | No | — | dedicated-memory headroom stop |
| `full-iq4-q4` (20261206T014040419557Z) | 524,288 | 32,768 | 6,002.3 | 114.9 | 28,619 | 60.69 | 26.55 | No | — | pass |
| `full-iq4-q4` (20261206T014040419557Z) | 524,288 | 131,072 | 5,878.2 | 84.8 | 28,619 | 60.69 | 26.57 | No | — | pass |
| `full-iq4-q4` (20261206T014040419557Z) | 524,288 | 262,144 | 5,212.2 | 62.0 | 28,619 | 60.76 | 26.60 | No | — | pass |
| `full-iq4-q4` (20261206T014040419557Z) | 524,288 | 512,000 | 4,301.6 | 42.1 | 28,640 | 60.78 | 26.67 | No | — | pass |
| `full-iq4-q4` (20261206T014429196836Z) | 524,288 | — | — | — | 28,865 | 63.34 | 27.70 | No | — | server stopped after recorded requests |
| `daily-xl-f16` (20261206T015215437992Z) | 262,144 | — | — | — | 31,477 | 64.99 | 29.61 | Yes | — | shared-memory guard stop |
| `daily-xl-q8-264k` (20261206T015234064706Z) | 270,336 | 32,768 | 5,858.6 | 112.5 | 30,927 | 65.56 | 29.39 | No | — | pass |
| `daily-iq4-q8-264k-mtp1` (20261206T015304218356Z) | 270,336 | 32,768 | 5,110.1 | 115.5 | 29,052 | 62.11 | 28.36 | No | 63/63 | pass |
| `daily-iq4-q8-264k-mtp3` (20261206T015331263979Z) | 270,336 | 32,768 | 5,185.8 | 146.5 | 29,054 | 62.02 | 28.37 | No | 88/117 | pass |
| `full-iq4-q4-mtp1` (20261206T015358154927Z) | 524,288 | 32,768 | 5,138.4 | 110.3 | 31,165 | 62.31 | 30.53 | No | 63/63 | pass |
| `full-iq4-q4-mtp3` (20261206T015425269843Z) | 524,288 | 32,768 | 5,158.5 | 131.4 | 31,167 | 62.04 | 30.54 | No | 87/117 | pass |
| `full-iq4-q4-mtp3-copy` (20261206T015452195494Z) | 524,288 | — | — | — | — | — | — | — | — | CLI argument rejected |
| `full-iq4-q8k-q4v` (20261206T015455445057Z) | 524,288 | — | — | — | — | — | — | — | — | CLI argument rejected |
| `full-iq4-q8-cpu4` (20261206T015458699733Z) | 524,288 | — | — | — | — | — | — | — | — | CLI argument rejected |
| `full-xl-q8-cpu4` (20261206T015501959306Z) | 524,288 | — | — | — | — | — | — | — | — | CLI argument rejected |
| `daily-iq4-q8-264k-mtp3` (20261206T015601794700Z) | 270,336 | 32,768 | 5,182.1 | 150.6 | 29,129 | 62.05 | 28.36 | No | 88/117 | pass |
| `daily-iq4-q8-264k-mtp3` (20261206T015601794700Z) | 270,336 | 131,072 | 4,924.8 | 115.2 | 29,133 | 62.08 | 28.41 | No | 89/113 | pass |
| `daily-iq4-q8-264k-mtp3` (20261206T015601794700Z) | 270,336 | 262,144 | 4,175.4 | 79.4 | 29,141 | 62.20 | 28.49 | No | 84/126 | pass |
| `daily-iq4-q8-264k-mtp3` (20261206T015601794700Z) | 270,336 | 512,000 | — | — | — | — | — | — | — | outside context budget |
| `full-iq4-q4-mtp3-copy` (20261206T015800988245Z) | 524,288 | 32,768 | 5,351.1 | 118.3 | 31,167 | 54.18 | 41.56 | No | 87/117 | pass |
| `full-iq4-q8k-q4v` (20261206T015831308168Z) | 524,288 | 32,768 | 6,028.4 | 99.7 | 29,947 | 61.20 | 28.42 | No | — | pass |
| `full-iq4-q8-cpu4` (20261206T015856793254Z) | 524,288 | 32,768 | 1,831.2 | 83.9 | 29,617 | 61.08 | 28.11 | No | — | pass |
| `full-xl-q8-cpu4` (20261206T015934149896Z) | 524,288 | — | — | — | 31,680 | 64.86 | 31.16 | Yes | — | shared-memory guard stop |
| `full-xl-q4-cpu6` (20261206T015952208667Z) | 524,288 | 32,768 | 1,288.1 | 72.4 | 28,305 | 65.88 | 27.89 | No | — | pass |
| `full-iq4-q4-mtp3` (20261206T020041716812Z) | 524,288 | 512,000 | 3,280.8 | 60.3 | 30,160 | 63.58 | 30.79 | No | 89/111 | pass |
| `full-iq4-q4` (20261206T064113030570Z) | 524,288 | — | — | — | 28,539 | 60.84 | 26.69 | No | — | server stopped after recorded requests |
| `full-iq4-q4` (20261206T064144094361Z) | 524,288 | — | — | — | 28,751 | 62.71 | 27.62 | No | — | server stopped after recorded requests |

Local run bundles contain launch arguments and Windows memory traces under `benchmarks/runs/`. [Portable verification evidence](EVIDENCE.md) includes the API and compaction verdicts.
