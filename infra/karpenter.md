# Karpenter — node autoscaling for Rivus on EKS

Karpenter provisions right-sized EC2 nodes just-in-time for pending pods and
removes them when idle. Rivus uses it for two distinct workloads:

- **`compute-pool`** — ephemeral batch jobs (backtests, ML training,
  autoresearch, tune, backfill) dispatched by `campaign-worker` as K8s Jobs.
- **`agent-pool`** — gVisor-isolated agent sessions.

Neither pool keeps idle capacity: both scale from zero, so when nothing is
running the compute cost is **$0**.

---

## The provisioning loop

```
Pending pod ─▶ Karpenter matches a NodePool ─▶ picks instance type + AZ (spot first)
   ─▶ launches EC2 (EC2NodeClass) ─▶ node TLS-bootstraps + registers
   ─▶ pod schedules ─▶ pod finishes ─▶ node idle ─▶ consolidate (terminate) ─▶ $0
```

1. **A pod becomes `Pending`.** For a compute job, `rivus-server` calls
   `campaign-worker`, which creates a `batch/v1` Job whose pod template has
   `nodeSelector: pool=compute` and a toleration for the
   `rivus.io/role=compute:NoSchedule` taint. No existing node matches, so the
   pod stays `Pending`.
2. **Karpenter matches a NodePool** whose labels/taints/requirements satisfy the
   pod. The compute Job pod only fits `compute-pool`.
3. **Karpenter bin-packs and prices.** It reads the pod's CPU/memory requests,
   selects the cheapest fitting instance type, and prefers **spot** capacity
   (falling back to on-demand). It creates a `NodeClaim`.
4. **The `NodeClaim` launches an EC2 instance** via `CreateFleet`/`RunInstances`,
   built per the referenced **`EC2NodeClass`** (AMI, subnets, security groups,
   instance profile, disk).
