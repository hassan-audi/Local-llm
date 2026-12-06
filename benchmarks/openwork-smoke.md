# OpenWork desktop smoke test

The `Local-LLM` workspace selected Qwen4 35B-A3B under Local Qwen4. The desktop used OpenCode V2 2.4.3 with V2 chat routing enabled.

The submitted task asked OpenWork to use its read tool on `benchmarks/openwork-fixture.txt` and return the value on the `Required output` line. OpenWork displayed `read-ok-local-qwen-cobalt-3741`, matching the file.

## LAN HTTP smoke test

The `-LanHttp` restart released ports 8080 and 8443 and returned dedicated VRAM to its pre-start baseline range before relaunching. The new listener accepted authenticated requests on the private IPv4 and `.local` hostname. Requests without valid credentials returned 401, and foreign hosts and cross-origin requests returned 403. The effective Private firewall rule passed its scope check, and port 8080 listened on loopback only.

A mobile-sized Chromium session loaded the `.local` URL in a regular HTTP context, created a chat, and received `LAN-HTTP-OK` from Qwen4. The same session ID appeared in the managed OpenCode V2 2.4.3 API used by OpenWork Desktop. This run used a local hostname mapping in Chromium. It did not test iPhone DNS resolution, Safari, or Home Screen installation.
