import json
import unittest
from pathlib import Path
from unittest.mock import patch,call,Mock

from ci import promote
from ci.metrics import Metrics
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
            self.assertEqual(len(docs),15)
            for d in docs.values():
                self.assertEqual(d["metadata"]["namespace"],e["stack"])
            for name in IMAGES:
                pod = docs["Deployment",name]["spec"]["template"]["spec"]
                self.assertFalse(pod["automountServiceAccountToken"])
                self.assertTrue(pod["securityContext"]["runAsNonRoot"])
                container = pod["containers"][0]
                self.assertEqual(container["securityContext"]["capabilities"]["drop"],["ALL"])
                self.assertFalse(container["securityContext"]["allowPrivilegeEscalation"])
                self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
                self.assertIn(("PodDisruptionBudget",name),docs)
            self.assertGreater(docs["Deployment","worker"]["spec"]["template"]["spec"]["terminationGracePeriodSeconds"],60)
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
        self.assertEqual(rules,[{"apiGroups":["apps"],"resources":["deployments"],
                         "resourceNames":["api","worker"],"verbs":["get","patch"]}])
        result = bindings("tenant-a","eu-west-1","role",dict(api="a",worker="w",scaler="s"))
        self.assertNotIn("dbbootstrap",json.dumps(result))
        self.assertEqual(len(result["items"]),5)

    def test_metric_gates_and_redis_auth(self):
        docs = manifests(FLEET[-1])
        for name in IMAGES:
            strategy = docs["Deployment",name]["spec"]["strategy"]
            self.assertEqual(strategy["type"],"RollingUpdate")
            self.assertEqual(strategy["rollingUpdate"]["maxUnavailable"],0)
            self.assertEqual(docs["ScaledObject",name]["spec"]["scaleTargetRef"]["kind"],"Deployment")
        triggers=docs["ScaledObject","worker"]["spec"]["triggers"]
        self.assertEqual([a["type"] for a in triggers],["prometheus","redis"])
        self.assertEqual(triggers[1]["metadata"]["unsafeSsl"],"false")
        self.assertEqual(triggers[1]["authenticationRef"]["name"],"queue-depth")

    def test_halt_and_revert(self):
        approval = {"targets":FLEET[2:],"expires":10**11,"endpoints":{"shared-eu":"https://test"}}
        gate = Mock()
        with patch.object(promote,"verify",return_value=approval), patch.object(promote,"cmd",return_value="https://test"), \
             patch.object(promote,"Metrics",return_value=gate), \
             patch.object(promote,"change",side_effect=["old",RuntimeError("red"),None]) as change:
            with self.assertRaises(RuntimeError):
                promote.promote("production",IMAGES,FLEET)
            self.assertEqual(change.call_args_list,[call("shared-eu","worker",IMAGES["worker"],gate),
                      call("shared-eu","api",IMAGES["api"],gate),
                      call("shared-eu","worker","old",gate,restore_from=IMAGES["worker"])])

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

    def test_wrong_region_wave(self):
        with self.assertRaises(ValueError):
            promote.order([{**FLEET[2],"region":"eu-central-1"}, FLEET[3]], "production")
        with self.assertRaises(ValueError):
            promote.order([FLEET[2], {**FLEET[3],"region":"eu-central-1"}], "production")

    def test_destination_bound_to_signature(self):
        changed = [FLEET[2], {**FLEET[3],"ring":2}]
        with patch.object(promote,"verify",return_value={"targets":FLEET[2:]}), patch.object(promote,"cmd") as cmd:
            with self.assertRaises(ValueError):
                promote.promote("production",IMAGES,changed)
            cmd.assert_not_called()

    def test_live_failures_cannot_be_diluted(self):
        gate = object.__new__(Metrics)
        gate.stack, gate.limit = "shared-eu", .001
        def sample(series, labels):
            if 'traffic="live"' in labels:
                return {"api_requests_2m":500,"api_error_ratio_2m":1/500,"api_p95_seconds_2m":.2}[series]
            return {"api_requests_2m":1500,"api_error_ratio_2m":1/1500,"api_p95_seconds_2m":.2}[series]
        gate.sample = sample
        with self.assertRaises(RuntimeError):
            gate("api",IMAGES["api"],"release")

    def test_long_job_gate(self):
        gate = object.__new__(Metrics)
        gate.stack = "tenant-a"
        gate.sample = Mock(side_effect=[0,45,1, 0,45,0, 1,45,5])
        gate("worker",IMAGES["worker"],"release")
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                gate("worker",IMAGES["worker"],"release")

    def test_metrics_fail_closed(self):
        gate = object.__new__(Metrics)
        gate.url = "https://metrics.invalid"
        gate.opener = Mock()
        from io import BytesIO
        for data in ([], [{"value":[1,"NaN"]}], [{"value":[1,"1"]}]*2):
            gate.opener.open.return_value = BytesIO(json.dumps({"status":"success","data":{"result":data}}).encode())
            with patch.object(Path, "read_text", return_value="test"), self.assertRaises(RuntimeError):
                gate.sample("api_requests_2m",'stack="tenant-a"')

    def check_recovery(self, timeout):
        old = "old"
        def obj(image):
            return json.dumps({"metadata":{"uid":"abc","generation":1},
                "spec":{"replicas":1,"template":{"spec":{"containers":[{"image":image,"name":"api"}]}}},
                "status":{"observedGeneration":1,"updatedReplicas":1,"availableReplicas":1,"readyReplicas":1,"replicas":1}})
        steps = [obj(old),TimeoutError() if timeout else "accepted"]
        if not timeout:
            steps.append(obj("new"))
        run = Mock(side_effect=steps+[obj("new"),"reverted",obj(old),obj(old),obj(old)])
        def evaluate(name, image, phase):
            if image == "new":
                raise RuntimeError("unhealthy")
        gate = Mock(side_effect=evaluate)
        with self.assertRaises(TimeoutError if timeout else RuntimeError):
            promote.change("shared-eu","api","new",gate,run=run,poll=0,warmup=0,interval=0)
        self.assertEqual([call("api",old,"recovery")]*3, gate.call_args_list[-3:])
        self.assertEqual(sum("patch" in c.args for c in run.call_args_list),2)

    def test_bad_release_checks_recovery(self):
        self.check_recovery(False)

    def test_patch_timeout_reads_actual_state(self):
        self.check_recovery(True)

    def test_prepared_tenant_cannot_cross_regions(self):
        from infra.onboard import prepare
        account = "111111111111"
        prefix = "arn:aws:secretsmanager:eu-west-1:"+account+":secret:platform/tenant-a/"
        data = dict(name="tenant-a",data_cidrs=["10.1.160.0/24"],queue_host="queue.cache.amazonaws.com",
                    secrets={name:prefix+name+"-abcdef" for name in ("api","worker","scaler")})
        outputs = {"platform":{"value":data},"reader_role_arn":{"value":"arn:aws:iam::"+account+":role/reader"}}
        groups = prepare(FLEET[-1],outputs,IMAGES)
        self.assertEqual([len(g) for g in groups],[5,11,2,2])
        self.assertEqual([d["spec"]["replicas"] for d in groups[2]],[3,4])
        data["secrets"]["api"] = data["secrets"]["api"].replace("eu-west-1","us-west-2")
        with self.assertRaises(ValueError):
            prepare(FLEET[-1],outputs,IMAGES)
