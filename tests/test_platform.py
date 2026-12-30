import json
import unittest
from pathlib import Path
from unittest.mock import patch,call

from ci import promote
from deploy.render import render
from infra.aws.bindings import bindings

FLEET = json.loads(Path("deploy/fleet.json").read_text())
IMAGES = {name:"registry.invalid/"+name+"@sha256:"+"1"*64 for name in ("api","worker")}

def manifests(entry,images=IMAGES,cidr="10.0.8.0/24"):
    items = render(entry,images,"queue.invalid:6379",[cidr])["items"]
    return {(x["kind"],x["metadata"]["name"]):x for x in items}

class PlatformTests(unittest.TestCase):
    def test_all_stacks(self):
        for e in FLEET:
            docs = manifests(e)
            self.assertEqual(len(docs),18)
            for d in docs.values():
                self.assertEqual(d["metadata"]["namespace"],e["stack"])
            for name in IMAGES:
                pod = docs["Rollout",name]["spec"]["template"]["spec"]
                self.assertFalse(pod["automountServiceAccountToken"])
                self.assertTrue(pod["securityContext"]["runAsNonRoot"])
                container = pod["containers"][0]
                self.assertEqual(container["securityContext"]["capabilities"]["drop"],["ALL"])
                self.assertFalse(container["securityContext"]["allowPrivilegeEscalation"])
                self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
                self.assertIn(("PodDisruptionBudget",name),docs)
            self.assertGreater(docs["Rollout","worker"]["spec"]["template"]["spec"]["terminationGracePeriodSeconds"],60)
            self.assertEqual(docs["NetworkPolicy","isolate"]["spec"]["policyTypes"],["Ingress","Egress"])

    def test_reject_unsafe_input(self):
        bad = [{"region":"us-west-2"},{"region":"eu-west-2"},{"stack":"../../bad"},{"tier":"dedicated"}]
        for changes in bad:
            with self.assertRaises(ValueError):
                manifests({**FLEET[0],**changes})
        with self.assertRaises(ValueError):
            manifests(FLEET[0],{**IMAGES,"api":"app:latest"})
        with self.assertRaises(ValueError):
            manifests(FLEET[0],cidr="0.0.0.0/0")

    def test_release_privileges(self):
        rules = manifests(FLEET[0])["Role","release"]["rules"]
        self.assertEqual(rules,[{"apiGroups":["argoproj.io"],"resources":["rollouts"],
                         "resourceNames":["api","worker"],"verbs":["get","patch"]}])
        result = bindings("tenant-a","eu-west-1","role",dict(api="a",worker="w",scaler="s"))
        self.assertNotIn("dbbootstrap",json.dumps(result))
        self.assertEqual(len(result["items"]),5)

    def test_metric_gates_and_redis_auth(self):
        docs = manifests(FLEET[-1])
        gate = docs["AnalysisTemplate","api-health"]["spec"]["metrics"]
        self.assertTrue(all("len(result) == 1" in m["successCondition"] for m in gate))
        self.assertIn("0.0005",gate[1]["successCondition"])
        triggers=docs["ScaledObject","worker"]["spec"]["triggers"]
        self.assertEqual([a["type"] for a in triggers],["prometheus","redis"])
        self.assertEqual(triggers[1]["metadata"]["unsafeSsl"],"false")
        self.assertEqual(triggers[1]["authenticationRef"]["name"],"queue-depth")

    def test_halt_and_revert(self):
        with patch.object(promote,"verify",return_value={"stacks":["shared-eu","tenant-a"],"expires":10**11}), \
             patch.object(promote,"change",side_effect=["old",RuntimeError("red"),None]) as change:
            with self.assertRaises(RuntimeError):
                promote.promote("production",IMAGES,FLEET)
            self.assertEqual(change.call_args_list,[call("shared-eu","worker",IMAGES["worker"]),
                      call("shared-eu","api",IMAGES["api"]),call("shared-eu","worker","old")])

    def test_no_unsigned_deployment(self):
        with patch.object(promote,"verify",side_effect=RuntimeError("bad signature")), \
             patch.object(promote,"change") as change:
            with self.assertRaises(RuntimeError):
                promote.promote("production",IMAGES,FLEET)
            change.assert_not_called()

    def test_fleet_order(self):
        extra = [{**FLEET[-1],"stack":"later","ring":2},
                 {**FLEET[2],"stack":"de-shared","region":"eu-central-1"}]
        targets=promote.order(extra+list(reversed(FLEET)),"production")
        self.assertEqual([t["stack"] for t in targets],["shared-eu","tenant-a","later","de-shared"])
        with self.assertRaises(ValueError):
            promote.order(FLEET+FLEET,"dev")
