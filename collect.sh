#!/usr/bin/env bash
# Collect GPU diagnostics from ONE instance the caller specifies.
# Usage: ./collect.sh <instance-id> [region] [stack-name]
set -euo pipefail

INSTANCE="${1:?usage: collect.sh <instance-id> [region] [stack-name]}"
REGION="${2:-us-east-1}"
STACK="${3:-gpu-diag-collector}"
DOC="GpuDiagCollect-${STACK}"
ACCT=$(aws sts get-caller-identity --query Account --output text)
BUCKET="gpu-diag-evidence-${ACCT}-${REGION}"

echo "Instance : ${INSTANCE}"
echo "Region   : ${REGION}"
echo "Document : ${DOC}"

CMD=$(aws ssm send-command --region "$REGION" \
  --document-name "$DOC" \
  --instance-ids "$INSTANCE" \
  --parameters 'extended=--extended' \
  --timeout-seconds 1200 \
  --query 'Command.CommandId' --output text)
echo "CommandId: ${CMD}"

aws ssm wait command-executed --region "$REGION" --command-id "$CMD" --instance-id "$INSTANCE" 2>/dev/null || true
STATUS=$(aws ssm get-command-invocation --region "$REGION" --command-id "$CMD" --instance-id "$INSTANCE" --query Status --output text)
echo "Status   : ${STATUS}"

# The collector prints the exact S3 path on its last lines.
aws ssm get-command-invocation --region "$REGION" --command-id "$CMD" --instance-id "$INSTANCE" \
  --query StandardOutputContent --output text | grep -E 'Results at:|Upload (SUCCESS|FAILED)' || true

echo "Fetch    : aws s3 sync s3://${BUCKET}/triage/ ./evidence"