5. **The node boots and registers.** The kubelet performs a TLS bootstrap
   against the EKS API. This only succeeds because the node IAM role is
   authorized through an **EKS access entry** (see [Cluster auth](#4-cluster-auth--eks-access-entry)).
6. **The pod schedules** onto the new node and runs.
7. **Consolidation.** When the node goes idle, Karpenter waits
   `disruption.consolidateAfter`, then drains and terminates it.
8. **Spot interruption.** AWS posts the 2-minute spot-reclaim notice to an SQS
   queue via a CloudWatch Events rule; Karpenter drains the node and launches a
   replacement before the instance is pulled, so jobs aren't hard-killed.

---

## NodePools

Both are defined in `infra/k8s/karpenter/nodepool.yaml` (`karpenter.sh/v1`).

| | `compute-pool` | `agent-pool` |
|---|---|---|
| Purpose | batch compute jobs | gVisor agent sessions |
| Pod label/selector | `pool: compute` | `rivus.io/role: agent` |
| Taint | `rivus.io/role=compute:NoSchedule` | `rivus.io/role=agent:NoSchedule` |
| Instance types | `c5/m5 .2xlarge/.4xlarge` | `c6i/m6i.large/.xlarge`, `t3.large/.xlarge` |
| Capacity | spot → on-demand | spot → on-demand |
| Arch | `amd64` | `amd64` (gVisor) |
| EC2NodeClass | `rivus-ec2` | `agent-nodes` |
| Consolidation | `WhenEmpty`, after **5m** | `WhenEmptyOrUnderutilized`, after **30m** |
| Limits | cpu 64 / mem 256Gi | cpu 100 / mem 400Gi |

The taint + matching toleration is what keeps unrelated pods off these
(potentially expensive) nodes — only pods that explicitly tolerate the taint and
carry the matching `nodeSelector` land here.

## EC2NodeClasses

Defined in `infra/k8s/karpenter/ec2nodeclass.yaml`.

| | `rivus-ec2` (compute) | `agent-nodes` (agent) |
|---|---|---|
| AMI | `al2023@latest` | `al2023@latest` |
| Root volume | 100Gi gp3, encrypted | 50Gi gp3, encrypted |
| Subnets / SGs | discovered by tag `karpenter.sh/discovery: <cluster>` | same |
| Node role | `${KARPENTER_NODE_ROLE}` (bootstrap.sh substitutes) | same |

The `al2023@latest` alias is resolved by Karpenter through the **SSM public
parameter store**, not a hardcoded AMI id — so nodes always get the current
patched Amazon Linux 2023 image.

---

## How a Rivus compute job flows through Karpenter

```
rivus-server ──HTTP──▶ campaign-worker ──K8s API──▶ batch/v1 Job (pool=compute)
                                                          │  pod Pending
                                                          ▼
                                              Karpenter provisions a compute-pool
                                              spot node (c5/m5) just for this job
                                                          │
                                                          ▼
                                              job pod runs → writes results to EFS/S3
                                                          │  job completes
                                                          ▼
                                              node idle 5m → consolidated → $0
```

Per-job-type CPU/memory requests are set by `build_k8s_job` in
`rivus/worker/runner.py` (e.g. `ml_train` requests 4 CPU / 16Gi, `backtest`
2 CPU / 4Gi); Karpenter sizes the node to fit them.

---

## Required AWS plumbing

Karpenter only works if the controller can manage the resources it needs **and**
the cluster trusts the nodes it launches. These were the pieces that, when
missing, silently broke *all* node provisioning for both pools.

### 1. Controller IAM (`rivus-karpenter-controller`)

Defined in `infra/aws/prod/karpenter.tf`. Beyond EC2 fleet/launch-template/
describe permissions and `iam:PassRole` on the node role, Karpenter v1 needs:

| Permission | Why |
|---|---|
| `iam:{Create,Get,Delete,AddRoleTo,RemoveRoleFrom,Tag}InstanceProfile` | Karpenter v1 manages the node **instance profile** itself (it no longer consumes a pre-created one). Missing → `EC2NodeClass` stuck `Ready=Unknown` ("getting instance profile … AccessDenied"). |
| `ssm:GetParameter` on `/aws/service/*` | Resolve the `al2023@latest` AMI alias. Missing → "failed to discover AMIs for alias al2023@latest". |
| `iam:CreateServiceLinkedRole` (cond. `spot.amazonaws.com`) | Create the EC2 Spot SLR on first use. |
| `pricing:GetProducts` | Instance-type pricing for cheapest-fit selection. |

### 2. Node IAM (`rivus-karpenter-node`)

Standard worker role: `AmazonEKSWorkerNodePolicy`,
`AmazonEC2ContainerRegistryReadOnly`, `AmazonEKS_CNI_Policy`,
`AmazonSSMManagedInstanceCore`, plus the instance profile Karpenter attaches.

### 3. EC2 Spot service-linked role

`AWSServiceRoleForEC2Spot` must exist in the account (one-time, account-global)
or every spot launch fails with
`AuthFailure.ServiceLinkedRoleCreationNotPermitted`. Created once via:

```bash
aws iam create-service-linked-role --aws-service-name spot.amazonaws.com
```

(With the `iam:CreateServiceLinkedRole` permission above, Karpenter can also
create it on first use.)

### 4. Cluster auth — EKS access entry

Karpenter-launched nodes authenticate to the API server as the
`rivus-karpenter-node` role. That role must be authorized, or the kubelet's TLS
bootstrap is rejected and the node **never registers**. On this cluster
(`API_AND_CONFIG_MAP` auth mode) it's an `EC2_LINUX` access entry — see
`aws_eks_access_entry.karpenter_node` in `infra/aws/prod/karpenter.tf`:

```bash
aws eks create-access-entry --cluster-name rivus \
  --principal-arn arn:aws:iam::<acct>:role/rivus-karpenter-node --type EC2_LINUX
```

### 5. Spot interruption queue

`infra/aws/prod/karpenter.tf` creates an SQS queue (`rivus-karpenter`) and a
CloudWatch Events rule (`rivus-karpenter-spot`) that forward EC2 spot
interruption / rebalance notices to Karpenter for graceful draining.

---

## Troubleshooting

Symptoms map directly to the plumbing above:

| Symptom | Likely cause |
|---|---|
| `EC2NodeClass … Ready=Unknown`, `NodePool … NodeClassReady=False`; pods Pending, **no NodeClaim** | Controller IAM missing instance-profile perms and/or `ssm:GetParameter` (AMI discovery). See §1. |
| NodeClaim `Launched=False`, `AuthFailure.ServiceLinkedRoleCreationNotPermitted` | EC2 Spot SLR missing. See §3. |
| NodeClaim `Launched=True` but `Registered=Unknown` forever; pod stays Pending | Node role not authorized for cluster auth. See §4. |
| Pod Pending, `FailedScheduling: didn't match node affinity/selector`, no NodeClaim | Pod's `nodeSelector`/toleration doesn't match any NodePool. |
| Dispatched Job at `0/1`, **no pod** created (`FailedCreate … violates PodSecurity "restricted"`) | Job pod template missing the `restricted`-compliant `securityContext` (handled in `build_k8s_job`). |

Useful commands:

```bash
kubectl get nodepool,ec2nodeclass
kubectl get nodeclaims                       # in-flight / active node claims
kubectl -n karpenter logs deploy/karpenter   # controller reconcile + launch errors
kubectl get nodes -l pool=compute -o wide     # compute nodes that joined
```

Reading a NodeClaim's conditions tells you exactly where a launch is stuck:

```bash
kubectl get nodeclaim <name> -o jsonpath='{range .status.conditions[*]}{.type}={.status} ({.reason}: {.message}){"\n"}{end}'
```
