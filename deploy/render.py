"""Portable application manifests. Emit JSON List for kubectl. No cloud SDK."""
import argparse
import ipaddress
import json
import re

ARGO = "argoproj.io/v1alpha1"
KEDA = "keda.sh/v1alpha1"
PROM = "http://prometheus.monitoring.svc:9090"
TARGETS = ["api","worker"]

def validate(entry):
    name = entry["stack"]
    if not re.fullmatch("[a-z][a-z0-9-]{1,22}[a-z0-9]", name) or "--" in name:
        raise ValueError("invalid stack")
    if entry["region"] not in ("eu-west-1","eu-central-1"):
        raise ValueError("destination outside the EU allowlist")
    if (entry["stage"] not in ("dev","staging","production") or
        entry["tier"] not in ("shared","dedicated") or type(entry["ring"]) is not int or
        entry["ring"] < 0 or (entry["tier"] == "shared") != (entry["ring"] == 0)):
        raise ValueError("invalid stage, tier or rollout ring")

def analysis(ns, name, tier):
    # Recording rules must preserve the pod template hash and stack. Empty vectors fail.
    labels = 'stack="' + ns + '",revision="{{args.rev}}"'
    threshold = "0.0005" if tier == "dedicated" else "0.001"
    checks = ([("requests","api_requests_2m",">= 500"),("errors","api_error_ratio_2m","< "+threshold),
               ("latency","api_p95_seconds_2m","< 0.4")] if name == "api" else
              [("receipts","worker_receipts_2m",">= 10"),("failures","worker_failures_2m","== 0"),
               ("oldest","queue_oldest_seconds","< 120")])
    metrics = []
    for metric, series, comparison in checks:
        match = labels if metric != "oldest" else 'stack="'+ns+'"'
        query = "platform:"+series+"{"+match+"}"
        metrics.append(dict(name=metric, interval="30s", initialDelay="120s", count=3,
            failureLimit=0, consecutiveErrorLimit=1,
            successCondition="len(result) == 1 && !isNaN(result[0]) && !isInf(result[0]) && result[0] "+comparison,
            provider={"prometheus":{"address":PROM,"query":query}}))
    return {"args":[{"name":"rev"}],"metrics":metrics}

def strategy(name):
    check = {"templates":[{"templateName":name+"-health"}],
             "args":[{"name":"rev","valueFrom":{"podTemplateHashValue":"Latest"}}]}
    if name == "api":
        return {"blueGreen":{"activeService":"api","previewService":"preview",
                             "autoPromotionEnabled":True,"prePromotionAnalysis":check,
                             "postPromotionAnalysis":check}}
    steps = []
    for fraction in [10,50,100]:
        steps.extend([{"setWeight":fraction},{"analysis":check}])
    return {"canary":{"maxUnavailable":0,"maxSurge":"20%","steps":steps}}

def template(ns, name, image):
    if not re.fullmatch(r"[a-z0-9.-]+(?::[0-9]+)?/[a-z0-9./_-]+@sha256:[a-f0-9]{64}", image):
        raise ValueError("a registry path and immutable sha256 digest are required")
    api = name == "api"
    resources = {"requests":{"memory":"256Mi","cpu":"500m" if api else "100m"},
                 "limits":{"memory":"512Mi","cpu":"1"}}
    container = dict(name=name, image=image, resources=resources, imagePullPolicy="IfNotPresent",
                     envFrom=[{"secretRef":{"name":name+"-runtime"}}],
                     securityContext={"allowPrivilegeEscalation":False,"readOnlyRootFilesystem":True,
                                      "capabilities":{"drop":["ALL"]}},
                     volumeMounts=[{"name":"tmp","mountPath":"/tmp"}])
    if api:
        for key,path,period,failures in [("startup","/healthz",3,40),("liveness","/healthz",10,3),
                                         ("readiness","/readyz",3,2)]:
            container[key+"Probe"] = dict(httpGet=dict(path=path,port=8080),periodSeconds=period,
                                          timeoutSeconds=2,failureThreshold=failures)
        container["ports"] = [{"name":"http","containerPort":8080}]
        container["lifecycle"] = {"preStop":{"sleep":{"seconds":10}}}
    labels = {"app":name,"stack":ns}
    spec = dict(serviceAccountName=name, automountServiceAccountToken=False,
                terminationGracePeriodSeconds=60 if api else 100,
                securityContext={"runAsNonRoot":True,"seccompProfile":{"type":"RuntimeDefault"}},
                containers=[container],volumes=[{"name":"tmp","emptyDir":{"sizeLimit":"64Mi"}}],
                topologySpreadConstraints=[dict(maxSkew=1,topologyKey=key,whenUnsatisfiable="ScheduleAnyway",
                      labelSelector={"matchLabels":labels}) for key in ["topology.kubernetes.io/zone","kubernetes.io/hostname"]])
    return {"metadata":{"labels":labels},"spec":spec}

