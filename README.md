# GPU Diagnostics Collector for Amazon EC2

Collect NVIDIA GPU diagnostics from Amazon EC2 instances and store them, encrypted, in
Amazon S3 for triage. The collector runs at the EC2 / OS / NVIDIA-driver layer, so it
works the same whether an instance is standalone or managed by AWS ParallelCluster,
SageMaker HyperPod, or Amazon EKS.

A single CloudFormation stack gives you a locked-down evidence bucket and a self-contained
AWS Systems Manager (SSM) Run Command document with the collector embedded, so you collect
from any GPU instance with one command, no SSH and nothing fetched from the internet at
collection time.

## Repository layout

```
gpu-diag-collect.sh                     The collector script (also embedded in the SSM document)
docs/collector-reference.md             Script usage and output reference
cloudformation/gpu-diag-collector.template.json   One-stack deploy (bucket + KMS + SSM document + IAM + alarm)
cloudformation/CUSTOMER-DEPLOY.md        Deploy and collect in 2 steps (console or CLI)
cloudformation/gen_template.py           Regenerates the template (embeds the pinned script)
cloudformation/scan_policies.py          Lints the template's policies with IAM Access Analyzer
collect.sh                               One-line helper: collect from a single instance
ssm/gpu-diag-collect.ssm.yaml            Standalone SSM document (alternative to the stack)
iam/                                     Standalone least-privilege policy examples
docs/optional-triggers.md               Optional auto-trigger hooks (PCS/Slurm, HyperPod, EKS, EC2)
```

## Quick start

1. Deploy the stack once per account/region (console quick-create or
   `aws cloudformation deploy`), optionally setting `NodeRoleArn` and `EnableObjectLock`.
   See `cloudformation/CUSTOMER-DEPLOY.md`.
2. Collect from an instance:
   ```bash
   aws ssm send-command --document-name GpuDiagCollect-gpu-diag-collector \
     --instance-ids i-0123456789abcdef0 --parameters 'extended=--extended' --region REGION
   ```
   or the whole fleet by tag with `--targets Key=tag:ClusterName,Values=my-cluster`.
3. Retrieve: `aws s3 sync s3://gpu-diag-evidence-<account>-<region>/triage ./evidence`.

Each instance writes to its own `triage/<hostname>/<timestamp>/` prefix.

## What it collects

`nvidia-bug-report.sh` output, `nvidia-smi` state, NVLink status/errors, ECC counts,
row-remap state, Fabric Manager status, firmware/vBIOS inventory, and GPU/kernel Xid logs.
`--extended` adds EFA counters, NVSwitch PCIe topology, PCIe AER, PCIe link width, NUMA/DIMM,
IPMI SEL, and EC2 instance metadata (IMDSv2). See `docs/collector-reference.md`.

## Security

- S3: block public access, default encryption with a customer managed KMS key, versioning,
  TLS-only, ACLs disabled, server access logging, lifecycle expiry.
- IAM least privilege split by function: node upload-only, operator read-only, operator
  run-only (scoped to this document and tag-selected instances).
- Optional `EnableObjectLock` makes stored evidence undeletable for a retention period.
- Optional `S3VpcEndpointId` restricts node uploads to a specific S3 VPC endpoint.
- The collector gathers no credentials, keys, or application data and uses IMDSv2 only.

The template's policies lint clean under IAM Access Analyzer (`cloudformation/scan_policies.py`).

## Orchestrator support

Collection is orchestrator-agnostic: the same SSM delivery works on standalone EC2, AWS
ParallelCluster, AWS PCS, self-managed Slurm, SageMaker HyperPod, and Amazon EKS, because
all of them run on EC2. The orchestrator is only ever an *optional* auto-trigger. On
auto-healing setups, trigger collection *before* the recovery action, because a reboot or
node replacement wipes GPU state. See `docs/optional-triggers.md`.

## License

MIT-0. See the [LICENSE](LICENSE) file. This is sample code, provided as-is, and is not an
AWS service or covered by AWS Support.
