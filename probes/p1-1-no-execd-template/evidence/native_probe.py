#!/usr/bin/env python3
"""Run after deploying the prototype, from an authorized client with kubectl and network access.

Required environment: P11_API_URL, P11_API_KEY, P11_IMAGE, P11_PUBLISH and
P11_EXPECT_CA (0 or 1, from the effective server configuration). Optional:
P11_INGRESS_URL for an ingress port-forward and P11_BUILD_TIMEOUT in seconds.
The ingress Host and OpenSandbox-Ingress-To header always come from the API.
Write stdout to a new JSONL file; input secrets remain in memory.
"""

import argparse
import base64
import datetime
from http.client import HTTPConnection, HTTPSConnection
import ipaddress
import json
import os
import re
import secrets
import struct
import subprocess
import time
import urllib.parse


NAMESPACE = "opensandbox-dataplane"
POOL = "firecracker-egress-pool"
KUBECTL = ["kubectl", "--context", "kind-fsb", "-n", NAMESPACE]
CONCEALED = {
    "accessToken", "x-access-token", "open-sandbox-api-key", "opensandbox-ingress-to",
    "authorization", "host", "endpoint", "publish", "manifestref", "image", "set-cookie",
    "cookie", "secretref", "publishsecretref", "location", "server", "via",
}
CONCEALED = {key.lower() for key in CONCEALED}
KNOWN_HEADERS = {
    "date", "content-type", "content-length", "transfer-encoding", "connection",
    "x-envd-version", "connect-protocol-version", "content-disposition",
}


