# Copyright 2026 The OpenSandbox Authors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import ast, datetime, hashlib, hmac, json, os, re, subprocess, time, urllib.error, urllib.request
from pathlib import Path

RUN_ID = "g1a-20261215-9e52eb"
TAG = "g1a-9e52eb"
WORK = Path("/tmp/gate1a." + RUN_ID)
K = ["kubectl", "--context", "kind-fsb"]
NS = "opensandbox-dataplane"
NATIVE_API = "http://127.0.0.1:18660"
PROXY_CTRL = "http://127.0.0.1:18664"
ROUTER_URL = "http://127.0.0.1:18663"

cfg_toml = (WORK / "config.private.toml").read_text()
NATIVE_KEY = ast.literal_eval(re.search(r"^\s*api_key\s*=\s*(.+)$", cfg_toml, re.M)[1])
SECRETS = json.loads((WORK / "shim.secrets.private.json").read_text())
ADAPTER_KEY = SECRETS["K_ADAPTER"]
HMAC_KEY = SECRETS["K_HMAC"].encode()


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def mono_now():
    return time.monotonic()


def ev(scenario, round_num, stage, sandbox_id=None, **kw):
    row = {
        "utc": utc_now(),
        "mono": round(mono_now(), 6),
        "run_id": RUN_ID,
        "scenario": scenario,
        "round": round_num,
        "sandbox_id": sandbox_id,
        "stage": stage,
        **kw,
    }
    line = json.dumps(row, ensure_ascii=False)
    print(line, flush=True)
    with open(WORK / "events.jsonl", "a", encoding="utf-8") as f:
        f.write(line + "\n")
    return row


def derive_token(sandbox_id):
    msg = b"\x00".join(
        [
            b"opensandbox-e2b-shim/envd-token/v1",
            b"v1",
            TAG.encode(),
            sandbox_id.encode(),
        ]
    )
    return hmac.new(HMAC_KEY, msg, hashlib.sha256).hexdigest()


def native_req(method, path, data=None):
    h = {"OPEN-SANDBOX-API-KEY": NATIVE_KEY}
    if data is not None:
        data = json.dumps(data).encode()
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(NATIVE_API + path, data=data, headers=h, method=method)
    try:
        res = urllib.request.urlopen(r, timeout=30)
    except urllib.error.HTTPError as e:
        res = e
    with res:
        raw = res.read()
        try:
            d = json.loads(raw)
        except ValueError:
            d = None
        return res.status, d