def scaler(ns, name, address):
    api = name == "api"
    # KEDA uses the largest desired count. Count arrivals as well as pending work.
    series = "edge_rps" if api else "jobs_per_second"
    query = 'platform:'+series+'{stack="'+ns+'"}'
    triggers = [dict(type="prometheus",metadata={"serverAddress":PROM,"query":query,
                "threshold":"50" if api else "0.01333","ignoreNullValues":"false"})]
    if not api:
        triggers.append(dict(type="redis",metadata={"address":address,"listName":ns+":jobs",
            "listLength":"1","enableTLS":"true","unsafeSsl":"false"},
            authenticationRef={"name":"queue-depth"}))
    return {"scaleTargetRef":dict(apiVersion=ARGO,kind="Rollout",name=name),
            "minReplicaCount":3 if api else 4,"maxReplicaCount":68 if api else 630,
            "pollingInterval":10,"triggers":triggers,
            "advanced":{"horizontalPodAutoscalerConfig":{"behavior":{
                "scaleUp":{"stabilizationWindowSeconds":0,"policies":[{"type":"Pods","value":630,"periodSeconds":15}]},
                "scaleDown":{"stabilizationWindowSeconds":90,"policies":[{"type":"Percent","value":50,"periodSeconds":15}]}
            }}}}

def render(entry, images, address, cidrs):
    validate(entry)
    ns, tier = entry["stack"], entry["tier"]
    if not re.fullmatch("[a-z0-9.-]+:6379",address) or not cidrs:
        raise ValueError("supply a queue endpoint and private data subnets")
    data = []
    for block in cidrs:
        net = ipaddress.ip_network(block)
        if net.prefixlen < 24 or net.version != 4 or not net.subnet_of(ipaddress.ip_network("10.0.0.0/8")):
            raise ValueError("expected an isolated private /24 or narrower subnet")
        data.append({"ipBlock":{"cidr":block}})
    items = []
    def add(version,kind,name,**fields):
        items.append(dict(apiVersion=version,kind=kind,metadata={"name":name,"namespace":ns},**fields))
    def peers(namespace,app):
        return [{"namespaceSelector":{"matchLabels":{"kubernetes.io/metadata.name":namespace}},
                 "podSelector":{"matchLabels":{"app":app}}}]
    def ports(number,proto="TCP"):
        return {"protocol":proto,"port":number}
    netpol = "networking.k8s.io/v1"
    add(netpol,"NetworkPolicy","isolate",spec=dict(podSelector={},policyTypes=["Ingress","Egress"]))
    for name in TARGETS:
        api = name=="api"
        pod = template(ns,name,images[name])
        select = {"matchLabels":pod["metadata"]["labels"]}
        add("v1","ServiceAccount",name,automountServiceAccountToken=False)
        add("policy/v1","PodDisruptionBudget",name,spec={"selector":select,"maxUnavailable":1})
        inbound = [{"from":peers("monitoring","prometheus")+peers("edge","gateway")+peers("edge","prober"),
                    "ports":[ports(8080)]}] if api else []
        egress = [{"to":peers("kube-system","kube-dns"),"ports":[ports(53),ports(53,"UDP")]},
                  {"to":data,"ports":[ports(6379)]},
                  {"to":peers("pool","pgbouncer"),"ports":[ports(6432)]}]
        egress[0]["to"][0]["podSelector"] = {"matchLabels":{"k8s-app":"kube-dns"}}
        add(netpol,"NetworkPolicy",name,spec=dict(podSelector=select,policyTypes=["Ingress","Egress"],
                                                  ingress=inbound,egress=egress))
        add(ARGO,"AnalysisTemplate",name+"-health",spec=analysis(ns,name,tier))
        add(ARGO,"Rollout",name,spec=dict(selector=select,template=pod,strategy=strategy(name),
              minReadySeconds=10,progressDeadlineSeconds=900,progressDeadlineAbort=True,revisionHistoryLimit=3))
        add(KEDA,"ScaledObject",name,spec=scaler(ns,name,address))
    for service in ("api","preview"):
        add("v1","Service",service,spec=dict(selector={"app":"api","stack":ns},
            ports=[{"name":"http","port":8080,"targetPort":"http"}]))
    add(KEDA,"TriggerAuthentication","queue-depth",spec={"secretTargetRef":[
        {"parameter":key,"name":"scaler-runtime","key":key} for key in ("username","password")]})
    rbac = "rbac.authorization.k8s.io"
    add(rbac+"/v1","Role","release",rules=[dict(apiGroups=["argoproj.io"],resources=["rollouts"],
                                               resourceNames=TARGETS,verbs=["get","patch"])])
    add(rbac+"/v1","RoleBinding","release",roleRef=dict(apiGroup=rbac,kind="Role",name="release"),
        subjects=[dict(apiGroup=rbac,kind="Group",name="release-"+ns)])
    return dict(apiVersion="v1",kind="List",items=items)

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("stack")
    p.add_argument("api")
    p.add_argument("worker")
    p.add_argument("redis")
    p.add_argument("cidrs",nargs="+")
    args = p.parse_args()
    with open("deploy/fleet.json") as src:
        stack, = [row for row in json.load(src) if row["stack"]==args.stack]
    print(json.dumps(render(stack,{"api":args.api,"worker":args.worker},args.redis,args.cidrs), indent=2))
