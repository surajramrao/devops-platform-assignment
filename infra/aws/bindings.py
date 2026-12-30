"""Generate the regional secret store after the operator and namespace exist."""
import json
import sys

def bindings(stack, region, role, secrets):
    meta = lambda name: dict(namespace=stack,name=name)
    provider = dict(service="SecretsManager",region=region,
                    auth={"jwt":{"serviceAccountRef":{"name":"secret-reader"}}})
    objects = [dict(apiVersion="v1",kind="ServiceAccount",
                    metadata={**meta("secret-reader"),"annotations":{"eks.amazonaws.com/role-arn":role}},
                    automountServiceAccountToken=False),
               dict(apiVersion="external-secrets.io/v1",kind="SecretStore",metadata=meta("regional"),
                    spec={"provider":{"aws":provider}})]
    for component in ["api","worker","scaler"]:
        name = component+"-runtime"
        spec = {"refreshInterval":"15m","secretStoreRef":{"name":"regional","kind":"SecretStore"},
                "target":{"name":name,"creationPolicy":"Owner"},
                "dataFrom":[{"extract":{"key":secrets[component]}}]}
        objects.append(dict(apiVersion="external-secrets.io/v1",kind="ExternalSecret",metadata=meta(name),spec=spec))
    return {"apiVersion":"v1","kind":"List","items":objects}

if __name__ == "__main__":
    output = json.load(sys.stdin)
    platform = output["platform"]["value"]
    region = platform["secrets"]["api"].split(":")[3]
    if region not in ("eu-west-1","eu-central-1"):
        raise ValueError("unsupported region")
    print(json.dumps(bindings(platform["name"], region, output["reader_role_arn"]["value"],
                              platform["secrets"]),indent=2))
