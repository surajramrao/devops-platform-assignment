"""Push only previously signed images to existing Deployments. Stop on first failure."""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from deploy.render import validate
from ci.metrics import Metrics

def cmd(*args):
    return subprocess.check_output(args,text=True,timeout=60).strip()

def order(fleet,stage):
    for entry in fleet:
        validate(entry)
    if len({x["stack"] for x in fleet}) != len(fleet):
        raise ValueError("duplicate stack")
    batch = [x for x in fleet if x["stage"]==stage]
    regions = ("eu-west-1", "eu-central-1")
    for region in {x["region"] for x in batch} | {regions[0]}:
        if not any(x["region"] == region and x["tier"] == "shared" for x in batch):
            raise ValueError("shared gate missing for " + region)
    return sorted(batch,key=lambda x:(regions.index(x["region"]),x["ring"],x["stack"]))

def verify(release,stage):
    registry = os.environ["REGISTRY"]
    if not re.fullmatch(r"[0-9]{12}\.dkr\.ecr\.(eu-west-1|eu-central-1)\.amazonaws\.com",registry):
        raise ValueError("unapproved registry")
    rekor = os.environ["REKOR_URL"]
    if not re.fullmatch(r"https://[a-z0-9.-]+",rekor):
        raise ValueError("require the regional HTTPS log")
    for name in ("api","worker"):
        image = release[name]
        if not re.fullmatch(re.escape(registry+"/"+name)+r"@sha256:[0-9a-f]{64}",image):
            raise ValueError("incorrect repository or digest")
        # Private KMS key trust. No public transparency service receives release metadata.
        cmd("cosign","verify","--key","/trust/release.pub","--rekor-url",rekor,image)
    # Independent approval binds the exact pair to the stage and migration contract.
    policy = Path("/approvals") / stage
    cmd("openssl","dgst","-sha256","-verify","/trust/change.pub","-signature",
        str(policy/"approval.sig"),str(policy/"approval.json"))
    approval = json.loads((policy/"approval.json").read_text())
    if (approval.get("release") != release or approval.get("stage") != stage or
            approval.get("schema") != "old-and-new-compatible" or
            approval.get("queue") != "ack-retry-idempotent" or
            approval.get("startup") != "safe" or approval.get("expires",0) <= time.time()):
        raise ValueError("unapproved release or unsafe migration")
    return approval

def healthy(obj):
    spec, status = obj["spec"], obj.get("status", {})
    desired = spec.get("replicas", 1)
    return (not spec.get("paused") and desired > 0
            and status.get("observedGeneration", 0) >= obj["metadata"]["generation"]
            and all(status.get(k, 0) == desired for k in
                    ("updatedReplicas", "availableReplicas", "readyReplicas", "replicas")))


def change(stack, name, image, gate, *, run=cmd, restore_from=None, poll=10, warmup=120, interval=30):
    """Return the previous image only after the new revision passes its gates."""
    base = ["kubectl", "--context", stack, "--namespace", stack, "--request-timeout=30s"]
    resource = "deployment/" + name
    path = "/spec/template/spec/containers/0"

    def read():
        return json.loads(run(*base, "get", resource, "-o", "json"))

    first = read()
    uid = first["metadata"]["uid"]

    def current(obj):
        containers = obj["spec"]["template"]["spec"]["containers"]
        if obj["metadata"]["uid"] != uid or len(containers) != 1 or containers[0]["name"] != name:
            raise RuntimeError("deployment identity changed")
        return containers[0]["image"]

    def patch(before, after):
        ops = [dict(op="test", path="/metadata/uid", value=uid),
               dict(op="test", path=path+"/name", value=name),
               dict(op="test", path=path+"/image", value=before),
               dict(op="replace", path=path+"/image", value=after)]
        run(*base, "patch", resource, "--type=json", "-p", json.dumps(ops), "-o", "name")

    def wait(expected, phase):
        start = time.monotonic()
        ready_since, last, samples = None, None, 0
        while time.monotonic() - start < 2400:
            obj = read()
            if current(obj) != expected:
                raise RuntimeError("concurrent image change")
            now = time.monotonic()
            status = obj.get("status", {})
            observed = status.get("observedGeneration", 0) >= obj["metadata"]["generation"]
            if observed and any(c["type"] == "Progressing" and c["status"] == "False"
                                for c in status.get("conditions", [])):
                raise RuntimeError("deployment stopped progressing")
            if healthy(obj):
                if ready_since is None:
                    ready_since = now
            else:
                ready_since, samples, last = None, 0, None
            if ready_since is not None and now - ready_since >= warmup:
                if last is None or now - last >= interval:
                    gate(name, expected, phase)
                    samples += 1
                    last = now
                    if samples == 3:
                        return
            elif phase == "release" and now - start >= min(60, warmup):
                gate(name, expected, "during")
            time.sleep(poll)
        raise TimeoutError("deployment exceeded release window")

    old = current(first)
    if restore_from is not None:
        if old != restore_from:
            raise RuntimeError("worker image changed before recovery")
        try:
            patch(old, image)
        except Exception:
            if current(read()) != image:
                raise
        wait(image, "recovery")
        print("Verified recovery", stack, name, image, flush=True)
        return
    if not healthy(first):
        raise RuntimeError("baseline is not healthy")
    gate(name, old, "baseline")
    if image == old:
        return
    print(stack, name, old, "->", image, flush=True)
    try:
        patch(old, image)
        wait(image, "release")
    except Exception:
        # A timeout can occur after Kubernetes accepted a patch. Check actual state first.
        try:
            actual = current(read())
            if actual == image:
                try:
                    patch(image, old)
                except Exception:
                    if current(read()) != old:
                        raise
            elif actual != old:
                raise RuntimeError("refusing to overwrite another release")
            wait(old, "recovery")
            print("Verified recovery", stack, name, old, flush=True)
        except Exception as recovery:
            raise RuntimeError("recovery unverified, freeze fleet and investigate") from recovery
        raise
    return old


def promote(stage, release, fleet):
    targets = order(fleet, stage)
    approval = verify(release, stage)
    if targets != approval["targets"]:
        raise ValueError("fleet differs from signed destinations")
    for target in targets:
        stack = target["stack"]
        endpoint = cmd("kubectl", "--context", stack, "config", "view", "--minify",
                       "-o", "jsonpath={.clusters[0].cluster.server}")
        if not endpoint.startswith("https://") or approval["endpoints"][stack] != endpoint:
            raise ValueError("cluster differs from approval")
        gate = Metrics(target)
        previous = {}
        try:
            for name in ("worker", "api"):
                if time.time() >= approval["expires"]:
                    raise ValueError("approval expired")
                previous[name] = change(stack, name, release[name], gate)
        except Exception:
            if previous.get("worker"):
                change(stack, "worker", previous["worker"], gate, restore_from=release["worker"])
            raise


if __name__ == "__main__":
    stage, = sys.argv[1:]
    if stage not in ("dev", "staging", "production"):
        raise SystemExit("unknown environment")
    promote(stage, json.loads(Path("out/release.json").read_text()),
            json.loads(Path("deploy/fleet.json").read_text()))
