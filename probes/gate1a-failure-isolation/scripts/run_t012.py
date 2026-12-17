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

import json, sys, time
from common import *

ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 1
START_ROUND = int(sys.argv[2]) if len(sys.argv) > 2 else 1

created_ids = []
sdk = SDKClient()


def check_b(b_id, scenario, rnd, phase):
    val = f"B-{RUN_ID}-{scenario}-{rnd}-{phase}"
    r_cmd = sdk.call({"op": "cmd", "sid": b_id, "cmd": "echo ok"})
    r_wr = sdk.call(
        {
            "op": "write",
            "sid": b_id,
            "path": "/home/ubuntu/gate1a-iso.txt",
            "content": val,
        }
    )
    r_rd = sdk.call({"op": "read", "sid": b_id, "path": "/home/ubuntu/gate1a-iso.txt"})
    ok = (
        r_cmd["ok"]
        and r_cmd["stdout"] == "ok\n"
        and r_wr["ok"]
        and r_rd["ok"]
        and r_rd["content"] == val
    )
    ev(scenario, rnd, f"control_b_{phase}", b_id, ok=ok)
    assert ok, f"Control B failed at {scenario} r{rnd} {phase}: {r_cmd} {r_wr} {r_rd}"


def cleanup_a(a_id, scenario, rnd):
    k = sdk.call({"op": "kill", "sid": a_id})
    st, d = native_req("GET", "/v1/sandboxes/" + a_id)
    if st == 200 and d and d.get("status", {}).get("state") == "Running":
        native_req("DELETE", "/v1/sandboxes/" + a_id)
    w = wait404(a_id)
    ev(scenario, rnd, "cleanup_a", a_id, kill_ok=k["ok"], **w)
    assert w["converged"] and w["crAbsent"], w


# Create Control Sandbox B
proxy_post("/mode", {"mode": "passthrough"})
b_res = sdk.call({"op": "create", "timeout": 1800})
B_ID = b_res["sandbox_id"]
created_ids.append(B_ID)
b_cr = get_cr(B_ID)
b_uid = b_cr["metadata"]["uid"] if b_cr else None
b_pod, b_pod_uid = get_fastlet_pod_uid(b_cr)
ev(
    "SETUP",
    0,
    "control_b_created",
    B_ID,
    cr_uid=b_uid,
    fastlet_pod=b_pod,
    fastlet_pod_uid=b_pod_uid,
    duration=b_res["duration"],
)

