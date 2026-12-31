"""Generate native admission checks from the target cluster's served Deployment schema."""
import json
import re
import sys

VERSION = "admissionregistration.k8s.io/v1"
NAME = "image-only.platform.local"


def policies(schema):
    # Compare every sibling down to the one replaceable leaf. Regenerate on K8s upgrades.
    checks = []
    for model, path, exception in [
        ("apps.v1.DeploymentSpec", "spec", "template"),
        ("core.v1.PodTemplateSpec", "spec.template", "spec"),
        ("core.v1.PodSpec", "spec.template.spec", "containers"),
        ("core.v1.Container", "spec.template.spec.containers[0]", "image"),
    ]:
        fields = schema["definitions"]["io.k8s.api." + model]["properties"]
        if exception not in fields:
            raise ValueError("unexpected schema " + model)
        for field in sorted(set(fields) - {exception}):
            if not re.fullmatch("[A-Za-z][A-Za-z0-9]*", field):
                raise ValueError("unsupported CEL field " + field)
            checks.append(path + "." + field)
    checks.extend("metadata." + field for field in ("labels", "annotations", "ownerReferences", "finalizers"))
    validations = [
        {"expression": "'release-' + request.namespace in request.userInfo.groups",
         "message": "wrong release group"},
        {"expression": "object.metadata.name in ['api','worker'] && "
                       "size(object.spec.template.spec.containers) == 1 && "
                       "size(oldObject.spec.template.spec.containers) == 1",
         "message": "expected one workload container"},
        {"expression": "object.spec.template.spec.containers[0].image in "
                       "[params.data[object.metadata.name],params.data[object.metadata.name + '-previous']]"
                       " && object.spec.template.spec.containers[0].image.matches('^.+@sha256:[a-f0-9]{64}$')",
         "message": "image is outside the approved release pair"},
    ]
    for path in checks:
        a, b = "object." + path, "oldObject." + path
        validations.append({
            "expression": f"has({a}) == has({b}) && (!has({a}) || {a} == {b})",
            "message": "image-only release cannot change " + path})
    spec = {
        "failurePolicy": "Fail",
        "paramKind": {"apiVersion": "v1", "kind": "ConfigMap"},
        "matchConstraints": {"resourceRules": [{"apiGroups": ["apps"], "apiVersions": ["v1"],
                           "operations": ["UPDATE"], "resources": ["deployments"]}]},
        "matchConditions": [{"name": "release-identity",
            "expression": "request.userInfo.groups.exists(g, g.startsWith('release-'))"}],
        "validations": validations}
    binding = {"policyName": NAME, "validationActions": ["Deny"],
               "paramRef": {"name": "approved-images", "parameterNotFoundAction": "Deny"}}
    return {"apiVersion":"v1","kind":"List","items":[
        dict(apiVersion=VERSION, kind="ValidatingAdmissionPolicy", metadata={"name":NAME}, spec=spec),
        dict(apiVersion=VERSION, kind="ValidatingAdmissionPolicyBinding", metadata={"name":NAME}, spec=binding)]}


if __name__ == "__main__":
    print(json.dumps(policies(json.load(sys.stdin))))
