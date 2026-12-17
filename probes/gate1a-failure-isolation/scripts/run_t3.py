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

import json, subprocess, sys, time
from common import *

ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 1
START_ROUND = int(sys.argv[2]) if len(sys.argv) > 2 else 1

sdk = SDKClient()
proxy_post("/mode", {"mode": "passthrough"})
b_res = sdk.call({"op": "create", "timeout": 1800})
B_ID = b_res["sandbox_id"]
b_cr = get_cr(B_ID)
b_pod, b_pod_uid = get_fastlet_pod_uid(b_cr)
ev(
    "T3_SETUP",
    0,
    "control_b_created",
    B_ID,
    cr_uid=b_cr["metadata"]["uid"],
    fastlet_pod=b_pod,
    fastlet_pod_uid=b_pod_uid,
)


def check_b(rnd, phase):
    val = f"B-{RUN_ID}-T3-{rnd}-{phase}"
    r_cmd = sdk.call({"op": "cmd", "sid": B_ID, "cmd": "echo ok"})
    r_wr = sdk.call(
        {
            "op": "write",
            "sid": B_ID,
            "path": "/home/ubuntu/gate1a-iso.txt",
            "content": val,
        }
    )
    r_rd = sdk.call({"op": "read", "sid": B_ID, "path": "/home/ubuntu/gate1a-iso.txt"})
    ok = (
        r_cmd["ok"]
        and r_cmd["stdout"] == "ok\n"
        and r_wr["ok"]
        and r_rd["ok"]
        and r_rd["content"] == val
    )
    ev("T3", rnd, f"control_b_{phase}", B_ID, ok=ok)
    assert ok


