# Customer deployment: collect GPU evidence in 2 steps

This stack gives you a locked-down S3 evidence bucket and a self-contained SSM
Run Command document (the collector script is embedded, so there is no artifact
bucket and nothing is downloaded from the internet at incident time). Deploy once
per account/region, then collect from any GPU instance with one command.

Works the same on standalone EC2, AWS ParallelCluster, SageMaker HyperPod, and
Amazon EKS, because collection happens at the EC2/OS/driver layer.

## What the stack creates

- `gpu-diag-evidence-<account>-<region>` S3 bucket: public access blocked, default
  encryption with a customer managed KMS key (created by the stack), versioning on,
  server access logging to a companion `gpu-diag-logs-<account>-<region>` bucket,
  TLS-only bucket policy, ACLs disabled (BucketOwnerEnforced), and a lifecycle rule
  that expires evidence after `RetentionDays` (default 30).
- A customer managed KMS key (with rotation) for evidence at rest.
- `GpuDiagCollect-<stack>` SSM Command document with the pinned collector embedded.
- Three least-privilege managed policies (separated by job function):
  - `NodePolicyArn`: **upload-only** (`s3:PutObject` on `triage/*` + KMS encrypt) for the GPU node role.
  - `OperatorReadPolicyArn`: **read-only** (`s3:GetObject` + prefix-scoped `s3:ListBucket` + KMS decrypt) for whoever fetches evidence.
  - `OperatorRunPolicyArn`: **invoke-only** (`ssm:SendCommand` on this document, to tag-scoped instances) for whoever runs collections.
- A CloudWatch alarm on bucket size (guards against runaway uploads).

### Parameters

- `NodeRoleArn` (optional): GPU node role ARN; if set, the bucket policy and key policy
  grant it upload-only, with no change to the node's own identity policy.
- `RetentionDays` (default 30): days before evidence auto-expires.
- `S3VpcEndpointId` (optional): if set, node uploads must originate from this S3 gateway
  VPC endpoint.
- `MaxBucketSizeBytes` / `AlarmSnsTopicArn` (optional): size-alarm threshold and notification.
- `EnableObjectLock` (default `false`): set `true` at first deploy to make stored evidence
  undeletable for `ObjectLockDays` (S3 Object Lock, GOVERNANCE mode). Object Lock can only
  be enabled when the bucket is first created, so choose this at initial deploy.
- `ObjectLockDays` (default 7): retention period when `EnableObjectLock` is `true`.

## Prerequisite (one time)
The GPU instances must be SSM-managed: SSM Agent running (default on AL2023/DLAMI)
and the instance role has `AmazonSSMManagedInstanceCore`. On private-only subnets,
ensure reach to the `ssm`, `ssmmessages`, and `ec2messages` endpoints (NAT or VPC
endpoints). `aws ec2 describe-instance-information` should list the node.

## Option 1: Console, one click (no CLI)

1. Host `cloudformation/gpu-diag-collector.template.json` in an S3 bucket you own,
   then open this quick-create link (replace REGION and the template URL):

   ```
   https://REGION.console.aws.amazon.com/cloudformation/home?region=REGION#/stacks/create/review?templateURL=https://YOUR_BUCKET.s3.amazonaws.com/gpu-diag-collector.template.json&stackName=gpu-diag-collector&param_RetentionDays=30
   ```

2. (Optional) set `NodeRoleArn` to your GPU node role ARN, acknowledge IAM, Create.
3. Collect: Systems Manager console to Run Command to choose `GpuDiagCollect-gpu-diag-collector`,
   pick the instance (or a tag), Run.
4. Download: open the bucket in the S3 console, under `triage/<node>/<timestamp>/`.

## Option 2: CLI

```bash
# Deploy (once per account/region)
aws cloudformation deploy \
  --stack-name gpu-diag-collector \
  --template-file cloudformation/gpu-diag-collector.template.json \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides RetentionDays=30 NodeRoleArn=arn:aws:iam::ACCOUNT:role/YOUR_NODE_ROLE \
  --region REGION

# Collect from ONE instance (customer specifies the instance id)
aws ssm send-command --document-name GpuDiagCollect-gpu-diag-collector \
  --instance-ids i-0123456789abcdef0 --parameters 'extended=--extended' --region REGION

# Collect from SEVERAL specific instances (up to 50 ids)
aws ssm send-command --document-name GpuDiagCollect-gpu-diag-collector \
  --instance-ids i-0aaa i-0bbb i-0ccc --parameters 'extended=--extended' --region REGION

# Collect across a WHOLE training cluster by tag (tens to thousands), rate-controlled
aws ssm send-command --document-name GpuDiagCollect-gpu-diag-collector \
  --targets Key=tag:ClusterName,Values=my-cluster --parameters 'extended=--extended' \
  --max-concurrency 20 --max-errors 5 --region REGION

# Monitor a batch (one line per instance)
aws ssm list-command-invocations --command-id <COMMAND_ID> --region REGION \
  --query "CommandInvocations[].{instance:InstanceId,status:Status}" --output table

# Fetch the evidence (one folder per instance: triage/<hostname>/<timestamp>/)
aws s3 sync s3://gpu-diag-evidence-ACCOUNT-REGION/triage ./evidence
```

