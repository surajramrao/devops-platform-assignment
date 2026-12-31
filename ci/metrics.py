"""Read only regional Prometheus recording rules. Missing or stale observations block promotion."""
import json
import math
import os
import re
import ssl
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Metrics:
    def __init__(self, target):
        self.stack = target["stack"]
        self.limit = 0.001 if target["tier"] == "shared" else 0.0005
        self.url = os.environ["PROMETHEUS_URL"]
        if not re.fullmatch(r"https://[a-z0-9.-]+(:[0-9]+)?", self.url):
            raise ValueError("require an approved regional metrics endpoint")
        self.opener = build_opener(NoRedirect(), HTTPSHandler(
            context=ssl.create_default_context(cafile="/trust/metrics-ca.pem")))

    def sample(self, series, labels):
        # Prometheus instant queries otherwise reuse old samples during an outage.
        selector = "platform:" + series + "{" + labels + "}"
        query = selector + " and (time() - timestamp(" + selector + ") < 45)"
        req = Request(self.url + "/api/v1/query?" + urlencode({"query": query}))
        req.add_header("Authorization", "Bearer " + Path("/trust/metrics.token").read_text().strip())
        with self.opener.open(req, timeout=5) as stream:
            result = json.load(stream)
        values = result["data"]["result"]
        if result["status"] != "success" or result.get("warnings") or len(values) != 1:
            raise RuntimeError("missing or ambiguous series " + series)
        value = float(values[0]["value"][1])
        if not math.isfinite(value) or value < 0:
            raise RuntimeError("invalid " + series)
        return value

    def __call__(self, name, image, phase):
        digest = image.split("@")[1]
        stack = 'stack="' + self.stack + '"'
        labels = stack + ',revision="' + digest + '"'
        if name == "api":
            labels += ',traffic="live"'
            count = self.sample("api_requests_2m", labels)
            errors = self.sample("api_error_ratio_2m", labels)
            latency = self.sample("api_p95_seconds_2m", labels)
            ok = count >= (1 if phase == "during" else 500) and errors < self.limit and latency < .4
        else:
            failures = self.sample("worker_failures_2m", labels)
            oldest = self.sample("queue_oldest_seconds", stack)
            # A long first job may not yet have committed. Never accept failures.
            count = self.sample("worker_receipts_2m", labels)
            ok = failures == 0 and oldest < 120 and (phase == "during" or count >= 1)
        print(self.stack, name, phase, "sample", round(count, 2), "pass", ok, flush=True)
        if not ok:
            raise RuntimeError(name + " metric gate failed: " + phase)
