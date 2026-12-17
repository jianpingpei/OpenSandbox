# Gate 1a on KVM · Failure handling, isolation and stream closure

On 2026-12-15, all 18 scheduled trials passed on one warm-template build. The router blocked access during initialization, failed creates cleaned up automatically, and active command streams ended after envd exit, native deletion or expiry. One read succeeded after a native DELETE acknowledgement.

This run contributes evidence to [OpenSandbox #2839](https://github.com/opensandbox-group/OpenSandbox/issues/2839). Full Gate 1a acceptance remains open. The run did not exercise cold readiness, replica failover, capacity, TLS or pause/connect.

## Build and method

The [shim fork](https://github.com/hpliStartAgain/OpenSandbox/commit/a89203caee32cd42ad519f16e6b0d9482ba85627) ran in single-process `serve` mode with the candidate `02-fix.patch` from [#3661](https://github.com/opensandbox-group/OpenSandbox/issues/3661). A separate [prototype server](https://github.com/jianpingpei/OpenSandbox/commit/48b0ead2a0d2648ba22c877383e95a00c0b3648a) used a warm envd 0.8.0 template without execd on Kind, KVM and Firecracker 1.16.1. The Python E2B SDK was 2.62.1 with retries disabled. Fastlet used the f44561a build, before [fast-sandbox #454](https://github.com/opensandbox-group/fast-sandbox/pull/454). See [versions and digests](versions.json).

Each trial used a new sandbox A. A separate control B ran a command and read back its own file before and after each trial. The first T0 and T1 trials and all failed-create rows in the CSV lack placement metadata. No same-pod claim is made for those trials. A local forwarding proxy intercepted private initialization requests on the test server's ingress path. The client used the regular router for data-plane probes.

## Results

| Trial | Passed | Observation |
| --- | ---: | --- |
| T0 · Normal operation | 3/3 | Commands and short file overwrites succeeded. File reads returned 200 with the correct token and 401 with a foreign, missing or invalid token. Public GET and POST to /init returned 403. |
| T1 · Hold /init | 3/3 | Native state was Running while SDK create was pending. Five valid-token probes per trial returned 503 with zero non-init requests reaching the proxy. Releasing /init let create and subsequent commands and file operations succeed. |
| T2 · Return 500 on /init | 3/3 | The proxy saw one init attempt per trial. SDK create failed, file and command probes returned 503, and the native API reached 404 with the Sandbox CR absent in 1.27–1.46 s of polling. |
| T3 · Terminate envd | 3/3 | The stream ended with an SDK error. File probes returned 503 for 14 s. The guest heartbeat continued and envd stayed absent during 12 s of serial observations. Native state remained Running until explicit cleanup. This establishes loss of service, not token revocation. |
| T4 · Direct native DELETE | 3/3 | Streams ended 131–285 ms after the 204 response. The router eventually rejected reads in every trial. |
| T5 · 60 s TTL | 3/3 | Streams ended 13–20 ms after the reported expiry. Native state reached Terminated and runtime and jail directories disappeared. The CR remained until explicit deletion. |

In T4 round 2, one new read issued after the DELETE response returned 200. The client received that read response at +38.77 ms and observed the first rejection at +252.23 ms. Polling every 200 ms gives samples, not the exact cutoff. The [router contract](https://github.com/hpliStartAgain/OpenSandbox/blob/a89203caee32cd42ad519f16e6b0d9482ba85627/components/e2b-shim/README.md#L144) allows a nominal detection window of up to four seconds for changes made directly through the native API. This run does not isolate the cause of the delay.

## Evidence and exclusions

- [Round summary](rounds.csv) and [110 recorded events](evidence/events.jsonl) include two extra injections and one T3 pilot outside the 18 trials. Match by sandbox ID because the pilot and first formal T3 run share a round number. The pilot used an incorrect serial log path.
- The extra /init 400 trial passed. The extra /metrics 500 trial recorded a router 503 and automatic cleanup, but the test returned `ok=false`. Its zero non-init count expectation conflicts with the metrics request itself. The original supplemental driver was unavailable. The CSV marks this result inconclusive pending a corrected rerun.
- [Router status and timing](evidence/logs/shim.log) and [serial excerpts](evidence/logs/t3-serial-excerpts.txt) omit payloads, credentials and deployment addresses. Process listings and pre-test host output were removed from the event export.
- [Cleanup inventory](cleanup.json) accounts for 28 distinct IDs including 18 scheduled instances, two extra trials, one pilot, one warmup and six controls. The control count follows the six recorded IDs. Direct DELETE is listed separately from failed-create cleanup. The run recorded no leftovers.

## Probe sources

The [scripts](scripts/) are an archive of the main probes. They require a provisioned Linux test cluster, temporary credentials and a dedicated server. The published copy uses formatted sources and requires an explicit `INITPROXY_UPSTREAM` in place of the private ingress address. The proxy listens on loopback ports 18661 and 18664. Only the test server advertised the proxy as its gateway. Native API, adapter and router used loopback ports 18660, 18662 and 18663.

The scripts preserve the original trial logic for audit. In the T3 serial output, `cnt=0 0` comes from both `pgrep -c` and its fallback printing zero when no process matches. Each sample also reports `alive=0`. The T5 verdict specifically requires the retained Terminated state seen on this build. A deployment that immediately deletes expired resources needs a separate expectation.

Use only an isolated test environment. Track allocations independently of the scripts. A failed assertion, missing Kubernetes metadata or interrupted create can stop a driver before it logs an ID or cleans up a sandbox. On interruption, release any held init, inspect the dedicated pool for new IDs and explicitly remove remaining test instances. The cleanup inventory describes this run only.

For a new run, use a fresh run ID in `common.py`, verify the Kind context and node name, and create a private work directory matching `WORK`. Supply the server's `config.private.toml`, a local `shim.secrets.private.json` with K_ADAPTER and K_HMAC matching the test shim, and the SDK worker and its Python 3.12 dependencies in `sdk_worker.py` and `lib/`. Map the warm template to `base`. Keep credentials outside the checkout. Run the drivers from the private directory on the Linux host with Docker and kubectl available. The drivers launch the SDK worker in Docker.

```sh
python3 run_t012.py 3 1
python3 run_t3.py 3 1
python3 run_t4.py 3
python3 run_t5.py 3
```

Check result events and control probes even if the driver exits successfully. Reconcile the IDs against the native API and Kubernetes before removing the test template, local forwarding processes and temporary credentials. The archive excludes provisioning scripts and private configuration.
