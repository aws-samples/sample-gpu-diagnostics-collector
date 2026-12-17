#!/usr/bin/env python3
"""Generate a hardened, self-contained CloudFormation template for the GPU diagnostics collector.

Security posture (AWS Well-Architected Security pillar):
- S3: block public access, SSE-KMS (customer managed key) + bucket keys, versioning,
  TLS-only, ACLs disabled (BucketOwnerEnforced), lifecycle expiry, server access logging.
- IAM least privilege split by function: node upload-only (+kms generate), operator
  read-only (+kms decrypt), operator run-only (SendCommand on THIS document, to
  tag-scoped instances).
- Optional aws:SourceVpce restriction on node uploads.
- CloudWatch alarm on bucket size (denial-of-wallet guardrail).
"""
import base64, json, os

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "gpu-diag-collect.sh")
with open(SCRIPT, "rb") as f:
    b64 = base64.b64encode(f.read()).decode()

ssm_content = {
    "schemaVersion": "2.2",
    "description": "Self-contained GPU diagnostics collector (pinned script embedded).",
    "parameters": {
        "triageBucket": {"type": "String", "default": {"Fn::Sub": "${EvidenceBucket}"}},
        "s3Prefix": {"type": "String", "default": ""},
        "extended": {"type": "String", "default": "--extended", "allowedValues": ["", "--extended"]},
        "region": {"type": "String", "default": {"Fn::Sub": "${AWS::Region}"}},
    },
    "mainSteps": [{
        "action": "aws:runShellScript", "name": "collectGpuDiagnostics",
        "inputs": {"timeoutSeconds": "1200", "runCommand": [
            "set -euo pipefail",
            "echo '%s' | base64 -d > /tmp/gpu-diag-collect.sh" % b64,
            "chmod +x /tmp/gpu-diag-collect.sh",
            "PFX='{{ s3Prefix }}'",
            "if [ -z \"$PFX\" ]; then PFX=triage/$(hostname)/$(date -u +%Y%m%dT%H%M%SZ); fi",
            "sudo /tmp/gpu-diag-collect.sh -b '{{ triageBucket }}' -p \"$PFX\" {{ extended }} -r '{{ region }}'",
            "rm -f /tmp/gpu-diag-collect.sh",
        ]},
    }],
}