def safe(value, key=""):
    if key.lower() in CONCEALED or key.lower() in {"message", "detail"} and isinstance(value, str):
        return "<redacted>"
    if isinstance(value, dict):
        return {k: safe(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [safe(v) for v in value]
    if isinstance(value, str):
        value = re.sub(r"(?:https?|s3|oci)://[^\s/]+", "<scheme-and-authority>", value)
        value = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "<address>", value)
    return value


def log(kind, **values):
    print(json.dumps({"utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                      "event": kind, **safe(values)}, ensure_ascii=True), flush=True)


def check(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def kube_get(resource, name=None, absent_ok=False):
    args = KUBECTL + ["get", resource] + ([name] if name else []) + ["-o", "json"]
    if absent_ok:
        args += ["--ignore-not-found=true"]
    result = subprocess.run(args, capture_output=True, timeout=40)
    check(result.returncode == 0, f"kubectl get {resource} failed (rc={result.returncode})")
    return json.loads(result.stdout) if result.stdout.strip() else None


def pool_guard():
    pool = kube_get("sandboxpools.sandbox.fast.io", POOL)
    capacity = pool["spec"]["capacity"]
    pods = [p for p in kube_get("pod")["items"]
            if p["metadata"]["name"].startswith(POOL + "-fastlet-")]
    check([capacity["poolMin"], capacity["poolMax"]] == [1, 1], "pool must already be fixed at 1/1")
    check(len(pods) == 1 and not pods[0]["metadata"].get("deletionTimestamp") and
          any(c["type"] == "Ready" and c["status"] == "True" for c in pods[0]["status"]["conditions"]),
          "expected exactly one Ready pool Fastlet")
    log("pool", poolMin=1, poolMax=1, readyFastlets=1)


def frames(data):
    values = []
    while data:
        check(len(data) >= 5, "truncated Connect header")
        flags, length = struct.unpack(">BI", data[:5])
        check(len(data) >= length + 5, "truncated Connect frame")
        values.append({"flags": flags, "body": json.loads(data[5:5 + length])})
        data = data[length + 5:]
    return values


def display_body(raw, content_type):
    if not raw:
        return ""
    if "application/connect+json" in content_type:
        return frames(raw)
    if "json" in content_type:
        return json.loads(raw)
    return raw.decode("utf-8", errors="replace")


def http(base, path, method="GET", obj=None, body=None, headers=None):
    url = urllib.parse.urlsplit(base)
    check(url.scheme in {"http", "https"} and url.hostname and not url.username and not url.password,
          "expected HTTP(S) host without credentials")
    hdrs = {"Host": url.netloc, "Accept-Encoding": "identity", **(headers or {})}
    if obj is not None:
        body = json.dumps(obj).encode()
        hdrs["Content-Type"] = "application/json"
    if body is not None:
        hdrs["Content-Length"] = str(len(body))
    out = HTTPSConnection if url.scheme == "https" else HTTPConnection
    conn = out(url.hostname, url.port, timeout=90)
    started = time.monotonic()
    try:
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        res_headers = {k.lower(): v for k, v in resp.getheaders()}
        status = resp.status
    finally:
        conn.close()
    document = display_body(raw, res_headers.get("content-type", ""))
    log("http", method=method, path=path, elapsedMs=round((time.monotonic()-started)*1000, 1),
        request={"headers": hdrs, "body": display_body(body, hdrs.get("Content-Type", ""))},
        response={"status": status, "headers": {k: (v if k in KNOWN_HEADERS else "<redacted>") for k,v in res_headers.items()},
                  "body": "<redacted error body>" if status >= 400 and isinstance(document, str) else document})
    return status, res_headers, document, raw


def run():
    base, key, image, publish, ca = (os.environ[k] for k in
        ["P11_API_URL", "P11_API_KEY", "P11_IMAGE", "P11_PUBLISH", "P11_EXPECT_CA"])
    check(ca in {"0", "1"}, "P11_EXPECT_CA must reflect the deployed configuration")
    pool_guard()
    def native(*args, **kwargs):
        return http(base, *args, headers={"OPEN-SANDBOX-API-KEY": key}, **kwargs)

    template_ids, sandbox_ids = [], []
    poll = lambda: time.sleep(2)
    run_label = "p11-" + secrets.token_hex(6)
    log("begin", run=run_label)
    input_template = {"image": image, "format": "native", "publish": publish,
                      "entrypoint": ["/usr/local/bin/envd", "-isnotfc", "-no-cgroups", "-verbose"],
                      "resourceLimits": {"cpu": "1", "memory": "512Mi", "disk": "4Gi"},
                      "metadata": {"p11-run": run_label}, "injectExecd": False}
    probe = f"cmd://curl -sf -o /dev/null http://{ipaddress.IPv4Address(0x7F000001)}:49983/health"
    try:
        st, _, data, _ = native("/v1/templates", "POST", obj=input_template)
        if isinstance(data, dict) and data.get("templateId"):
            template_ids.append(data["templateId"])
        check(st == 400 and "INVALID_PARAMETER" in json.dumps(data), "missing probe must return 400 INVALID_PARAMETER")
        readiness = {"warmupSeconds": 1, "probe": probe}
        started = time.monotonic()
        st, _, data, _ = native("/v1/templates", "POST", obj={**input_template, "readiness": readiness})
        if isinstance(data, dict) and data.get("templateId"):
            template_ids.append(data["templateId"])
        check(st == 201 and data.get("injectExecd") is False and template_ids, "template creation failed")
        tid = template_ids[-1]
        path = "/v1/templates/" + tid
        cr = kube_get("sandboxtemplates.sandbox.fast.io", tid)
        spec = cr["spec"]
        log("SandboxTemplate", apiVersion=cr["apiVersion"], name=cr["metadata"]["name"], spec=spec)
        check("execd" not in spec and "EXECD_INIT" not in [e["name"] for e in spec.get("envs", [])]
              and spec.get("indexKey") == tid and spec.get("entrypoint") == input_template["entrypoint"]
              and spec.get("readiness") == readiness, "unexpected CR projection")
        check(("egressMitmCertificate" in spec) == (ca == "1"), "CA projection differs from configured expectation")
        while True:
            st, _, data, _ = native(path)
            check(st == 200 and data.get("injectExecd") is False, "template readback failed")
            phase = data["status"]["phase"]
            if phase == "Succeeded":
                break
            check(phase != "Failed" and time.monotonic()-started < int(os.getenv("P11_BUILD_TIMEOUT", "900")),
                  "template failed or timed out")
            poll()
        log("template_succeeded", elapsedS=round(time.monotonic()-started, 3))
        started = time.monotonic()
        st, _, data, _ = native("/v1/sandboxes", "POST", obj={"templateId": tid, "timeout": 300, "metadata": {"p11-run": run_label}})
        if isinstance(data, dict) and data.get("id"):
            sandbox_ids.append(data["id"])
        check(st == 202 and sandbox_ids, "sandbox creation failed")
        sid = sandbox_ids[-1]
        path = "/v1/sandboxes/" + sid
        while True:
            st, _, data, _ = native(path)
            check(st == 200, "sandbox readback failed")
            phase = data["status"]["state"]
            if phase == "Running":
                break
            check(phase not in {"Failed", "Terminated"} and time.monotonic()-started < 150, "sandbox did not reach Running")
            poll()
        log("sandbox_running", elapsedS=round(time.monotonic()-started, 3))
        st, _, data, _ = native(path + "/endpoints/49983")
        check(st == 200, "endpoint lookup failed")
        route_headers = data["headers"]
        check(any(k.lower() == "opensandbox-ingress-to" and v for k,v in route_headers.items()), "missing route header")
        authority = data["endpoint"]
        ingress = os.getenv("P11_INGRESS_URL") or "http://" + authority
        guest_headers = {**route_headers, "Host": authority}
        token = secrets.token_urlsafe(32)
        delays = [0.25, 0.5, 1, 2, 3, 5]
        for attempt in range(len(delays) + 1):
            st, hdrs, _, _ = http(ingress, "/init", "POST", obj={"accessToken": token}, headers=guest_headers)
            if st != 503 or attempt == len(delays):
                break
            time.sleep(delays[attempt])
        check(st == 204 and hdrs.get("x-envd-version") == "0.8.0", "unexpected init status or version")
        st, _, _, _ = http(ingress, "/metrics", headers={**guest_headers, "X-Access-Token": secrets.token_urlsafe(32)})
        check(st == 401, "wrong token was not rejected")
        guest_headers["X-Access-Token"] = token
        msg = json.dumps({"process": {"cmd": "/bin/echo", "args": ["p11-native-ok"]}}).encode()
        st, _, stream, _ = http(ingress, "/process.Process/Start", "POST", body=struct.pack(">BI", 0, len(msg))+msg,
                                headers={**guest_headers, "Connect-Protocol-Version": "1", "Content-Type": "application/connect+json"})
        check(st == 200 and isinstance(stream, list) and stream[-1]["flags"] == 2 and "error" not in stream[-1]["body"],
              "Connect stream failed")
        events = [f["body"].get("event", {}) for f in stream]
        stdout = b"".join(base64.b64decode(e["data"]["stdout"]) for e in events if e.get("data", {}).get("stdout"))
        check(stdout == b"p11-native-ok\n" and any(e.get("end", {}).get("exitCode", 0) == 0 for e in events if "end" in e),
              "unexpected process output or exit status")
        filename = "/root/p11-native-probe.txt"
        payload = b"p11-native-file\n"
        boundary = "p11-native-boundary"
        multipart = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="probe.txt"\r\n'
                     'Content-Type: application/octet-stream\r\n\r\n').encode() + payload + f"\r\n--{boundary}--\r\n".encode()
        file_path = "/files?path=" + urllib.parse.quote(filename)
        st, _, _, _ = http(ingress, file_path, "POST", body=multipart,
                           headers={**guest_headers, "Content-Type": "multipart/form-data; boundary="+boundary})
        check(200 <= st < 300, "file upload failed")
        st, _, _, got = http(ingress, file_path, headers=guest_headers)
        check(st == 200 and got == payload, "file download differed")
        log("file_roundtrip", bytes=len(got), exactMatch=True)
    finally:
        errors = []
        for resource, cr_type, ids in [("sandboxes", "sandboxes.sandbox.fast.io", sandbox_ids),
                                       ("templates", "sandboxtemplates.sandbox.fast.io", template_ids)]:
            for obj_id in ids:
                try:
                    path = f"/v1/{resource}/{obj_id}"
                    code = native(path, "DELETE")[0]
                    check(code in {204, 404}, "unexpected DELETE response")
                    deadline = time.monotonic() + 120
                    while native(path)[0] != 404 or kube_get(cr_type, obj_id, absent_ok=True) is not None:
                        check(time.monotonic() < deadline, "resource still present after delete")
                        poll()
                    log("deleted", resource=resource, id=obj_id, nativeGet=404, crAbsent=True)
                except Exception as exc:
                    errors.append(type(exc).__name__)
                    log("cleanup_failure", resource=resource, id=obj_id, error=type(exc).__name__)
        check(not errors, "resource cleanup incomplete; inspect emitted IDs before rolling back")
    pool_guard()
    log("complete", run=run_label)


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    try:
        run()
    except Exception as exc:
        # Never stringify transport errors: they can include hostnames or signed headers.
        log("failure", error=type(exc).__name__, reason=str(exc) if type(exc) is RuntimeError else "<redacted>")
        raise SystemExit(1)
