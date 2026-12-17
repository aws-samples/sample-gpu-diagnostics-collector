# GPU Diagnostics Collector for Amazon EC2

A lightweight, single-script diagnostic collection tool for NVIDIA GPU instances on Amazon EC2. It gathers GPU health data, driver state, fabric topology, kernel logs, and firmware inventory, then uploads everything to Amazon S3 for centralized triage.

> It collects at the **EC2 / OS / NVIDIA-driver layer only**, so it works the same whether the instance is standalone or managed by AWS ParallelCluster, SageMaker HyperPod, or Amazon EKS. See [Orchestrator-agnostic use](#orchestrator-agnostic-use).

## Overview

When GPU instances (p4d, p5, p6-b200, g5, g6e, etc.) exhibit failures such as Xid errors, NVLink faults, ECC issues, or training job hangs, rapid diagnostics collection is critical. This script automates the full collection in one pass, handles edge cases (wedged GPUs, missing tools), and produces a structured S3 artifact that teams can immediately analyze.

The script runs NVIDIA's official `nvidia-bug-report.sh` as its first step and then adds the AWS-relevant signals (firmware/vBIOS inventory, NVLink status/errors, row-remap state, Fabric Manager, EFA, PCIe) that GPU triage typically needs, so one run produces both the NVIDIA bug report and the structured evidence.

## Features

* **Comprehensive GPU state capture** - nvidia-smi, nvidia-bug-report, NVLink status/errors, ECC counts, row remapper state, GPU topology
* **Kernel & driver logs** - Xid errors, NVLink messages, NVIDIA driver messages from journalctl/dmesg
* **Fabric Manager diagnostics** - service status, version, log tail (critical for NVSwitch-based instances)
* **Firmware inventory** - VBIOS, driver version, InfoROM, GSP firmware per GPU
* **Extended mode** (`--extended`) - EFA counters, NVSwitch PCIe topology, PCIe AER registers, NUMA/DIMM info, IPMI SEL, EC2 instance metadata, kernel taint flags
* **Resilient execution** - Timeouts on hung commands (300s for nvidia-bug-report), graceful fallbacks when tools are missing, individual test pass/fail tracking
* **Flexible upload** - Directory upload (default) or single `tar.gz` archive to S3
* **Summary report** - Human-readable `summary.txt` with pass/fail status for every collection step

## Prerequisites

* NVIDIA GPU instance (Amazon EC2 p4d, p5, p6-b200, g5, g6, g6e, etc.)
* NVIDIA driver and `nvidia-smi` installed
* AWS CLI configured with permissions to write to the target S3 bucket
* Bash 4+ (default on Amazon Linux 2/2023)
* Root or sudo access (recommended for full diagnostics)

For extended mode (`--extended`):

* `ibv_devinfo` / `ibstat` (for EFA diagnostics)
* `numactl`, `dmidecode`, `ipmitool` (for hardware inventory)

> **Note on minimal AMIs:** container-optimized images (for example the EKS Amazon Linux 2023 NVIDIA AMI) often do not ship `ipmitool`, `dmidecode`, or `numactl`. On those hosts the IPMI/DIMM/NUMA extended collections no-op gracefully (they are logged as empty), and the rest of the collection is unaffected. Omit `--extended` on such hosts to reduce noise.

## Usage

```bash
# Basic collection with upload to S3
./gpu-diag-collect.sh -b my-diag-bucket -p triage/P123456789

# Extended diagnostics (EFA, NVSwitch, PCIe AER, NUMA, IPMI)
./gpu-diag-collect.sh -b my-diag-bucket -p triage/P123456789 --extended

# Compress to a single tar.gz before upload
./gpu-diag-collect.sh -b my-diag-bucket -p triage/P123456789 --tar

# Custom AWS region
./gpu-diag-collect.sh -b my-diag-bucket -p triage/P123456789 -r us-west-2
```

### Parameters

| Flag | Required | Description |
| --- | --- | --- |
| `-b` | Yes | S3 bucket name |
| `-p` | No | S3 prefix (default: `gpu-diag/<hostname>/<timestamp>`) |
| `-r` | No | AWS region (default: `us-east-1`) |
| `--tar` | No | Compress output into a single `.tar.gz` before upload |
| `--extended` | No | Include optional extended collections |
| `-h`, `--help` | No | Show usage information |

## Orchestrator-agnostic use

The collector reads only EC2/OS/NVIDIA-driver state (nvidia-smi, nvidia-bug-report, journalctl/dmesg, systemd, sysfs, IMDSv2). It does not query Slurm, Kubernetes, or HyperPod, so the output is identical across orchestrators. Only the **delivery/trigger** and the **S3 upload identity** differ:

| Environment | Deliver / trigger | Upload identity |
| --- | --- | --- |
| Standalone EC2 | SSM Run Command; auto-trigger via CloudWatch `StatusCheckFailed_Performance` to EventBridge | instance profile or bucket policy |
| AWS ParallelCluster (Slurm) | SSM, or a Slurm prolog/epilog staged via a HeadNode custom action | compute-node instance profile |
| SageMaker HyperPod | SSM node access, or a Slurm prolog on the Slurm flavor; trigger before automatic node recovery | node instance role |
| Amazon EKS | SSM Run Command, or a Kubernetes Job/DaemonSet | bucket policy on node role, or IRSA for a pod role |

> **Capture before reboot/replace.** A reboot, stop/start, or node replacement wipes GPU state, so a bug report taken afterward will not show root cause. On auto-healing orchestrators (HyperPod automatic node recovery, EKS node replacement, ParallelCluster GPU health checks) trigger the collector *before* the recovery action runs.

## Output Structure

```
s3://<bucket>/<prefix>/
├── summary.txt                  # Pass/fail status for each collection
├── nvidia-bug-report.log.gz     # Full NVIDIA bug report
├── nvidia-smi.txt               # GPU status overview
├── nvidia-smi-query.txt         # Detailed GPU query output
├── nvlink-status.txt            # NVLink link status
├── nvlink-errors.txt            # NVLink error counters
├── kernel-xid.txt               # Xid error messages
├── fabricmanager-status.txt     # Fabric Manager service state
├── firmware-inventory.txt       # Per-GPU firmware versions
├── row-remap-state.txt          # Row remapper state
├── nvidia-ecc.txt               # ECC error details
└── [extended collections...]    # With --extended flag
```

## Interpreting Results

| File | What to look for |
| --- | --- |
| `kernel-xid.txt` | Xid errors (e.g., Xid 79 = GPU fallen off bus, Xid 48 = DBE, Xid 31 = application MMU fault) |
| `nvlink-errors.txt` | Non-zero CRC or replay errors across links |
| `nvidia-ecc.txt` | Uncorrectable ECC errors (volatile or aggregate) |
| `row-remap-state.txt` | Pending row remaps or remapping failures |
| `fabricmanager-status.txt` | Fabric Manager not running = NVLink fabric down |
| `pcie-link.txt` (`--extended`) | Link running below max gen/width (degraded) |

## Security

* The script does **not** collect or transmit any credentials, private keys, or application data.
* EC2 metadata collection (in `--extended` mode) retrieves only instance identity information (instance-id, instance-type, AZ) using IMDSv2.
* Ensure the target S3 bucket has appropriate access policies and encryption configured. A least-privilege example (block public access, default SSE, TLS-only, scoped `s3:PutObject`) is provided alongside this tool.

## Changelog

### Unreleased

* **Fix:** `nvidia-bug-report` success detection no longer reports a false `WARNING - no output file found` when the report was collected. Modern `nvidia-bug-report.sh` writes `nvidia-bug-report.log.gz` with no hyphen-suffix, so the success-check glob was changed from `nvidia-bug-report-*.log.gz` to `nvidia-bug-report*.log.gz` (and the uncompressed variant likewise). The report file was always uploaded; only the `summary.txt` status line was wrong.
* **Docs:** added an "Orchestrator-agnostic use" section (ParallelCluster, SageMaker HyperPod, EKS) and a note that extended IPMI/DIMM/NUMA collections no-op on minimal/container AMIs.

## License

This library is licensed under the MIT-0 License. See the LICENSE file.

## Contributing

See CONTRIBUTING for guidelines on how to contribute to this project.