Targeting notes:
- `--instance-ids` accepts up to 50 ids; for more, use `--targets` with a tag.
- The same document serves one instance or a fleet; only the target changes.
- Each instance writes to its own `triage/<hostname>/<timestamp>/` prefix, so runs and
  instances never collide.
- `--max-concurrency` / `--max-errors` rate-control large fleets.

The simplest single-instance path is the helper: `./collect.sh i-0123456789abcdef0 REGION`.

## Security and AWS best practices

This stack is built to the AWS Well-Architected Security pillar and the S3 / IAM / SSM
security best-practice guidance. Controls applied:

| Control | How it is applied | Reference |
| --- | --- | --- |
| Block public access | `PublicAccessBlockConfiguration` all true on the bucket | S3 security best practices |
| Encryption at rest | Default encryption with a customer managed KMS key (rotation on) + S3 bucket keys | S3 security best practices |
| Encryption in transit | Bucket policy denies any request where `aws:SecureTransport` is false | S3 example bucket policies |
| ACLs disabled | `OwnershipControls: BucketOwnerEnforced` (access only via policies) | S3 Object Ownership |
| Least privilege (separated by function) | Node = upload-only `s3:PutObject`; operator-read = `s3:GetObject`+scoped list; operator-run = `ssm:SendCommand` on THIS document only. No wildards on actions/resources. | IAM SEC03-BP02 least privilege |
| Restrict who can invoke | `OperatorRunPolicy` scopes `ssm:SendCommand` to this document ARN and in-region instances; add an `ssm:resourceTag/...` condition to limit to tagged GPU nodes | SSM: restrict Run Command by tag |
| No standing node reach to the bucket for reading | Node can PUT only; it cannot read or delete evidence | IAM least privilege |
| Data lifecycle | Evidence auto-expires after `RetentionDays` (default 30) | S3 lifecycle |
| No long-lived keys | Node uses its instance role; nothing stores access keys; collector uses IMDSv2 only | IAM best practices |
| Auditability | Enable CloudTrail S3 data events and/or S3 server access logging on the bucket (recommended add-on), and SSM command history is in CloudTrail | S3 logging / SSM security |
| Tagging | Bucket tagged `Project=gpu-diag-collector`, `DataClass=gpu-diagnostics` | Governance |

Recommended additional hardening (environment-dependent, not enabled by default):
- **SSE-KMS is already enabled** with a customer managed key (rotation on); use a dedicated
  key or stricter key policy if your environment requires it.
- **S3 access logging / CloudTrail data events** to a separate log bucket for a full audit trail.
- **Restrict invocation to tagged nodes**: add `Condition: StringLike { ssm:resourceTag/gpu-diag: enabled }`
  to `OperatorRunPolicy` and tag only the GPU instances.
- **Attach `OperatorRunPolicy` / `OperatorReadPolicy` to specific roles** rather than broad admins,
  so collection and evidence access follow least privilege by job function.
- **IAM Access Analyzer**: run it over the bucket policy to confirm no unintended external access.

The collector itself collects no credentials, keys, or application data, and uses IMDSv2
for instance identity. All content is AI-assisted; review before customer use.

## Retrieve and share the stored evidence

Everything is stored under `s3://gpu-diag-evidence-ACCOUNT-REGION/triage/<node>/<timestamp>/`.

Download it:

```bash
aws s3 sync s3://gpu-diag-evidence-ACCOUNT-REGION/triage ./evidence
```

To share a copy with a recipient who has no access to your account, generate a
time-limited presigned URL. The recipient needs no AWS account, no bucket access, and no
KMS access: the object is decrypted server-side under the identity that signs the URL (a
principal with `s3:GetObject` + `kms:Decrypt`, that is the `OperatorReadPolicy`).

```bash
# single object
aws s3 presign s3://gpu-diag-evidence-ACCOUNT-REGION/triage/<node>/<ts>/<file> --expires-in 86400
# whole run as one file: re-run the collector with --tar, then presign the single .tar.gz
```

Notes:
- A presigned URL's lifetime is capped by the signer's credential lifetime; sign from a
  role/session with a suitable duration.
- Use `--tar` so the whole run is a single file to download or presign.

## Important: capture before reboot/replace
A reboot, stop/start, or node replacement wipes GPU state. On auto-healing setups
(HyperPod automatic node recovery, EKS node replacement, ParallelCluster/PCS GPU health
checks) trigger collection BEFORE the recovery action. Optional trigger hooks are in
`docs/optional-triggers.md`.

## Teardown
`aws cloudformation delete-stack --stack-name gpu-diag-collector --region REGION`
(empty the bucket first if it still holds evidence).
