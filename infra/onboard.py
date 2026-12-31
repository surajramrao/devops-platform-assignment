"""Prepare or install the initial workloads on a reserved EU stack. No traffic switch."""
import argparse
import json
import subprocess
import time
from pathlib import Path

from ci.promote import cmd, order, verify
from deploy.render import render
from infra.aws.bindings import bindings


def prepare(target, outputs, release):
    ns, region = target["stack"], target["region"]
    platform = outputs["platform"]["value"]
    if platform["name"] != ns:
        raise ValueError("different Terraform stack")
    role = outputs["reader_role_arn"]["value"]
    account = role.split(":")[4]
    if not account.isdigit() or len(account) != 12:
        raise ValueError("missing AWS account")
    secrets = platform["secrets"]
    for name in ("api","worker","scaler"):
        expected = f"arn:aws:secretsmanager:{region}:{account}:secret:platform/{ns}/{name}-"
        if not secrets[name].startswith(expected):
            raise ValueError("wrong regional secret")
    if not platform["queue_host"].endswith(".cache.amazonaws.com"):
        raise ValueError("unexpected regional queue")
    store = bindings(ns,region,role,secrets)["items"]
    app = render(target, release, platform["queue_host"]+":6379", platform["data_cidrs"])["items"]
    config = [o for o in app if o["kind"] not in ("Deployment","ScaledObject")]
    workloads = [o for o in app if o["kind"] == "Deployment"]
    scalers = [o for o in app if o["kind"] == "ScaledObject"]
    for workload in workloads:
        name = workload["metadata"]["name"]
        workload["spec"]["replicas"] = 3 if name == "api" else 4
    return store, config, workloads, scalers


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stack")
    parser.add_argument("--install", action="store_true", help="create in a reserved empty namespace")
    args = parser.parse_args()
    fleet = json.loads(Path("deploy/fleet.json").read_text())
    target, = [t for t in fleet if t["stack"] == args.stack]
    stage = target["stage"]
    release = json.loads(Path("out/release.json").read_text())
    approval = verify(release,stage)
    if approval["targets"] != order(fleet,stage):
        raise ValueError("fleet is not approved")
    output = json.loads(cmd("terraform","-chdir=infra/aws","output","-json"))
    groups = prepare(target,output,release)
    base = ["kubectl","--context",args.stack,"-n",args.stack]
    endpoint = cmd(*base,"config","view","--minify","-o","jsonpath={.clusters[0].cluster.server}")
    if endpoint != approval["endpoints"][args.stack] or endpoint != output["cluster_endpoint"]["value"]:
        raise ValueError("wrong cluster endpoint")
    # The reserved namespace, restricted PSA, controllers, secrets and approval map come first.
    approved = json.loads(cmd(*base,"get","configmap","approved-images","-o","json"))["data"]
    if any(approved[name] != release[name] for name in ("api","worker")):
        raise ValueError("installer cannot approve new images")
    for group in groups:
        for obj in group:
            # Create only. Never overwrite an existing tenant or perform release updates here.
            if time.time() >= approval["expires"]:
                raise ValueError("installer approval expired")
            options = [] if args.install else ["--dry-run=server"]
            subprocess.run([*base,"create",*options,"-f","-"],input=json.dumps(obj),
                           check=True,text=True,timeout=60)
        if args.install and group is groups[0]:
            for name in ("api","worker","scaler"):
                cmd(*base,"wait","--for=condition=Ready","externalsecret/"+name+"-runtime","--timeout=45s")
    if args.install:
        for name in ("worker","api"):
            cmd(*base,"rollout","status","deployment/"+name,"--timeout=50s")
        print("Keep traffic closed until isolation, migration and smoke checks pass.")


if __name__ == "__main__":
    main()
