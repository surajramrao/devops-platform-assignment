"""Push only previously signed images to pre-installed Rollouts. Stop on first failure."""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from deploy.render import validate

def cmd(*args):
    return subprocess.check_output(args,text=True,timeout=60).strip()

def order(fleet,stage):
    for entry in fleet:
        validate(entry)
    if len({x["stack"] for x in fleet}) != len(fleet):
        raise ValueError("duplicate stack")
    batch = [x for x in fleet if x["stage"]==stage]
    if not batch or not any(x["ring"]==0 for x in batch):
        raise ValueError("shared gate missing")
    return sorted(batch,key=lambda x:(x["region"]!="eu-west-1",x["ring"],x["stack"]))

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

def change(stack, name, image):
    base = ["kubectl","--context",stack,"--namespace",stack,"--request-timeout=30s"]
    resource = "rollout.argoproj.io/"+name
    def read():
        return json.loads(cmd(*base,"get",resource,"-o","json"))
    current = read()
    path = "/spec/template/spec/containers/0"
    container = current["spec"]["template"]["spec"]["containers"][0]
    if container["name"] != name:
        raise ValueError("wrong target")
    old = container["image"]
    def patch(before,after):
        ops = [dict(op="test",path=path+"/name",value=name),
               dict(op="test",path=path+"/image",value=before),
               dict(op="replace",path=path+"/image",value=after)]
        return json.loads(cmd(*base,"patch",resource,"--type=json","-p",json.dumps(ops),"-o","json"))
    def ready(obj):
        status = obj.get("status",{})
        seen = str(status.get("observedGeneration")) == str(obj["metadata"]["generation"])
        return seen and status.get("phase") == "Healthy" and not status.get("abort")
    if not ready(current):
        raise RuntimeError("baseline is not healthy")
    if image == old:
        return
    def wait(expected):
        deadline = time.monotonic()+1200
        while time.monotonic()<deadline:
            obj = read()
            if obj["spec"]["template"]["spec"]["containers"][0]["image"] != expected:
                raise RuntimeError("concurrent release")
            if ready(obj):
                return
            if obj.get("status",{}).get("phase")=="Degraded":
                raise RuntimeError("analysis failed")
            time.sleep(10)
        raise TimeoutError("release deadline")
    print(stack,name,old,"->",image,flush=True)
    patch(old,image)
    try:
        wait(image)
    except Exception:
        # Argo aborts failed analyses. Restore desired state too, without overwriting another release.
        patch(image,old)
        print("Reverted desired image. Halt fleet and confirm stable traffic.",flush=True)
        raise
    return old

def promote(stage,release,fleet):
    targets = order(fleet,stage)
    approval = verify(release,stage)
    if [x["stack"] for x in targets] != approval["stacks"]:
        raise ValueError("fleet differs from approval")
    for target in targets:
        stack = target["stack"]
        previous = {}
        try:
            for name in ("worker","api"):
                if time.time() >= approval["expires"]:
                    raise ValueError("approval expired")
                previous[name] = change(stack,name,release[name])
        except Exception:
            if previous.get("worker"):
                change(stack,"worker",previous["worker"])
            raise

if __name__ == "__main__":
    stage, = sys.argv[1:]
    if stage not in ("dev","staging","production"):
        raise SystemExit("unknown environment")
    promote(stage,json.loads(Path("out/release.json").read_text()),
            json.loads(Path("deploy/fleet.json").read_text()))
