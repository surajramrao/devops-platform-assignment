"""Two disposable clusters, three pinned fixtures, one native Deployment and the real release loop."""
import json
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ci.promote import change
from deploy.admission import policies
from deploy.render import release_access, strategy

V1 = "docker.io/library/node@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400"
V2 = "docker.io/library/node@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f"
BAD = "docker.io/library/node@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33"
IDENTITY = ["--as=proof-release","--as-group=release-proof","--as-group=system:authenticated"]


def kubectl(*args, body=None):
    return subprocess.check_output(["kubectl","-n","proof",*args], text=True,
        input=json.dumps(body) if body else None, timeout=160).strip()


def create(kind, name, spec=None, api="v1", **kwargs):
    obj = {"apiVersion":api,"kind":kind,"metadata":{"name":name},**kwargs}
    if spec is not None:
        obj["spec"] = spec
    print(kubectl("create","-f","-",body=obj), flush=True)


def pod(file, args, name):
    return {"automountServiceAccountToken":False,
            "securityContext":{"runAsNonRoot":True, "runAsUser":10001,
                               "seccompProfile":{"type":"RuntimeDefault"}},
            "volumes":[{"name":"code","configMap":{"name":"fixture"}}],
            "containers":[{"name":name,"image":V1,"command":["node", "/lab/"+file, *args],
                "securityContext":{"allowPrivilegeEscalation":False,"readOnlyRootFilesystem":True,
                                   "capabilities":{"drop":["ALL"]}},
                "resources":{"requests":{"cpu":"25m","memory":"48Mi"},
                             "limits":{"cpu":"1","memory":"192Mi"}},
                "volumeMounts":[{"name":"code","mountPath":"/lab","readOnly":True}]}]}


def controls():
    schema = json.loads(kubectl("get","--raw","/openapi/v2"))
    policy = policies(schema)
    print(kubectl("apply","-f","-",body=policy))
    for access in release_access("proof"):
        kubectl("create","-f","-",body=access)
    for verb, resource in [("get","secrets"),("patch","deployment/other"),("create","pods"),
                           ("patch","configmap/approved-images")]:
        check = subprocess.run(["kubectl","auth","can-i",verb,resource,"-n","proof",*IDENTITY],
                               capture_output=True,text=True,timeout=15)
        assert check.returncode == 1 and check.stdout.strip() == "no", check
        print("Verified denial",verb,resource)
    create("ConfigMap","approved-images",data={"api":V2,"api-previous":V1})
    time.sleep(4)
    for path, value, message in [
            ("/spec/replicas", 7, "cannot change spec.replicas"),
            ("/spec/template/spec/containers/0/image", BAD, "outside the approved"),
            ("/spec/template/spec/containers/0/command", ["node","-v"], "cannot change")]:
        result = subprocess.run(["kubectl","-n","proof",*IDENTITY,"patch","deployment/api",
                "--dry-run=server","--type=json","-p",json.dumps([dict(op="replace",path=path,value=value)])],
                capture_output=True,text=True,timeout=20)
        assert result.returncode and message in result.stderr, result
        print("Verified admission denial",path)


def release_cmd(*args):
    # The production context equals the stack name. Disposable contexts have a provider prefix.
    args = list(args)
    args[args.index("--context")+1] = kubectl("config","current-context")
    return subprocess.check_output([*args,*IDENTITY], text=True,timeout=45)


def latest():
    return json.loads(kubectl("logs","traffic","--tail=1"))


def run():
    context = kubectl("config","current-context")
    if context not in ("kind-proof","k3d-proof"):
        raise SystemExit("Use an isolated proof cluster")
    print(context)
    kubectl("create","namespace","proof")
    kubectl("label","namespace","proof","pod-security.kubernetes.io/enforce=restricted")
    create("ConfigMap","fixture",data={f:Path("lab",f).read_text() for f in ["fixture.mjs","traffic.mjs"]})
    labels = {"app":"api"}
    spec = pod("fixture.mjs",["rolling-lab"],"api")
    spec["containers"][0].update(readinessProbe={"httpGet":{"port":8080,"path":"/readyz"},"periodSeconds":1},
                                 lifecycle={"preStop":{"sleep":{"seconds":5}}})
    create("Deployment","api",{"replicas":3,"strategy":strategy("api"),"minReadySeconds":3,
           "selector":{"matchLabels":labels},"template":{"metadata":{"labels":labels},"spec":spec}},"apps/v1")
    create("Service","api",{"selector":labels,"ports":[{"port":8080}]})
    print(kubectl("rollout","status","deployment/api","--timeout=120s"))
    controls()
    create("Pod","traffic",dict(pod("traffic.mjs",[],"traffic"),restartPolicy="Never",activeDeadlineSeconds=320))
    kubectl("wait","--for=condition=Ready","pod/traffic","--timeout=45s")
    time.sleep(4)

    def gate(name, image, phase):
        point = latest()
        stage = {V1:"v1", V2:"v2", BAD:"bad"}[image]
        print("Gate", phase, stage, point, flush=True)
        if point["counts"].get("bad",0) and phase != "recovery":
            raise RuntimeError("injected 503s")
        if phase != "during":
            assert point["window"].get(stage,0) > 50 and len(point["window"]) == 1
            assert point["p95_ms"] < 400

    def roll(image):
        return change("proof","api",image,gate,run=release_cmd,poll=1,warmup=4,interval=1)

    try:
        assert roll(V2) == V1
        good = latest()
        snapshots = [json.loads(row) for row in kubectl("logs","traffic").splitlines()]
        assert good["errors"] == 0 and set(good["counts"]) == {"v1","v2"}
        assert any(len(p["window"]) == 2 for p in snapshots)
        assert all(p["p95_ms"] is not None and p["p95_ms"] < 400 for p in snapshots)
        print("Healthy rolling update", good, "max_1s_p95_ms", max(p["p95_ms"] for p in snapshots))
        # Only the isolated test installer switches the approved pair. The release user cannot.
        kubectl("patch","configmap","approved-images","--type=merge","-p",
                json.dumps({"data":{"api":BAD,"api-previous":V2}}))
        time.sleep(3)
        try:
            roll(BAD)
        except RuntimeError as exc:
            if str(exc) != "injected 503s":
                raise
        else:
            raise RuntimeError("fault went undetected")
        before = latest()
        time.sleep(5)
        after = latest()
        recovered = after["total"] - before["total"]
        assert after["errors"] == before["errors"] and after["counts"]["bad"] > 0
        assert recovered >= 500 and after["counts"]["v2"] - before["counts"]["v2"] == recovered
        print("Recovery sample", recovered, "errors=0", "injected_503s", after["counts"]["bad"])
    finally:
        kubectl("delete","pod","traffic","--wait=false")

    # Measure the real Service independently of the rolling fault injection window.
    create("Pod","burst",dict(pod("traffic.mjs",["peak"],"burst"),restartPolicy="Never",activeDeadlineSeconds=60))
    kubectl("wait","--for=jsonpath={.status.phase}=Succeeded","pod/burst","--timeout=75s")
    peak = json.loads(kubectl("logs","burst"))
    print("Service peak",peak)
    assert peak["counts"] == {"v2":45000} and peak["errors"] == 0
    assert peak["rps"] >= 0.99 * 2250 and peak["p95_ms"] < 400
    print("PASS",context)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions are required")
    run()