try:
    for rnd in range(START_ROUND, START_ROUND + ROUNDS):
        check_b(rnd, "before")
        a_res = sdk.call({"op": "create", "timeout": 300})
        A_ID = a_res["sandbox_id"]
        a_cr = get_cr(A_ID)
        a_uid = a_cr["metadata"]["uid"]
        a_pod, a_pod_uid = get_fastlet_pod_uid(a_cr)
        a_tok = derive_token(A_ID)

        sdk.call(
            {
                "op": "write",
                "sid": A_ID,
                "path": "/home/ubuntu/gate1a-iso.txt",
                "content": f"T3-{rnd}",
            }
        )
        p_init = router_probe(
            A_ID, a_tok, "GET", "/files?path=/home/ubuntu/gate1a-iso.txt"
        )
        assert p_init["status"] == 200, p_init

        ps_res = sdk.call(
            {
                "op": "cmd",
                "sid": A_ID,
                "user": "root",
                "cmd": "ps -ef | grep -E 'PID|sandbox-init|envd' | grep -v grep; echo ENVD_PID=$(pgrep -xo envd || pgrep -x envd | head -n1)",
            }
        )
        envd_pid = None
        for ln in ps_res["stdout"].splitlines():
            if ln.startswith("ENVD_PID="):
                envd_pid = ln.split("=", 1)[1].strip()
        assert envd_pid and envd_pid.isdigit(), ps_res

        fc_before = subprocess.check_output(
            [
                "docker",
                "exec",
                "fsb-control-plane",
                "sh",
                "-c",
                f"ps -eo pid,args | grep -F {a_uid[:32]} | grep -v grep; ls -la /var/lib/fast-sandbox/firecracker/jails/firecracker/{a_uid[:32]}/root/firecracker.log 2>/dev/null || true",
            ],
            text=True,
        ).strip()

        ev(
            "T3",
            rnd,
            "envd_identified",
            A_ID,
            cr_uid=a_uid,
            fastlet_pod=a_pod,
            fastlet_pod_uid=a_pod_uid,
            envd_pid=int(envd_pid),
            ps_out=ps_res["stdout"].strip(),
            fc_before=fc_before,
        )

        stid = f"t3-{rnd}"
        sdk.call(
            {
                "op": "stream_start",
                "sid": A_ID,
                "stid": stid,
                "cmd": f"i=0; while true; do i=$((i+1)); echo t3-{rnd}-$i; sleep 0.25; done",
                "cmd_timeout": 120,
                "req_timeout": 130,
            }
        )
        t_w = mono_now()
        while mono_now() - t_w < 10:
            ss = sdk.call({"op": "stream_status", "stid": stid})
            if ss["count"] >= 5:
                break
            time.sleep(0.1)
        assert ss["count"] >= 5, ss

        # Launch detached root watcher that kills envd after 1s and logs 12s to /dev/console
        watch_cmd = (
            f"setsid sh -c 'echo T3_START run={rnd} pid={envd_pid} >/dev/console; "
            f"sleep 1; kill -TERM {envd_pid}; echo T3_SENT_TERM run={rnd} >/dev/console; "
            f"for k in $(seq 1 12); do sleep 1; "
            f"alive=$(kill -0 {envd_pid} 2>/dev/null && echo 1 || echo 0); "
            f"cnt=$(pgrep -xc envd 2>/dev/null || echo 0); "
            f"echo T3_CHECK run={rnd} step=$k alive=$alive cnt=$cnt >/dev/console; "
            f"done' </dev/null >/dev/console 2>&1 &"
        )
        w_launch = sdk.call(
            {"op": "cmd", "sid": A_ID, "user": "root", "cmd": watch_cmd}
        )
        ev(
            "T3",
            rnd,
            "watcher_launched",
            A_ID,
            launch_ok=w_launch["ok"],
            ticks_before_kill=ss["count"],
        )

        # Wait for stream end (up to 15s)
        sj = sdk.call({"op": "stream_join", "stid": stid, "timeout": 15})
        ev(
            "T3",
            rnd,
            "stream_ended",
            A_ID,
            done=sj["done"],
            count=sj["count"],
            last_line=sj["last_line"],
            end_mono=sj["end_mono"],
            exit_code=sj["exit_code"],
            error_type=sj["error_type"],
            error_msg=sj["error_msg"],
        )

        # Probe Router for 14s (every 1s) with old valid token & try SDK cmd
        probes = []
        for i in range(14):
            pr = router_probe(
                A_ID, a_tok, "GET", "/files?path=/home/ubuntu/gate1a-iso.txt", timeout=3
            )
            probes.append(
                {
                    "status": pr["status"],
                    "error_type": pr["error_type"],
                    "recv_mono": pr["recv_mono"],
                }
            )
            time.sleep(1.0)
        cmd_after = sdk.call(
            {"op": "cmd", "sid": A_ID, "cmd": "echo should_fail", "timeout": 5}
        )

        nat_st, nat_d = native_req("GET", "/v1/sandboxes/" + A_ID)
        nat_state = nat_d.get("status", {}).get("state") if nat_d else None
        fc_after = subprocess.check_output(
            [
                "docker",
                "exec",
                "fsb-control-plane",
                "sh",
                "-c",
                f"ps -eo pid,args | grep -F {a_uid[:32]} | grep -v grep || true; "
                f"echo '---SERIAL---'; "
                f"grep -aE 'T3_START|T3_SENT_TERM|T3_CHECK|SANDBOX_HEARTBEAT' /var/lib/fast-sandbox/firecracker/jails/firecracker/{a_uid[:32]}/root/firecracker.log 2>/dev/null | tail -n 30 || true",
            ],
            text=True,
        ).strip()

        with open(WORK / "t3-serial-excerpts.txt", "a", encoding="utf-8") as f:
            f.write(f"=== T3 Round {rnd} {A_ID} ({a_uid}) ===\n{fc_after}\n\n")

        statuses = [p["status"] for p in probes]
        t3_ok = (
            sj["done"]
            and all(st != 200 and st is not None for st in statuses)
            and not cmd_after["ok"]
            and f"T3_CHECK run={rnd} step=12 alive=0 cnt=0" in fc_after
            and "firecracker" in fc_after
        )
        ev(
            "T3",
            rnd,
            "result",
            A_ID,
            ok=t3_ok,
            probe_statuses=statuses,
            cmd_after_error=cmd_after.get("error_type"),
            native_http=nat_st,
            native_state=nat_state,
        )

        # Explicit cleanup of A
        k_res = sdk.call({"op": "kill", "sid": A_ID})
        w_a = wait404(A_ID)
        ev("T3", rnd, "explicit_cleanup_a", A_ID, kill_ok=k_res["ok"], **w_a)
        check_b(rnd, "after")
finally:
    try:
        sdk.call({"op": "kill", "sid": B_ID})
    except Exception:
        pass
    wait404(B_ID)
    sdk.close()
