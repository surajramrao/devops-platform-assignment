# Deployment platform for shared and dedicated tenants

The question I tested first was whether a release could switch between two healthy revisions under traffic, then recover automatically from a broken revision. The same test passed on kind and k3d. The cloud design keeps the application images separate from provisioning and release policy.

[Architecture · 5 pages](docs/Architecture.pdf) · [US failover proposal · 1 page](docs/Change-request.pdf) · [Runbooks](docs/Operations.md) · [Verified CI run](https://github.com/surajramrao/devops-platform-assignment/actions/runs/52773654663)

## Evidence and boundaries

No application image, migration controls, workload trace or queue contract accompanied the brief. The HTTP fixture in `lab/` exists only to exercise routing, scaling and recovery. It never becomes a production artifact. No cloud resources were provisioned.

| Test | Observed result | What it establishes |
|---|---|---|
| [kind 1.34](evidence/kind.txt) | 485 blue + 1,315 green, zero errors. p95 2.51 ms. | In-cluster requests crossed the Service switch. |
| [k3d with K3s 1.35](evidence/k3d.txt) | 461 blue + 1,339 green, zero errors. p95 2.60 ms. | The same test and manifests work on a second Kubernetes distribution. |
| Bad revision, both clusters | Each returned 450 deliberate errors, then 600/600 successful responses from green. | A measured failure triggered a selector rollback. Existing green pods stayed available. This separate failure phase had downtime. |
| [15× HTTP](evidence/http.jsonl) | 150 → 2,250 → 150 requests/s. Peak 45,000 requests in 20 s, zero errors, p95 101.33 ms. | A loopback router scaled 2 → 30 processes in 1.81 s and back to 2. This is a short synthetic burst without database calls. |
| [Redis drain and replay](evidence/redis.txt) | 900 distinct effects, one repeated attempt suppressed, no pending or leased jobs at batch end. SIGTERM during a separate 60 s job allowed its acknowledgement. | A local Redis list drove 2 → 30 → 2 consumers. The interrupted worker left the next job unclaimed. |
| [PostgreSQL restore](evidence/postgres.txt) | Dumped 10,000 rows, deleted 5,000 from the disposable source and restored a separate DB. Ordered checksums matched. Invalid foreign key rejected. | Logical recovery on PostgreSQL 16.2. No managed PITR or regional RTO is claimed. |
| [Terraform and tests](evidence/terraform.txt) | Formatting, locked provider initialization, validation and seven tests passed. | No account plan, apply, cloud drift check or IAM simulation. |
| [Manifest validation](evidence/kind.txt) | 72 server-side dry runs across four inventory entries. | Installed CRD schemas only. Kubernetes warned about int32/int64 format hints while registering upstream CRDs. No controllers reconciled these resources. |

The two clusters are disposable local-style targets on separate GitHub-hosted runners. They do not establish two-cloud readiness. The Kubernetes load generator uses new connections at 150 requests/s for 12 seconds. The local 15× driver uses persistent HTTP, includes scheduling lag in latency and checks achieved throughput. Neither benchmark establishes a monthly SLO.

## Reproduce

Run from the repository root. No AWS credentials are needed for verification. Use a non-root Linux account, Python 3.12, Node 22 or 24, Redis 6.2+ and PostgreSQL client and server tools. Keep the isolated databases on loopback. The Python Redis client version below matches the captured run.

```bash
python3 -m unittest discover -s tests -v
node lab/http.mjs
bash lab/restore.sh
python3 -m venv .venv
.venv/bin/python -m pip install redis==8.2.1
.venv/bin/python lab/drain.py
```

The database tests create their own temporary servers and data. No existing database URL is used. Expect about a minute for the drain test. The HTTP controller deliberately injects 503s after preview. Inspect the recovery sample separately.

For full cluster verification, run **Actions → Platform verification → Run workflow**. The [workflow](.github/workflows/verify.yml) needs read-only repository access. It creates fresh runners, downloads versioned cluster tools with asset checksum checks, tests both distributions and checks the deployment templates against the kind API server. For an isolated local replay with Docker, kubectl and kind installed, use a fresh kubeconfig.

```bash
work=$(mktemp -d)
export KUBECONFIG="$work/config"
kind create cluster --name proof --wait 120s
python3 lab/kube.py
bash ci/dry-run.sh
kind delete cluster --name proof
```

For the second target, start with a clean kubeconfig, run `k3d cluster create proof --wait`, then `python3 lab/kube.py` and `k3d cluster delete proof`. Never point the lab at a shared environment. The bootstrap identity creates the test namespace and fixtures. Service changes use an impersonated switcher with get and patch on one Service. The test actively checks that reading Secrets, creating Pods and changing any other Service are denied.

## Deployment design and remaining work

- [AWS provider](infra/aws) provisions the VPC, private EKS endpoint, managed nodes, RDS, Redis, secret containers and an IRSA secret reader. [State bootstrap](infra/state.yaml) and [plan or drift](infra/plan.sh) are separate from CI.
- [Application renderer](deploy/render.py) produces the same 18 objects for shared and dedicated [inventory entries](deploy/fleet.json). [Telemetry rules](ops/rules.yaml) define the normalized input contract.
- [Jenkins](Jenkinsfile) is the proposed production push pipeline. [Build](ci/publish.sh) runs once per component. [Promotion](ci/promote.py) verifies the pair, stage, compatibility and fleet order. Rollouts handle metric gates. GitHub Actions performs independent verification. There is no second controller changing image tags.
- **Unexecuted** — AWS bootstrap and apply, production identity and admission enforcement, KMS signing, Jenkins, real traffic probes, KEDA and Argo reconciliation, incompatible migration handling, managed restore and GCP failover. The 30-minute onboarding and five-minute cloud scaling objectives require timed rehearsals. [Operational prerequisites and controls](docs/Operations.md) describe the gaps.

A breaking startup migration or a destructive queue pop is a release blocker. Neither a second replica nor a long termination grace period makes such an application safe by itself.
