# Optional auto-triggers

**Collection is orchestrator-agnostic.** The collector runs at the EC2 / OS / NVIDIA-driver
layer and is delivered by **AWS Systems Manager (SSM) Run Command**. That one path works the
same on standalone EC2, AWS ParallelCluster, AWS PCS, self-managed Slurm, SageMaker HyperPod,
and Amazon EKS, because every one of those is EC2 underneath. The default way to collect is
always:

```bash
aws ssm send-command --document-name GpuDiagCollect-gpu-diag-collector \
  --instance-ids i-0123456789abcdef0 --parameters 'extended=--extended' --region REGION
# or a whole fleet/job:  --targets Key=tag:ClusterName,Values=my-cluster
```

Nothing below is required. These are **optional** hooks for customers who want collection to
fire automatically on a failure. They live in the customer's cluster/account config, not in
the collector.

> **Capture before reboot/replace.** A reboot, stop/start, or node replacement wipes GPU
> state. On auto-healing setups, run the collector *before* the recovery action.

## Slurm-based (AWS PCS, AWS ParallelCluster, self-managed Slurm)

Call the collector from a Slurm `Epilog` / `HealthCheckProgram` so it runs when a job ends or
a node is flagged. The script is staged once to a shared path, then invoked via SSM or directly.

- **AWS PCS**: set the hook with the API, e.g.
  `aws pcs update-cluster --cluster-identifier C --slurm-configuration 'SlurmCustomSettings=[{parameterName=Epilog,parameterValue="/opt/slurm/etc/scripts/epilog.d/90_gpu_diag.sh"}]'`
  (PCS also supports `Prolog` and `HealthCheckProgram`).
- **ParallelCluster**: stage the script + epilog via a HeadNode `OnNodeConfigured` custom action
  into `/opt/slurm/etc/scripts/epilog.d/`.
- **Self-managed Slurm**: set `Epilog` / `HealthCheckProgram` in `slurm.conf`.

Example epilog (collect only when the job failed or an Xid is present):
```bash
#!/bin/bash
set -uo pipefail
XID=$(journalctl -k -b 2>/dev/null | grep -icE 'Xid|GPU has fallen' || echo 0)
if [ "${SLURM_JOB_EXIT_CODE2:-0}" != "0" ] || [ "$XID" -gt 0 ]; then
  aws ssm send-command --document-name GpuDiagCollect-gpu-diag-collector \
    --instance-ids "$(curl -sSf -H "X-aws-ec2-metadata-token: $(curl -sSf -X PUT http://169.254.169.254/latest/api/token -H 'X-aws-ec2-metadata-token-ttl-seconds: 60')" http://169.254.169.254/latest/meta-data/instance-id)" \
    --parameters 'extended=--extended' --region REGION || true
fi
```

## SageMaker HyperPod

HyperPod reboots/replaces faulty nodes automatically (health-monitoring agent + deep health
checks). Trigger collection **before** recovery:
- Slurm flavor: use the Slurm epilog/health-check hook above.
- EKS flavor or either: SSM Run Command on the node from your health-event handler.
S3 persists after the node is replaced, which is the point.

## Amazon EKS

Either run the universal SSM document against the node, or use a Kubernetes Job pinned to the
node (IRSA for S3), triggered by node-problem-detector. Minimal Job:

```yaml
apiVersion: batch/v1
kind: Job
metadata: { name: gpu-diag-collect, namespace: kube-system }
spec:
  backoffLimit: 0
  ttlSecondsAfterFinished: 3600
  template:
    spec:
      serviceAccountName: gpu-diag-sa     # IRSA role with s3:PutObject + kms:GenerateDataKey
      restartPolicy: Never
      nodeName: NODE_NAME                 # pin to the faulty node
      hostPID: true
      hostNetwork: true
      tolerations: [{ operator: Exists }]
      containers:
        - name: collector
          image: <image-with-awscli-and-nvidia-tools>
          securityContext: { privileged: true }   # read /dev/nvidia*, sysfs, kernel log
          command: ["/bin/bash","-c"]
          args: ["aws s3 cp s3://ARTIFACT_BUCKET/gpu-diag-collect.sh /tmp/c.sh && chmod +x /tmp/c.sh && /tmp/c.sh -b TRIAGE_BUCKET -p triage/$(hostname)/$(date -u +%Y%m%dT%H%M%SZ) --extended -r REGION"]
          volumeMounts:
            - { name: varlog, mountPath: /var/log }
            - { name: sysfs, mountPath: /sys, readOnly: true }
            - { name: dev, mountPath: /dev }
      volumes:
        - { name: varlog, hostPath: { path: /var/log } }
        - { name: sysfs, hostPath: { path: /sys } }
        - { name: dev, hostPath: { path: /dev } }
```

## Standalone EC2 (no orchestrator)

Alarm on the EC2 Performance Status Check and route it to SSM so collection runs before you
reboot:

```bash
aws cloudwatch put-metric-alarm --alarm-name gpu-psc-failed-i-0123... \
  --namespace AWS/EC2 --metric-name StatusCheckFailed_Performance \
  --dimensions Name=InstanceId,Value=i-0123... \
  --statistic Maximum --period 60 --evaluation-periods 1 --threshold 1 \
  --comparison-operator GreaterThanOrEqualToThreshold --treat-missing-data notBreaching --region REGION
```
Then an EventBridge rule on the alarm's `ALARM` state transition with an SSM Run Command target
(document `GpuDiagCollect-gpu-diag-collector`) targeting the instance (by tag or input-transformed
instance id). The alarm action must only COLLECT; keep it separate from any reboot/remediation.
