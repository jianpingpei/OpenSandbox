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

import sys, threading, time
from common import *

ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 3
sdk = SDKClient()
proxy_post("/mode", {"mode": "passthrough"})
b_res = sdk.call({"op": "create", "timeout": 1800})
B_ID = b_res["sandbox_id"]
b_cr = get_cr(B_ID)
b_pod, b_pod_uid = get_fastlet_pod_uid(b_cr)
ev(
    "T4_SETUP",
    0,
    "control_b_created",
    B_ID,
    cr_uid=b_cr["metadata"]["uid"],
    fastlet_pod=b_pod,
    fastlet_pod_uid=b_pod_uid,
)


def check_b(rnd, phase):
    val = f"B-{RUN_ID}-T4-{rnd}-{phase}"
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
    ev("T4", rnd, f"control_b_{phase}", B_ID, ok=ok)
    assert ok


try:
    for rnd in range(1, ROUNDS + 1):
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
                "content": f"T4-{rnd}",
            }
        )
        stid = f"t4-{rnd}"
        sdk.call(
            {
                "op": "stream_start",
                "sid": A_ID,
                "stid": stid,
                "cmd": f"i=0; while true; do i=$((i+1)); echo t4-{rnd}-$i; sleep 0.25; done",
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

        # Start 200ms Router poll loop
        stop_poll = threading.Event()
        probes = []

        def poller():
            while not stop_poll.is_set():
                pr = router_probe(
                    A_ID,
                    a_tok,
                    "GET",
                    "/files?path=/home/ubuntu/gate1a-iso.txt",
                    timeout=3,
                )
                probes.append(pr)
                time.sleep(0.2)

        pth = threading.Thread(target=poller, daemon=True)
        pth.start()
        time.sleep(0.5)

        del_send = mono_now()
        del_st, _ = native_req("DELETE", "/v1/sandboxes/" + A_ID)
        del_recv = mono_now()
        ev(
            "T4",
            rnd,
            "native_delete",
            A_ID,
            cr_uid=a_uid,
            fastlet_pod=a_pod,
            fastlet_pod_uid=a_pod_uid,
            delete_status=del_st,
            delete_send_mono=round(del_send, 6),
            delete_recv_mono=round(del_recv, 6),
            ticks_at_delete=sdk.call({"op": "stream_status", "stid": stid})["count"],
        )

        # Observe stream end + native 404 + keep polling for >= 5s after sustained rejection
        nat_reclaim = wait404(A_ID, timeout_s=90, poll_s=0.2)
        sj = sdk.call({"op": "stream_join", "stid": stid, "timeout": 15})
        time.sleep(5.0)
        stop_poll.set()
        pth.join(timeout=5)
        fc_after = check_fc_resources(a_uid)

        post_200_inflight = [
            p
            for p in probes
            if p["status"] == 200
            and p["recv_mono"] >= del_recv
            and p["send_mono"] < del_recv
        ]
        post_200_new = [
            p for p in probes if p["status"] == 200 and p["send_mono"] >= del_recv
        ]
        non_200 = [p for p in probes if p["status"] != 200]
        last_200 = max(
            (p["recv_mono"] for p in probes if p["status"] == 200), default=None
        )
        first_reject = non_200[0] if non_200 else None
        sustained_reject = (
            all(p["status"] != 200 for p in probes[-10:]) and len(non_200) > 0
        )

        t4_ok = (
            del_st == 204
            and sj["done"]
            and sustained_reject
            and nat_reclaim["converged"]
            and nat_reclaim["crAbsent"]
            and "SBX_ABSENT" in fc_after
            and "JAIL_ABSENT" in fc_after
        )
        ev(
            "T4",
            rnd,
            "result",
            A_ID,
            ok=t4_ok,
            post_200_inflight_count=len(post_200_inflight),
            post_200_new_count=len(post_200_new),
            last_200_after_del_ms=(
                round((last_200 - del_recv) * 1000, 2) if last_200 else None
            ),
            first_reject_status=(first_reject["status"] if first_reject else None),
            first_reject_after_del_ms=(
                round((first_reject["recv_mono"] - del_recv) * 1000, 2)
                if first_reject
                else None
            ),
            stream_end_after_del_ms=(
                round((sj["end_mono"] - del_recv) * 1000, 2) if sj["end_mono"] else None
            ),
            stream_count=sj["count"],
            stream_error_type=sj["error_type"],
            natural_reclaim=nat_reclaim,
            fc_after=fc_after,
        )
        check_b(rnd, "after")
finally:
    try:
        sdk.call({"op": "kill", "sid": B_ID})
    except Exception:
        pass
    wait404(B_ID)
    sdk.close()
