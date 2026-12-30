"""Two-target integration test. Only accepts disposable proof cluster contexts."""
import json
from pathlib import Path
import subprocess
import time

IMAGE = "docker.io/library/node@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400"
NS = "proof"
def kubectl(*args, body=None):
    return subprocess.check_output(["kubectl", "-n", NS, *args], text=True,
                                   input=json.dumps(body) if body else None, timeout=160).strip()

def create(kind, name, spec=None, api="v1", **kwargs):
    obj = {"apiVersion": api, "kind": kind, "metadata":{"name":name}, **kwargs}
    if spec is not None:
        obj["spec"] = spec
    print(kubectl("create", "-f", "-", body=obj), flush=True)

def pod(args):
    return {"automountServiceAccountToken":False,
            "securityContext":{"runAsNonRoot":True, "runAsUser":10001,
                               "seccompProfile":{"type":"RuntimeDefault"}},
            "volumes":[{"name":"code","configMap":{"name":"fixture"}}],
            "containers":[{"name":"node","image":IMAGE,"command":["node", *args],
                "securityContext":{"allowPrivilegeEscalation":False,"readOnlyRootFilesystem":True,
                                   "capabilities":{"drop":["ALL"]}},
                "resources":{"requests":{"cpu":"25m","memory":"48Mi"},
                             "limits":{"cpu":"1","memory":"192Mi"}},
                "volumeMounts":[{"name":"code","mountPath":"/lab","readOnly":True}]}]}

def deploy(revision):
    spec = pod(["/lab/fixture.mjs",revision])
    spec["containers"][0]["readinessProbe"] = {"httpGet":{"port":8080,"path":"/readyz"},"periodSeconds":2}
    labels = {"version":revision}
    create("Deployment",revision,{"replicas":2,"selector":{"matchLabels":labels},
           "template":{"metadata":{"labels":labels},"spec":spec}},"apps/v1")
    print(kubectl("rollout","status","deployment/"+revision,"--timeout=120s"))

def switch(revision):
    patch = {"spec":{"selector":{"version":revision}}}
    print(kubectl("patch","service","active","--type=merge","-p",json.dumps(patch),
                  "--as=system:serviceaccount:proof:switcher"), revision, flush=True)

def probe(name, seconds, transition=None):
    spec = pod(["/lab/traffic.mjs","active",str(seconds),"150"])
    spec.update(restartPolicy="Never",activeDeadlineSeconds=90)
    create("Pod",name,spec)
    if transition:
        kubectl("wait","--for=condition=Ready","pod/"+name,"--timeout=45s")
        time.sleep(3)
        switch(transition)
    kubectl("wait","--for=jsonpath={.status.phase}=Succeeded","pod/"+name,"--timeout=75s")
    metrics = json.loads(kubectl("logs",name))
    print(name,metrics,flush=True)
    return metrics

def main():
    context = kubectl("config","current-context")
    if context not in ("kind-proof","k3d-proof"):
        raise SystemExit("Use an isolated proof cluster")
    print(context)
    kubectl("create","namespace",NS)
    kubectl("label","namespace",NS,"pod-security.kubernetes.io/enforce=restricted")
    create("ConfigMap","fixture",data={f:Path("lab",f).read_text() for f in ["fixture.mjs","traffic.mjs"]})
    create("ServiceAccount","switcher",automountServiceAccountToken=False)
    rbac = "rbac.authorization.k8s.io"
    create("Role","switcher",api=rbac+"/v1",rules=[dict(apiGroups=[""],resources=["services"],
           resourceNames=["active"],verbs=["get","patch"])])
    create("RoleBinding","switcher",api=rbac+"/v1",
           roleRef=dict(apiGroup=rbac,kind="Role",name="switcher"),
           subjects=[dict(kind="ServiceAccount",name="switcher",namespace=NS)])
    for verb, resource in [("get","secrets"),("patch","service/other"),("create","pods")]:
        check = subprocess.run(["kubectl","auth","can-i",verb,resource,"-n",NS,
                                "--as=system:serviceaccount:proof:switcher"],
                               capture_output=True,text=True,timeout=15)
        assert check.returncode == 1 and check.stdout.strip() == "no", check
        print("Verified denial",verb,resource)
    for rev in ("blue","green","bad"):
        deploy(rev)
    create("Service","active",{"selector":{"version":"blue"},"ports":[{"port":8080}]})
    time.sleep(4)
    m = probe("transition",12,"green")
    assert set(m["counts"]) == {"blue","green"} and m["errors"] == 0 and m["p95_ms"] < 400
    switch("bad")
    try:
        time.sleep(2)
        result = probe("fault",3)
    except Exception:
        switch("green")
        raise
    if result["errors"]/result["sent"] >= .001 or result["p95_ms"] >= 400:
        print("Release gate failed. Automatically restoring green.")
        switch("green")
    else:
        raise RuntimeError("Expected the injected release to fail its gate")
    assert result["counts"].get("bad") and result["errors"] > 0
    time.sleep(3)
    recovered = probe("recovery",4)
    assert recovered["counts"] == {"green":600} and recovered["errors"] == 0
    print("PASS", context)

if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions are required")
    main()
