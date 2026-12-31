# Rolling deployments for a multi-tenant platform

The API and worker use native Kubernetes Deployments. One pipeline pushes the same image digests through dev, staging and production. A stable Service sends requests to ready API pods. The worker finishes a claimed job before shutdown, subject to the supplier's queue contract.

[Architecture · 5 pages](docs/Architecture.pdf) · [US failover proposal · 1 page](docs/Change-request.pdf) · [Operator runbooks](docs/Operations.md) · [Verified GitHub Actions run](https://github.com/surajramrao/devops-platform-assignment/actions/runs/52954181290)

## Results

The repository contains a design and a working subset. No employer images, migration controls, workload trace or queue contract accompanied the brief. The HTTP fixture implements port 8080, /healthz, /readyz and /metrics for the tests only. It never becomes a production artifact. The two Kubernetes distributions ran on separate disposable GitHub runners. No AWS or GCP resources were provisioned.

| Evidence | kind 1.34 | k3d with K3s 1.35 |
|---|---:|---:|
| Healthy rolling update at 150 requests/s | 3,901 requests, 0 errors | 4,051 requests, 0 errors |
| Deliberate 503s during a separate faulty update | 31 | 37 |
| Requests after automatic rollback | 750/750 succeeded | 750/750 succeeded |
| Service burst at 2,250 requests/s for 20 s | 45,000 requests, 0 errors | 45,000 requests, 0 errors |
| Burst p95, including scheduling lag | 2.06 ms | 125.25 ms |
| Server-side dry runs of production objects | 60 | 60 |
| Selected job logs | [kind](evidence/kind.txt) | [k3d](evidence/k3d.txt) |

[The cluster test](lab/kube.py) calls the same [image change and recovery loop](ci/promote.py) as Jenkins. It rolls a three-replica test Deployment across three pinned runtime images. The fixture deliberately returns 503s on the third revision while readiness still passes. The gate restores the previous digest, verifies the Deployment and checks successful traffic again. Only the healthy rollout had zero errors. The fault phase shows detection and recovery time.

Each lab uses accelerated timing and a local HTTP observer in place of the production Prometheus adapter. The healthy release test opens fresh TCP connections. The later Service burst reuses connections against three already-running pods. It measures throughput separately from scaling. Two local distributions demonstrate a common Kubernetes release path. Provider integration is still unverified.

Both clusters used the namespace release role and [native admission checks](deploy/admission.py). The release identity could change an approved image. It could not read Secrets, create Pods, patch unrelated Deployments, edit its approval map, change replica count, change the command or select an unapproved digest. An isolated installer supplied the test allowlist. Production signature verification remains unexecuted.

### Additional local drills

| Drill | Result and boundary |
|---|---|
| [Concurrent HTTP and Redis](evidence/combined.txt) | The [loopback driver](lab/http.mjs) offered 150 → 2,250 → 150 requests/s. Peak achieved 2,247/s over 20.031 s, p95 65.35 ms, zero errors. The process pool grew from 2 to 30 in 3.38 s and returned to 2. A parallel 18-second slice at 20,000 jobs/hour queued 100 jobs. Each took 60 seconds. All 100 IDs reconciled with one effect each and no pending or in-flight jobs. |
| [Redis replay and draining](evidence/redis.txt) | Depth drove 2 → 30 → 2 short-job consumers. All 900 IDs reconciled. One repeated attempt was suppressed. SIGTERM during a 60-second job allowed acknowledgement and left the next job unclaimed. |
| [PostgreSQL restore and migration](evidence/postgres.txt) | Restored 10,000 rows on PostgreSQL 16.2 after removing 5,000 from the source. Ordered checksums matched and a bad foreign key was rejected. [A SQL rehearsal](lab/migration.sql) verified an expansion, backfill, old and new writes, application rollback and later column removal. |
| [Terraform and tests](evidence/terraform.txt) | Formatting, locked provider initialisation with the backend disabled, validation and 16 unit tests passed. No AWS plan, apply, drift run or IAM simulation. |

The local concurrent drill uses client-side round robin to isolate endpoint capacity. [Earlier proxy trials](evidence/proxy-trials.jsonl) missed the latency target, including a separate-process proxy. Those measurements are retained because an undersized gateway can dominate end-to-end latency. The Kubernetes Service samples above provide independent routed measurements. The production gateway, database traffic, sustained job rate and five-minute cloud scaling target require a realistic benchmark.

## Release and operations

- [Terraform](infra/aws) separates the AWS foundation from the [workload renderer](deploy/render.py). The state [bootstrap and planning script](infra/plan.sh), [reviewed-plan apply](infra/apply.sh), [drift job](infra/Drift.Jenkinsfile) and [reserved-stack installer](infra/onboard.py) require regional trust, network and platform prerequisites.
- [Jenkins](Jenkinsfile) separates the [builder](ci/publish.sh), [scanner and signer](ci/sign.sh) and release roles. It accepts an approved checkout or prepositioned supplier digests. GitHub Actions independently verifies the repository. The release path uses one writer.
- The [fleet](deploy/fleet.json) starts with a shared stack in each region, then dedicated rings. Roll workers before the API. Each Deployment permits zero planned unavailability. Worker surge is 5% and API surge is 10%. Live [metrics](ci/metrics.py) and [recording rules](ops/rules.yaml) gate progress between workloads and stacks. Kubernetes handles individual pod replacements.
- The AWS budget model is $6,380 steady and $12,979 peak per month. The proposed US stack brings the estimates to $8,480 and $15,879. The remaining $121 of peak headroom is a sensitivity, especially for standby capacity, egress and draining pods. No measured savings are assumed.
- **Design or unexecuted integration** includes empty-account vending, regional identity and network enforcement, Jenkins, ECR, Trivy, KMS signing, production approval publication, Prometheus scraping, KEDA reconciliation, cloud node scaling, real application shutdown and startup DDL, managed point-in-time restore and GCP failover. KEDA schemas were installed for validation. The controllers did not reconcile these objects. Initial stack allocation and gateway activation still need integration and a timed sub-30-minute rehearsal.

A destructive startup migration or a worker without a safe claim, acknowledgement and retry contract blocks a rolling release. Keep traffic closed until the supplier demonstrates compatibility.

## Reproduce

Use the repository root and an unprivileged Linux user with Python 3.12, jq, Node 22 or 24, Redis 6.2+ and PostgreSQL client and server tools. These exercises use synthetic data in temporary servers on loopback. No AWS credentials are needed.

```bash
python3 -m unittest discover -s tests -v
bash lab/restore.sh
python3 -m venv .venv
.venv/bin/python -m pip install redis==8.2.1
.venv/bin/python lab/drain.py
.venv/bin/python lab/combined.py
```

Use **Actions → Platform verification → Run workflow** for both clusters and Terraform validation. The [workflow](.github/workflows/verify.yml) uses read-only repository permissions and fresh runners. It downloads versioned cluster binaries with checksum checks. The [schema checks](ci/dry-run.sh) validate 15 objects per stack for four inventory entries. The kind API server emitted an upstream integer-format warning while registering the KEDA schemas.

For a local cluster replay use a clean kubeconfig, Docker, kubectl, Python, jq and kind. Only run on a disposable cluster. The lab installs cluster-scoped admission configuration for the release group and temporarily impersonates the test identity.

```bash
work=$(mktemp -d)
export KUBECONFIG="$work/config"
kind create cluster --name proof --wait 120s
python3 -u lab/kube.py
bash ci/dry-run.sh
kind delete cluster --name proof
```

Repeat with a fresh kubeconfig and `k3d cluster create proof --wait`, run the same two checks, then `k3d cluster delete proof`. See the [runbooks](docs/Operations.md) for production prerequisites and recovery procedures.