try:
    for rnd in range(START_ROUND, START_ROUND + ROUNDS):
        # --- T0: Normal Control ---
        check_b(B_ID, "T0", rnd, "before")
        proxy_post("/mode", {"mode": "passthrough"})
        proxy_post("/reset_stats")
        a_res = sdk.call({"op": "create", "timeout": 300})
        A_ID = a_res["sandbox_id"]
        created_ids.append(A_ID)
        a_cr = get_cr(A_ID)
        a_uid = a_cr["metadata"]["uid"] if a_cr else None
        a_pod, a_pod_uid = get_fastlet_pod_uid(a_cr)

        c1 = sdk.call({"op": "cmd", "sid": A_ID, "cmd": "echo hello"})
        w1 = sdk.call(
            {
                "op": "write",
                "sid": A_ID,
                "path": "/home/ubuntu/gate1a-iso.txt",
                "content": f"A-long-{rnd}-中文",
            }
        )
        w2 = sdk.call(
            {
                "op": "write",
                "sid": A_ID,
                "path": "/home/ubuntu/gate1a-iso.txt",
                "content": f"A-{rnd}",
            }
        )
        r2 = sdk.call(
            {"op": "read", "sid": A_ID, "path": "/home/ubuntu/gate1a-iso.txt"}
        )
        mat = sdk.call(
            {
                "op": "probe_matrix",
                "sid_a": A_ID,
                "sid_b": B_ID,
                "path": "/home/ubuntu/gate1a-iso.txt",
            }
        )
        pstate = proxy_state()
        t0_ok = (
            c1["ok"]
            and c1["stdout"] == "hello\n"
            and w1["ok"]
            and w2["ok"]
            and r2["ok"]
            and r2["content"] == f"A-{rnd}"
            and mat["token_distinct"]
            and mat["own_status"] == 200
            and mat["own_body"] == f"A-{rnd}"
            and mat["other_status"] == 401
            and mat["missing_status"] == 401
            and mat["invalid_status"] == 401
            and mat["public_get_init"] == 403
            and mat["public_post_init"] == 403
            and pstate["init_hits_by_id"].get(A_ID, 0)
            == 1  # only the private init from adapter
        )
        ev(
            "T0",
            rnd,
            "result",
            A_ID,
            ok=t0_ok,
            cr_uid=a_uid,
            fastlet_pod=a_pod,
            fastlet_pod_uid=a_pod_uid,
            echo_ok=(c1["stdout"] == "hello\n"),
            short_overwrite_ok=(r2["content"] == f"A-{rnd}"),
            own_status=mat["own_status"],
            other_status=mat["other_status"],
            missing_status=mat["missing_status"],
            invalid_status=mat["invalid_status"],
            public_get_init=mat["public_get_init"],
            public_post_init=mat["public_post_init"],
            init_hits=pstate["init_hits_by_id"].get(A_ID, 0),
        )
        cleanup_a(A_ID, "T0", rnd)
        check_b(B_ID, "T0", rnd, "after")

        # --- T1: Pre-Init Access Blocking ---
        check_b(B_ID, "T1", rnd, "before")
        proxy_post("/reset_stats")
        proxy_post(
            "/mode",
            {"mode": "hold_next_init", "exclude_ids": [B_ID], "max_hold_ms": 11000},
        )
        cid = f"t1-{rnd}"
        sdk.call({"op": "create_async_start", "cid": cid, "timeout": 300})
        ev("T1", rnd, "create_async_started", None)

        held_id = ""
        t_wait = mono_now()
        while mono_now() - t_wait < 45:
            st = proxy_state()
            if st["held_sandbox_id"]:
                held_id = st["held_sandbox_id"]
                break
            time.sleep(0.05)
        assert held_id, "T1 did not intercept /init within 45s"
        created_ids.append(held_id)

        nat_st, nat_d = native_req("GET", "/v1/sandboxes/" + held_id)
        nat_state = nat_d.get("status", {}).get("state") if nat_d else None
        a_cr = get_cr(held_id)
        a_uid = a_cr["metadata"]["uid"] if a_cr else None
        a_pod, a_pod_uid = get_fastlet_pod_uid(a_cr)
        ast0 = sdk.call({"op": "create_async_status", "cid": cid})
        ev(
            "T1",
            rnd,
            "init_held",
            held_id,
            native_http=nat_st,
            native_state=nat_state,
            cr_uid=a_uid,
            fastlet_pod=a_pod,
            fastlet_pod_uid=a_pod_uid,
            create_alive=ast0["alive"],
            hold_arrived_mono=st["hold_arrived_mono"],
        )

        valid_tok = derive_token(held_id)
        probes = []
        for i in range(3):
            probes.append(
                (
                    "GET_files",
                    router_probe(
                        held_id,
                        valid_tok,
                        "GET",
                        "/files?path=/home/ubuntu/gate1a-iso.txt",
                    ),
                )
            )
        probes.append(
            (
                "POST_files",
                router_probe(
                    held_id,
                    valid_tok,
                    "POST",
                    "/files?path=/home/ubuntu/t1-blocked.txt",
                    body=b"should-not-exist",
                ),
            )
        )
        probes.append(
            (
                "CMD_start",
                router_probe(
                    held_id,
                    valid_tok,
                    "POST",
                    "/process.Process/Start",
                    body=b'{"process":{"cmd":"/bin/sh","args":["-c","echo blocked"]}}',
                    headers_extra={
                        "Connect-Protocol-Version": "1",
                        "Content-Type": "application/json",
                    },
                ),
            )
        )
        probes.append(
            (
                "BAD_token",
                router_probe(
                    held_id,
                    "wrong-token",
                    "GET",
                    "/files?path=/home/ubuntu/gate1a-iso.txt",
                ),
            )
        )

        ast1 = sdk.call({"op": "create_async_status", "cid": cid})
        pstate_held = proxy_state()
        ev(
            "T1",
            rnd,
            "probes_while_held",
            held_id,
            valid_statuses=[p[1]["status"] for p in probes[:-1]],
            bad_token_status=probes[-1][1]["status"],
            non_init_hits_upstream=pstate_held["non_init_hits_by_id"].get(held_id, 0),
            create_still_alive=ast1["alive"],
        )

        # Release /init
        rel_mono = mono_now()
        proxy_post("/release")
        joined = sdk.call({"op": "create_async_join", "cid": cid, "timeout": 90})
        ev(
            "T1",
            rnd,
            "after_release",
            held_id,
            release_mono=round(rel_mono, 6),
            create_ok=joined["ok"],
            create_id_match=(joined["sandbox_id"] == held_id),
            create_t1=joined["t1"],
            error_type=joined.get("error_type"),
        )

        # Retry after init
        r_cmd = sdk.call(
            {
                "op": "cmd",
                "sid": held_id,
                "cmd": "echo after-init && test ! -e /home/ubuntu/t1-blocked.txt && echo NO_BLOCKED_FILE",
            }
        )
        r_wr = sdk.call(
            {
                "op": "write",
                "sid": held_id,
                "path": "/home/ubuntu/gate1a-iso.txt",
                "content": f"T1-after-{rnd}",
            }
        )
        r_rd = sdk.call(
            {"op": "read", "sid": held_id, "path": "/home/ubuntu/gate1a-iso.txt"}
        )
        t1_ok = (
            nat_state == "Running"
            and ast0["alive"]
            and ast1["alive"]
            and all(p[1]["status"] == 503 for p in probes[:-1])
            and probes[-1][1]["status"] == 401
            and pstate_held["non_init_hits_by_id"].get(held_id, 0) == 0
            and joined["ok"]
            and joined["sandbox_id"] == held_id
            and joined["t1"] > rel_mono
            and r_cmd["ok"]
            and "after-init" in r_cmd["stdout"]
            and "NO_BLOCKED_FILE" in r_cmd["stdout"]
            and r_wr["ok"]
            and r_rd["ok"]
            and r_rd["content"] == f"T1-after-{rnd}"
        )
        ev("T1", rnd, "result", held_id, ok=t1_ok)
        cleanup_a(held_id, "T1", rnd)
        check_b(B_ID, "T1", rnd, "after")

        # --- T2: Init Failure & Natural Reclamation ---
        check_b(B_ID, "T2", rnd, "before")
        proxy_post("/reset_stats")
        proxy_post(
            "/mode",
            {
                "mode": "fail_next_init",
                "exclude_ids": [B_ID],
                "fail_status": 500,
                "target_path": "/init",
            },
        )
        cid2 = f"t2-{rnd}"
        sdk.call({"op": "create_async_start", "cid": cid2, "timeout": 300})
        joined2 = sdk.call({"op": "create_async_join", "cid": cid2, "timeout": 90})

        pstate2 = proxy_state()
        fail_ids = [k for k, v in pstate2["init_hits_by_id"].items() if k and k != B_ID]
        assert len(fail_ids) == 1, f"Expected 1 failed init ID, got {fail_ids}"
        F_ID = fail_ids[0]
        created_ids.append(F_ID)
        f_tok = derive_token(F_ID)

        f_probe_file = router_probe(
            F_ID, f_tok, "GET", "/files?path=/home/ubuntu/gate1a-iso.txt"
        )
        f_probe_cmd = router_probe(
            F_ID,
            f_tok,
            "POST",
            "/process.Process/Start",
            body=b'{"process":{"cmd":"/bin/sh","args":["-c","echo x"]}}',
            headers_extra={
                "Connect-Protocol-Version": "1",
                "Content-Type": "application/json",
            },
        )

        # Observe natural reclamation WITHOUT manual delete
        nat_reclaim = wait404(F_ID, timeout_s=90, poll_s=0.2)
        pstate2_after = proxy_state()
        t2_ok = (
            not joined2["ok"]
            and pstate2["init_hits_by_id"].get(F_ID, 0) == 1
            and f_probe_file["status"] == 503
            and f_probe_cmd["status"] == 503
            and pstate2_after["non_init_hits_by_id"].get(F_ID, 0) == 0
            and nat_reclaim["converged"]
            and nat_reclaim["crAbsent"]
        )
        ev(
            "T2",
            rnd,
            "result",
            F_ID,
            ok=t2_ok,
            sdk_error_type=joined2.get("error_type"),
            sdk_error_msg=joined2.get("error_msg"),
            init_hits=pstate2["init_hits_by_id"].get(F_ID, 0),
            router_file_status=f_probe_file["status"],
            router_cmd_status=f_probe_cmd["status"],
            non_init_hits_upstream=pstate2_after["non_init_hits_by_id"].get(F_ID, 0),
            natural_reclaim=nat_reclaim,
        )
        check_b(B_ID, "T2", rnd, "after")
finally:
    proxy_post("/mode", {"mode": "passthrough"})
    try:
        sdk.call({"op": "kill", "sid": B_ID})
    except Exception:
        pass
    w_b = wait404(B_ID)
    ev("TEARDOWN", 0, "control_b_cleaned", B_ID, **w_b)
    sdk.close()
    Path("t012_created_ids.json").write_text(json.dumps(created_ids))
