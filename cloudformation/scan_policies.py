#!/usr/bin/env python3
"""Run IAM Access Analyzer validate-policy over every policy in the template.

Resolves CloudFormation intrinsics to concrete example ARNs so Access Analyzer can lint
the real policy shape (it cannot parse Fn::Sub/GetAtt/Ref/If directly).
"""
import json, os, re, sys, boto3

HERE = os.path.dirname(os.path.abspath(__file__))
tpl = json.load(open(os.path.join(HERE, "gpu-diag-collector.template.json")))

M = {
    "AWS::AccountId": "123456789012", "AWS::Region": "us-east-1", "AWS::Partition": "aws",
    "AWS::StackName": "gpu-diag-collector",
    "NodeRoleArn": "arn:aws:iam::123456789012:role/example-node",
    "S3VpcEndpointId": "vpce-0abc1234",
    "EvidenceBucket": "gpu-diag-evidence-123456789012-us-east-1",
    "EvidenceBucket.Arn": "arn:aws:s3:::gpu-diag-evidence-123456789012-us-east-1",
    "LogBucket": "gpu-diag-logs-123456789012-us-east-1",
    "LogBucket.Arn": "arn:aws:s3:::gpu-diag-logs-123456789012-us-east-1",
    "EvidenceKey.Arn": "arn:aws:kms:us-east-1:123456789012:key/00000000-0000-0000-0000-000000000000",
}

def sub(s):
    return re.sub(r"\$\{([^}]+)\}", lambda m: M.get(m.group(1), m.group(1)), s)

def resolve(node):
    if isinstance(node, dict):
        if set(node) == {"Fn::Sub"}:
            v = node["Fn::Sub"]
            return sub(v if isinstance(v, str) else v[0])
        if set(node) == {"Fn::GetAtt"}:
            a = node["Fn::GetAtt"]; return M[".".join(a) if isinstance(a, list) else a]
        if set(node) == {"Ref"}:
            return M.get(node["Ref"], node["Ref"])
        if set(node) == {"Fn::If"}:
            return resolve(node["Fn::If"][1])   # assume condition true
        return {k: resolve(v) for k, v in node.items()}
    if isinstance(node, list):
        return [resolve(x) for x in node]
    return node

targets = [
    ("CollectorNodePolicy", "IDENTITY_POLICY", ["CollectorNodePolicy", "Properties", "PolicyDocument"]),
    ("OperatorReadPolicy", "IDENTITY_POLICY", ["OperatorReadPolicy", "Properties", "PolicyDocument"]),
    ("OperatorRunPolicy", "IDENTITY_POLICY", ["OperatorRunPolicy", "Properties", "PolicyDocument"]),
    ("EvidenceBucketPolicy", "RESOURCE_POLICY", ["EvidenceBucketPolicy", "Properties", "PolicyDocument"]),
    ("LogBucketPolicy", "RESOURCE_POLICY", ["LogBucketPolicy", "Properties", "PolicyDocument"]),
    ("EvidenceKey(KeyPolicy)", "RESOURCE_POLICY", ["EvidenceKey", "Properties", "KeyPolicy"]),
]

aa = boto3.client("accessanalyzer", region_name="us-east-1")
total = {"ERROR": 0, "SECURITY_WARNING": 0, "WARNING": 0, "SUGGESTION": 0}
for name, ptype, path in targets:
    node = tpl["Resources"]
    for p in path:
        node = node[p]
    doc = json.dumps(resolve(node))
    findings = aa.validate_policy(policyDocument=doc, policyType=ptype).get("findings", [])
    counts = {}
    for f in findings:
        counts[f["findingType"]] = counts.get(f["findingType"], 0) + 1
        total[f["findingType"]] = total.get(f["findingType"], 0) + 1
    print(f"\n=== {name} ({ptype}) ===")
    print("  findings:", counts or "NONE")
    for f in findings:
        detail = f.get("findingDetails", "").strip().replace("\n", " ")
        print(f"  - [{f['findingType']}] {f.get('issueCode','')}: {detail[:160]}")

print("\n=== TOTAL ===", total)