template = {
    "AWSTemplateFormatVersion": "2010-09-09",
    "Description": "Hardened GPU Diagnostics Collector: KMS-encrypted, versioned, access-logged "
                   "evidence bucket; self-contained SSM Run Command document; least-privilege "
                   "node/operator policies; optional VPC-endpoint restriction and size alarm.",
    "Parameters": {
        "NodeRoleArn": {"Type": "String", "Default": "",
            "Description": "Optional GPU node IAM role ARN; if set, granted upload-only via bucket policy."},
        "RetentionDays": {"Type": "Number", "Default": 30,
            "Description": "Days before evidence auto-expires."},
        "S3VpcEndpointId": {"Type": "String", "Default": "",
            "Description": "Optional S3 gateway VPC endpoint id; if set, node uploads must originate from it."},
        "MaxBucketSizeBytes": {"Type": "Number", "Default": 53687091200,
            "Description": "Alarm threshold on bucket size (default 50 GiB) to catch runaway uploads."},
        "AlarmSnsTopicArn": {"Type": "String", "Default": "",
            "Description": "Optional SNS topic ARN for the bucket-size alarm."},
        "EnableObjectLock": {"Type": "String", "Default": "false", "AllowedValues": ["true", "false"],
            "Description": "Set true at first deploy to make stored evidence undeletable for the retention period (S3 Object Lock, set only at bucket creation)."},
        "ObjectLockDays": {"Type": "Number", "Default": 7,
            "Description": "Retention period in days when EnableObjectLock is true (GOVERNANCE mode; use COMPLIANCE in code for no override)."},
    },
    "Conditions": {
        "HasNodeRole": {"Fn::Not": [{"Fn::Equals": [{"Ref": "NodeRoleArn"}, ""]}]},
        "HasVpce": {"Fn::Not": [{"Fn::Equals": [{"Ref": "S3VpcEndpointId"}, ""]}]},
        "HasAlarmTopic": {"Fn::Not": [{"Fn::Equals": [{"Ref": "AlarmSnsTopicArn"}, ""]}]},
        "EnableLock": {"Fn::Equals": [{"Ref": "EnableObjectLock"}, "true"]},
    },
    "Resources": {
        "EvidenceKey": {
            "Type": "AWS::KMS::Key",
            "Properties": {
                "Description": "CMK for GPU diagnostics evidence at rest.",
                "EnableKeyRotation": True,
                "KeyPolicy": {"Version": "2012-10-17", "Statement": [
                    {"Sid": "EnableAccountAdmin", "Effect": "Allow",
                     "Principal": {"AWS": {"Fn::Sub": "arn:${AWS::Partition}:iam::${AWS::AccountId}:root"}},
                     "Action": "kms:*", "Resource": "*"},
                    {"Fn::If": ["HasNodeRole",
                        {"Sid": "AllowNodeRoleEncrypt", "Effect": "Allow",
                         "Principal": {"AWS": {"Ref": "NodeRoleArn"}},
                         "Action": ["kms:GenerateDataKey", "kms:Decrypt"], "Resource": "*"},
                        {"Ref": "AWS::NoValue"}]}]},
            },
        },
        "EvidenceKeyAlias": {
            "Type": "AWS::KMS::Alias",
            "Properties": {"AliasName": {"Fn::Sub": "alias/gpu-diag-evidence-${AWS::StackName}"},
                           "TargetKeyId": {"Ref": "EvidenceKey"}},
        },
        "LogBucket": {
            "Type": "AWS::S3::Bucket",
            "Properties": {
                "BucketName": {"Fn::Sub": "gpu-diag-logs-${AWS::AccountId}-${AWS::Region}"},
                "BucketEncryption": {"ServerSideEncryptionConfiguration": [
                    {"ServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]},
                "PublicAccessBlockConfiguration": {"BlockPublicAcls": True, "IgnorePublicAcls": True,
                    "BlockPublicPolicy": True, "RestrictPublicBuckets": True},
                "OwnershipControls": {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]},
                "LifecycleConfiguration": {"Rules": [
                    {"Id": "ExpireLogs", "Status": "Enabled", "ExpirationInDays": 90}]},
            },
        },
        "LogBucketPolicy": {
            "Type": "AWS::S3::BucketPolicy",
            "Properties": {"Bucket": {"Ref": "LogBucket"}, "PolicyDocument": {
                "Version": "2012-10-17", "Statement": [
                    {"Sid": "DenyInsecureTransport", "Effect": "Deny", "Principal": "*",
                     "Action": "s3:*",
                     "Resource": [{"Fn::GetAtt": ["LogBucket", "Arn"]}, {"Fn::Sub": "${LogBucket.Arn}/*"}],
                     "Condition": {"Bool": {"aws:SecureTransport": "false"}}},
                    {"Sid": "AllowS3ServerAccessLogging", "Effect": "Allow",
                     "Principal": {"Service": "logging.s3.amazonaws.com"},
                     "Action": "s3:PutObject", "Resource": {"Fn::Sub": "${LogBucket.Arn}/s3-access/*"},
                     "Condition": {
                         "ArnLike": {"aws:SourceArn": {"Fn::Sub": "arn:${AWS::Partition}:s3:::gpu-diag-evidence-${AWS::AccountId}-${AWS::Region}"}},
                         "StringEquals": {"aws:SourceAccount": {"Ref": "AWS::AccountId"}}}},
                ]}},
        },
        "EvidenceBucket": {
            "Type": "AWS::S3::Bucket",
            "DependsOn": "LogBucketPolicy",
            "Properties": {
                "BucketName": {"Fn::Sub": "gpu-diag-evidence-${AWS::AccountId}-${AWS::Region}"},
                "BucketEncryption": {"ServerSideEncryptionConfiguration": [
                    {"ServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms",
                        "KMSMasterKeyID": {"Fn::GetAtt": ["EvidenceKey", "Arn"]}},
                     "BucketKeyEnabled": True}]},
                "VersioningConfiguration": {"Status": "Enabled"},
                "ObjectLockEnabled": {"Fn::If": ["EnableLock", True, {"Ref": "AWS::NoValue"}]},
                "ObjectLockConfiguration": {"Fn::If": ["EnableLock",
                    {"ObjectLockEnabled": "Enabled",
                     "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Days": {"Ref": "ObjectLockDays"}}}},
                    {"Ref": "AWS::NoValue"}]},
                "PublicAccessBlockConfiguration": {"BlockPublicAcls": True, "IgnorePublicAcls": True,
                    "BlockPublicPolicy": True, "RestrictPublicBuckets": True},
                "OwnershipControls": {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]},
                "LoggingConfiguration": {"DestinationBucketName": {"Ref": "LogBucket"},
                                         "LogFilePrefix": "s3-access/"},
                "LifecycleConfiguration": {"Rules": [
                    {"Id": "ExpireTriage", "Status": "Enabled", "Prefix": "triage/",
                     "ExpirationInDays": {"Ref": "RetentionDays"},
                     "NoncurrentVersionExpiration": {"NoncurrentDays": {"Ref": "RetentionDays"}}}]},
                "Tags": [{"Key": "Project", "Value": "gpu-diag-collector"},
                         {"Key": "DataClass", "Value": "gpu-diagnostics"}],
            },
        },
        "EvidenceBucketPolicy": {
            "Type": "AWS::S3::BucketPolicy",
            "Properties": {"Bucket": {"Ref": "EvidenceBucket"}, "PolicyDocument": {
                "Version": "2012-10-17", "Statement": [
                    {"Sid": "DenyInsecureTransport", "Effect": "Deny", "Principal": "*",
                     "Action": "s3:*",
                     "Resource": [{"Fn::GetAtt": ["EvidenceBucket", "Arn"]}, {"Fn::Sub": "${EvidenceBucket.Arn}/*"}],
                     "Condition": {"Bool": {"aws:SecureTransport": "false"}}},
                    {"Fn::If": ["HasNodeRole",
                        {"Sid": "AllowNodeRolePutOnly", "Effect": "Allow",
                         "Principal": {"AWS": {"Ref": "NodeRoleArn"}},
                         "Action": ["s3:PutObject"],
                         "Resource": {"Fn::Sub": "${EvidenceBucket.Arn}/triage/*"},
                         "Condition": {"Fn::If": ["HasVpce",
                             {"StringEquals": {"aws:SourceVpce": {"Ref": "S3VpcEndpointId"}}},
                             {"Ref": "AWS::NoValue"}]}},
                        {"Ref": "AWS::NoValue"}]},
                ]}},
        },
        "CollectorNodePolicy": {
            "Type": "AWS::IAM::ManagedPolicy",
            "Properties": {"Description": "GPU node: upload-only + KMS encrypt (least privilege).",
                "PolicyDocument": {"Version": "2012-10-17", "Statement": [
                    {"Sid": "PutEvidenceOnly", "Effect": "Allow", "Action": ["s3:PutObject"],
                     "Resource": {"Fn::Sub": "${EvidenceBucket.Arn}/triage/*"}},
                    {"Sid": "KmsEncryptForUpload", "Effect": "Allow",
                     "Action": ["kms:GenerateDataKey", "kms:Decrypt"],
                     "Resource": {"Fn::GetAtt": ["EvidenceKey", "Arn"]}},
                ]}},
        },
        "OperatorReadPolicy": {
            "Type": "AWS::IAM::ManagedPolicy",
            "Properties": {"Description": "Evidence fetcher: read-only + KMS decrypt, prefix-scoped.",
                "PolicyDocument": {"Version": "2012-10-17", "Statement": [
                    {"Sid": "GetEvidence", "Effect": "Allow", "Action": ["s3:GetObject", "s3:GetObjectVersion"],
                     "Resource": {"Fn::Sub": "${EvidenceBucket.Arn}/triage/*"}},
                    {"Sid": "ListTriageOnly", "Effect": "Allow", "Action": ["s3:ListBucket"],
                     "Resource": {"Fn::GetAtt": ["EvidenceBucket", "Arn"]},
                     "Condition": {"StringLike": {"s3:prefix": ["triage/*"]}}},
                    {"Sid": "KmsDecrypt", "Effect": "Allow", "Action": ["kms:Decrypt"],
                     "Resource": {"Fn::GetAtt": ["EvidenceKey", "Arn"]}},
                ]}},
        },
        "OperatorRunPolicy": {
            "Type": "AWS::IAM::ManagedPolicy",
            "Properties": {"Description": "Collector invoker: SendCommand on THIS document to tagged nodes only.",
                "PolicyDocument": {"Version": "2012-10-17", "Statement": [
                    {"Sid": "SendToThisDocument", "Effect": "Allow", "Action": ["ssm:SendCommand"],
                     "Resource": {"Fn::Sub": "arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:document/GpuDiagCollect-${AWS::StackName}"}},
                    {"Sid": "SendToTaggedInstancesOnly", "Effect": "Allow", "Action": ["ssm:SendCommand"],
                     "Resource": {"Fn::Sub": "arn:${AWS::Partition}:ec2:${AWS::Region}:${AWS::AccountId}:instance/*"},
                     "Condition": {"StringEquals": {"ssm:resourceTag/gpu-diag": "enabled"}}},
                    {"Sid": "MonitorInvocations", "Effect": "Allow",
                     "Action": ["ssm:GetCommandInvocation", "ssm:ListCommandInvocations", "ssm:ListCommands"],
                     "Resource": "*"},
                ]}},
        },
        "GpuDiagDocument": {
            "Type": "AWS::SSM::Document",
            "Properties": {"Name": {"Fn::Sub": "GpuDiagCollect-${AWS::StackName}"},
                "DocumentType": "Command", "DocumentFormat": "JSON", "UpdateMethod": "NewVersion",
                "Content": ssm_content},
        },
        "EvidenceSizeAlarm": {
            "Type": "AWS::CloudWatch::Alarm",
            "Properties": {
                "AlarmDescription": "GPU evidence bucket larger than expected (possible runaway uploads).",
                "Namespace": "AWS/S3", "MetricName": "BucketSizeBytes",
                "Dimensions": [{"Name": "BucketName", "Value": {"Ref": "EvidenceBucket"}},
                               {"Name": "StorageType", "Value": "StandardStorage"}],
                "Statistic": "Maximum", "Period": 86400, "EvaluationPeriods": 1,
                "Threshold": {"Ref": "MaxBucketSizeBytes"},
                "ComparisonOperator": "GreaterThanThreshold", "TreatMissingData": "notBreaching",
                "AlarmActions": {"Fn::If": ["HasAlarmTopic", [{"Ref": "AlarmSnsTopicArn"}], {"Ref": "AWS::NoValue"}]},
            },
        },
    },
    "Outputs": {
        "EvidenceBucketName": {"Value": {"Ref": "EvidenceBucket"}},
        "LogBucketName": {"Value": {"Ref": "LogBucket"}},
        "KmsKeyArn": {"Value": {"Fn::GetAtt": ["EvidenceKey", "Arn"]}},
        "SsmDocumentName": {"Value": {"Ref": "GpuDiagDocument"}},
        "NodePolicyArn": {"Value": {"Ref": "CollectorNodePolicy"}},
        "OperatorReadPolicyArn": {"Value": {"Ref": "OperatorReadPolicy"}},
        "OperatorRunPolicyArn": {"Value": {"Ref": "OperatorRunPolicy"}},
        "TagNodeCommand": {"Description": "Tag a GPU node so OperatorRunPolicy may target it.",
            "Value": {"Fn::Sub": "aws ec2 create-tags --resources <INSTANCE_ID> --tags Key=gpu-diag,Value=enabled --region ${AWS::Region}"}},
        "CollectCommand": {"Value": {"Fn::Sub":
            "aws ssm send-command --document-name GpuDiagCollect-${AWS::StackName} --instance-ids <INSTANCE_ID> --region ${AWS::Region}"}},
        "FetchCommand": {"Value": {"Fn::Sub":
            "aws s3 sync s3://gpu-diag-evidence-${AWS::AccountId}-${AWS::Region}/triage ./evidence"}},
    },
}

out = os.path.join(HERE, "gpu-diag-collector.template.json")
with open(out, "w") as f:
    json.dump(template, f, indent=2)
print("wrote", out)