def proxy_post(path, body=None):
    data = json.dumps(body or {}).encode()
    r = urllib.request.Request(
        PROXY_CTRL + path,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(r, timeout=5) as res:
        return json.loads(res.read())


def proxy_state():
    with urllib.request.urlopen(PROXY_CTRL + "/state", timeout=5) as res:
        return json.loads(res.read())


def router_probe(
    sandbox_id, token, method, path, body=None, headers_extra=None, timeout=4
):
    h = {"E2b-Sandbox-Id": sandbox_id, "E2b-Sandbox-Port": "49983"}
    if token is not None:
        h["X-Access-Token"] = token
    if headers_extra:
        h.update(headers_extra)
    t_send = mono_now()
    r = urllib.request.Request(ROUTER_URL + path, data=body, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as res:
            raw = res.read().decode("utf-8", "replace")
            return {
                "send_mono": round(t_send, 6),
                "recv_mono": round(mono_now(), 6),
                "status": res.status,
                "error_type": None,
                "body": raw[:200],
            }
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        return {
            "send_mono": round(t_send, 6),
            "recv_mono": round(mono_now(), 6),
            "status": e.code,
            "error_type": "HTTPError",
            "body": raw[:200],
        }
    except Exception as e:
        return {
            "send_mono": round(t_send, 6),
            "recv_mono": round(mono_now(), 6),
            "status": None,
            "error_type": type(e).__name__,
            "body": str(e)[:200],
        }


def get_cr(sid):
    p = subprocess.run(
        K + ["-n", NS, "get", "sandboxes.sandbox.fast.io", sid, "-o", "json"],
        capture_output=True,
        text=True,
    )
    if p.returncode != 0:
        return None
    return json.loads(p.stdout)


def get_fastlet_pod_uid(cr):
    if not cr:
        return None, None
    st = cr.get("status", {})
    pl = st.get("placement", {}) if isinstance(st.get("placement"), dict) else {}
    rt = st.get("runtime", {}) if isinstance(st.get("runtime"), dict) else {}
    pod_name = pl.get("fastletName") or rt.get("fastletName") or st.get("fastletName")
    pod_uid = pl.get("fastletPodUID") or rt.get("fastletPodUID")
    if pod_name and not pod_uid:
        p = subprocess.run(
            K + ["-n", NS, "get", "pod", pod_name, "-o", "jsonpath={.metadata.uid}"],
            capture_output=True,
            text=True,
        )
        pod_uid = p.stdout.strip() if p.returncode == 0 else None
    return pod_name, pod_uid


def wait404(sid, timeout_s=90, poll_s=0.2):
    t0 = mono_now()
    seen = []
    while mono_now() - t0 < timeout_s:
        st, d = native_req("GET", "/v1/sandboxes/" + sid)
        state = d.get("status", {}).get("state") if isinstance(d, dict) else None
        if not seen or seen[-1] != [st, state]:
            seen.append([st, state, round(mono_now() - t0, 3)])
        if st == 404:
            absent = (
                subprocess.check_output(
                    K
                    + [
                        "-n",
                        NS,
                        "get",
                        "sandboxes.sandbox.fast.io",
                        sid,
                        "--ignore-not-found",
                        "-o",
                        "name",
                    ],
                    text=True,
                ).strip()
                == ""
            )
            if absent:
                return {
                    "converged": True,
                    "seconds": round(mono_now() - t0, 3),
                    "states": seen,
                    "crAbsent": True,
                }
        time.sleep(poll_s)
    cr = get_cr(sid)
    return {
        "converged": False,
        "seconds": round(mono_now() - t0, 3),
        "states": seen,
        "crAbsent": cr is None,
    }


def check_fc_resources(uid):
    if not uid:
        return None
    cmd = f"test ! -e /var/lib/fast-sandbox/firecracker/sandboxes/{uid} && echo SBX_ABSENT || echo SBX_PRESENT; test ! -e /var/lib/fast-sandbox/firecracker/jails/firecracker/{uid[:32]} && echo JAIL_ABSENT || echo JAIL_PRESENT; ps -eo pid,args | grep -F {uid} | grep -v grep || true"
    out = subprocess.check_output(
        ["docker", "exec", "fsb-control-plane", "sh", "-c", cmd], text=True
    )
    return out.strip()


class SDKClient:
    def __init__(self):
        env = dict(os.environ, E2B_API_KEY=ADAPTER_KEY)
        self.proc = subprocess.Popen(
            [
                "docker",
                "run",
                "--rm",
                "-i",
                "--network",
                "host",
                "-e",
                "E2B_API_KEY",
                "-e",
                "E2B_CONNECTION_RETRIES=0",
                "-e",
                "PYTHONPATH=/work/lib",
                "-v",
                f"{WORK}/lib:/work/lib:ro",
                "-v",
                f"{WORK}/sdk_worker.py:/work/sdk_worker.py:ro",
                "-w",
                "/work",
                "python:3.12-slim",
                "python",
                "-u",
                "sdk_worker.py",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env=env,
        )
        res = self.call({"op": "ping"})
        assert res["ok"], res

    def call(self, payload):
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("sdk_worker EOF")
        res = json.loads(line)
        if not res["ok"]:
            raise RuntimeError(res["error"] + "\n" + res.get("tb", ""))
        return res["data"]

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=10)
