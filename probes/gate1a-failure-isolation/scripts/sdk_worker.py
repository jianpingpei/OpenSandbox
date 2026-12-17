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

import json, os, sys, threading, time, traceback, urllib.request, urllib.error
from importlib.metadata import version
from e2b import Sandbox

assert version("e2b") == "2.62.1"

API_URL = "http://127.0.0.1:18662/compat/e2b"
SBX_URL = "http://127.0.0.1:18663"
API_KEY = os.environ["E2B_API_KEY"]

sandboxes = {}
streams = {}
async_creates = {}


def now_mono():
    return time.monotonic()


def utc_now():
    return (
        __import__("datetime")
        .datetime.now(__import__("datetime").timezone.utc)
        .isoformat()
    )


def sbx_create(template="base", timeout=300):
    t0 = now_mono()
    s = Sandbox.create(
        template=template,
        timeout=timeout,
        request_timeout=95,
        retries=0,
        api_key=API_KEY,
        api_url=API_URL,
        sandbox_url=SBX_URL,
    )
    t1 = now_mono()
    sandboxes[s.sandbox_id] = s
    return {
        "sandbox_id": s.sandbox_id,
        "t0": t0,
        "t1": t1,
        "duration": round(t1 - t0, 4),
    }


def handle(req):
    op = req["op"]
    if op == "stream_start":
        s = sandboxes[req["sid"]]
        stid = req["stid"]
        cmd = req["cmd"]
        cmd_timeout = req.get("cmd_timeout", 120)
        req_timeout = req.get("req_timeout", 130)
        st = {
            "ticks": [],
            "lines": [],
            "done": False,
            "end_mono": None,
            "exit_code": None,
            "error_type": None,
            "error_msg": None,
            "start_mono": now_mono(),
        }

        def on_out(v):
            t = now_mono()
            for ln in str(v).splitlines():
                if ln.strip():
                    st["ticks"].append(round(t, 6))
                    st["lines"].append(ln.strip())

        def run():
            try:
                r = s.commands.run(
                    cmd,
                    on_stdout=on_out,
                    timeout=cmd_timeout,
                    request_timeout=req_timeout,
                )
                st["exit_code"] = r.exit_code
            except Exception as e:
                st["error_type"] = type(e).__name__
                st["error_msg"] = str(e)[:300]
            finally:
                st["end_mono"] = now_mono()
                st["done"] = True

        th = threading.Thread(target=run, daemon=True)
        streams[stid] = (th, st)
        th.start()
        return {"started": True, "start_mono": st["start_mono"]}
    if op == "stream_status":
        th, st = streams[req["stid"]]
        return {
            "alive": th.is_alive(),
            "done": st["done"],
            "count": len(st["ticks"]),
            "first_tick": st["ticks"][0] if st["ticks"] else None,
            "last_tick": st["ticks"][-1] if st["ticks"] else None,
            "last_line": st["lines"][-1] if st["lines"] else None,
            "end_mono": st["end_mono"],
            "exit_code": st["exit_code"],
            "error_type": st["error_type"],
            "error_msg": st["error_msg"],
        }
    if op == "stream_join":
        th, st = streams[req["stid"]]
        th.join(req.get("timeout", 15))
        return {
            "alive": th.is_alive(),
            "done": st["done"],
            "count": len(st["ticks"]),
            "first_tick": st["ticks"][0] if st["ticks"] else None,
            "last_tick": st["ticks"][-1] if st["ticks"] else None,
            "last_line": st["lines"][-1] if st["lines"] else None,
            "end_mono": st["end_mono"],
            "exit_code": st["exit_code"],
            "error_type": st["error_type"],
            "error_msg": st["error_msg"],
            "ticks": st["ticks"],
        }
    if op == "ping":
        return {"ok": True, "e2b_version": version("e2b"), "mono": now_mono()}
    if op == "create":
        return sbx_create(req.get("template", "base"), req.get("timeout", 300))
    if op == "create_async_start":
        cid = req["cid"]
        timeout = req.get("timeout", 300)
        res = {
            "done": False,
            "ok": False,
            "sandbox_id": None,
            "error_type": None,
            "error_msg": None,
            "t0": now_mono(),
            "t1": None,
        }

        def run():
            try:
                s = Sandbox.create(
                    template=req.get("template", "base"),
                    timeout=timeout,
                    request_timeout=95,
                    retries=0,
                    api_key=API_KEY,
                    api_url=API_URL,
                    sandbox_url=SBX_URL,
                )
                sandboxes[s.sandbox_id] = s
                res["ok"] = True
                res["sandbox_id"] = s.sandbox_id
            except Exception as e:
                res["error_type"] = type(e).__name__
                res["error_msg"] = str(e)[:300]
            finally:
                res["t1"] = now_mono()
                res["done"] = True

        th = threading.Thread(target=run, daemon=True)
        async_creates[cid] = (th, res)
        th.start()
        return {"started": True, "t0": res["t0"]}
    if op == "create_async_status":
        th, res = async_creates[req["cid"]]
        return {"alive": th.is_alive(), **res}
    if op == "create_async_join":
        th, res = async_creates[req["cid"]]
        th.join(req.get("timeout", 100))
        return {"alive": th.is_alive(), **res}
    if op == "cmd":
        s = sandboxes[req["sid"]]
        t0 = now_mono()
        try:
            r = s.commands.run(
                req["cmd"],
                user=req.get("user", "ubuntu"),
                timeout=req.get("timeout", 15),
            )
            return {
                "ok": True,
                "stdout": r.stdout,
                "stderr": r.stderr,
                "exit_code": r.exit_code,
                "t0": t0,
                "t1": now_mono(),
            }
        except Exception as e:
            return {
                "ok": False,
                "error_type": type(e).__name__,
                "error_msg": str(e)[:300],
                "t0": t0,
                "t1": now_mono(),
            }
    if op == "write":
        s = sandboxes[req["sid"]]
        t0 = now_mono()
        try:
            s.files.write(req["path"], req["content"])
            return {"ok": True, "t0": t0, "t1": now_mono()}
        except Exception as e:
            return {
                "ok": False,
                "error_type": type(e).__name__,
                "error_msg": str(e)[:300],
                "t0": t0,
                "t1": now_mono(),
            }
    if op == "read":
        s = sandboxes[req["sid"]]
        t0 = now_mono()
        try:
            c = s.files.read(req["path"])
            return {"ok": True, "content": c, "t0": t0, "t1": now_mono()}
        except Exception as e:
            return {
                "ok": False,
                "error_type": type(e).__name__,
                "error_msg": str(e)[:300],
                "t0": t0,
                "t1": now_mono(),
            }
    if op == "kill":
        s = sandboxes[req["sid"]]
        t0 = now_mono()
        try:
            ok = s.kill()
            return {"ok": True, "killed": ok, "t0": t0, "t1": now_mono()}
        except Exception as e:
            return {
                "ok": False,
                "error_type": type(e).__name__,
                "error_msg": str(e)[:300],
                "t0": t0,
                "t1": now_mono(),
            }
    if op == "probe_matrix":
        # Runs inside container using in-memory tokens only, never returning tokens
        a = sandboxes[req["sid_a"]]
        b = sandboxes[req["sid_b"]]
        path = req["path"]

        def probe(target_sid, token, route):
            headers = {"E2b-Sandbox-Id": target_sid, "E2b-Sandbox-Port": "49983"}
            if token is not None:
                headers["X-Access-Token"] = token
            try:
                with urllib.request.urlopen(
                    urllib.request.Request(SBX_URL + route, headers=headers), timeout=4
                ) as r:
                    return r.status, r.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                return e.code, None

        st_own, body_own = probe(
            a.sandbox_id, a._envd_access_token, "/files?path=" + path
        )
        st_other, _ = probe(a.sandbox_id, b._envd_access_token, "/files?path=" + path)
        st_none, _ = probe(a.sandbox_id, None, "/files?path=" + path)
        st_bad, _ = probe(a.sandbox_id, "invalid-token", "/files?path=" + path)
        st_init_get, _ = probe(a.sandbox_id, a._envd_access_token, "/init")
        # Also POST /init via public router
        headers = {
            "E2b-Sandbox-Id": a.sandbox_id,
            "E2b-Sandbox-Port": "49983",
            "X-Access-Token": a._envd_access_token,
            "Content-Type": "application/json",
        }
        try:
            with urllib.request.urlopen(
                urllib.request.Request(
                    SBX_URL + "/init", data=b"{}", headers=headers, method="POST"
                ),
                timeout=4,
            ) as r:
                st_init_post = r.status
        except urllib.error.HTTPError as e:
            st_init_post = e.code
        return {
            "token_distinct": a._envd_access_token != b._envd_access_token,
            "own_status": st_own,
            "own_body": body_own,
            "other_status": st_other,
            "missing_status": st_none,
            "invalid_status": st_bad,
            "public_get_init": st_init_get,
            "public_post_init": st_init_post,
        }
    raise ValueError("unknown op: " + op)


for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
        resp = {"ok": True, "data": handle(req)}
    except Exception as e:
        resp = {
            "ok": False,
            "error": type(e).__name__ + ": " + str(e),
            "tb": traceback.format_exc()[-500:],
        }
    print(json.dumps(resp), flush=True)
