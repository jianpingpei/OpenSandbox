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

import datetime, sys, threading, time
from common import *

ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 3
sdk = SDKClient()
proxy_post("/mode", {"mode": "passthrough"})
b_res = sdk.call({"op": "create", "timeout": 1800})
B_ID = b_res["sandbox_id"]
b_cr = get_cr(B_ID)
b_pod, b_pod_uid = get_fastlet_pod_uid(b_cr)
ev(
    "T5_SETUP",
    0,
    "control_b_created",
    B_ID,
    cr_uid=b_cr["metadata"]["uid"],
    fastlet_pod=b_pod,
    fastlet_pod_uid=b_pod_uid,
)


def check_b(rnd, phase):
    val = f"B-{RUN_ID}-T5-{rnd}-{phase}"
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
    ev("T5", rnd, f"control_b_{phase}", B_ID, ok=ok)
    assert ok


try:
    for rnd in range(1, ROUNDS + 1):
        check_b(rnd, "before")
        a_res = sdk.call({"op": "create", "timeout": 60})
        A_ID = a_res["sandbox_id"]
        a_cr = get_cr(A_ID)
        a_uid = a_cr["metadata"]["uid"]
        a_pod, a_pod_uid = get_fastlet_pod_uid(a_cr)
        a_tok = derive_token(A_ID)
        nat_st, nat_d = native_req("GET", "/v1/sandboxes/" + A_ID)
        expires_at_str = nat_d.get("expiresAt") if nat_d else None
        cr_expire = a_cr.get("spec", {}).get("expireTime")
        expires_dt = datetime.datetime.fromisoformat(
            expires_at_str.replace("Z", "+00:00")
        )
        now_dt = datetime.datetime.now(datetime.timezone.utc)
        ttl_remaining = (expires_dt - now_dt).total_seconds()
        expiry_mono_est = mono_now() + ttl_remaining

        ev(
            "T5",
            rnd,
            "created",
            A_ID,
            cr_uid=a_uid,
            fastlet_pod=a_pod,
            fastlet_pod_uid=a_pod_uid,
            expiresAt=expires_at_str,
            cr_expireTime=cr_expire,
            ttl_remaining_s=round(ttl_remaining, 2),
        )

        sdk.call(
            {
                "op": "write",
                "sid": A_ID,
                "path": "/home/ubuntu/gate1a-iso.txt",
                "content": f"T5-{rnd}",
            }
        )
        stid = f"t5-{rnd}"
        sdk.call(
            {
                "op": "stream_start",
                "sid": A_ID,
                "stid": stid,
                "cmd": f"i=0; while true; do i=$((i+1)); echo t5-{rnd}-$i; sleep 0.25; done",
                "cmd_timeout": 180,
                "req_timeout": 190,
            }
        )

        # Sleep until expiresAt - 5s
        wait_until = expiry_mono_est - 5.0
        while mono_now() < wait_until:
            time.sleep(0.5)

        # Poll Router every 200ms near/after expiry
        probes = []
        first_reject = None
        last_200 = None
        t_poll_start = mono_now()
        stream_done = False
        while mono_now() - t_poll_start < 95:
            pr = router_probe(
                A_ID, a_tok, "GET", "/files?path=/home/ubuntu/gate1a-iso.txt", timeout=3
            )
            probes.append(pr)
            if pr["status"] == 200:
                last_200 = pr["recv_mono"]
            elif first_reject is None:
                first_reject = pr
            ss = sdk.call({"op": "stream_status", "stid": stid})
            stream_done = ss["done"]
            if (
                first_reject is not None
                and stream_done
                and (pr["recv_mono"] - first_reject["recv_mono"] >= 5.0)
            ):
                # Check if native state also reached Terminated
                nst, nd = native_req("GET", "/v1/sandboxes/" + A_ID)
                nstate = (
                    nd.get("status", {}).get("state") if isinstance(nd, dict) else None
                )
                if nstate == "Terminated" or nst == 404:
                    break
            time.sleep(0.2)

        sj = sdk.call({"op": "stream_join", "stid": stid, "timeout": 10})
        nst, nd = native_req("GET", "/v1/sandboxes/" + A_ID)
        nstate = nd.get("status", {}).get("state") if isinstance(nd, dict) else None
        cr_after = get_cr(A_ID)
        fc_after = check_fc_resources(a_uid)

        sustained_reject = len(probes) >= 10 and all(
            p["status"] != 200 for p in probes[-10:]
        )
        natural_ok = (
            sj["done"]
            and sustained_reject
            and nstate == "Terminated"
            and "SBX_ABSENT" in fc_after
            and "JAIL_ABSENT" in fc_after
            and "firecracker" not in fc_after
        )
        ev(
            "T5",
            rnd,
            "natural_ttl_result",
            A_ID,
            ok=natural_ok,
            last_200_rel_expiry_s=(
                round(last_200 - expiry_mono_est, 3) if last_200 else None
            ),
            first_reject_status=(first_reject["status"] if first_reject else None),
            first_reject_rel_expiry_s=(
                round(first_reject["recv_mono"] - expiry_mono_est, 3)
                if first_reject
                else None
            ),
            stream_end_rel_expiry_s=(
                round(sj["end_mono"] - expiry_mono_est, 3) if sj["end_mono"] else None
            ),
            stream_count=sj["count"],
            stream_error_type=sj["error_type"],
            native_http=nst,
            native_state=nstate,
            cr_retained=(cr_after is not None),
            fc_after=fc_after,
        )

        # Explicit cleanup of retained CR (never counted as TTL auto-delete)
        del_st, _ = native_req("DELETE", "/v1/sandboxes/" + A_ID)
        w_a = wait404(A_ID)
        ev("T5", rnd, "explicit_cleanup_retained_cr", A_ID, delete_status=del_st, **w_a)
        check_b(rnd, "after")
finally:
    try:
        sdk.call({"op": "kill", "sid": B_ID})
    except Exception:
        pass
    wait404(B_ID)
    sdk.close()
