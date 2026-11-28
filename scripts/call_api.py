#!/usr/bin/env python3
# Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.
# SPDX-License-Identifier: Apache-2.0
"""调用示例（客户后端集成参考）：请求头 x-api-key（默认）；接口启用 requireSigV4 时加 --sigv4。

API Key 从环境变量 KIRO_API_KEY 读取，不要写进代码或日志。
--sigv4 时 AWS 凭证来自标准凭证链（环境变量 / ~/.aws / IAM Roles Anywhere / 实例角色）。

  export KIRO_API_URL=https://xxxx.execute-api.us-east-1.amazonaws.com/v1/users
  export KIRO_API_KEY=...            # aws apigateway get-api-key --api-key <id> --include-value
  python3 scripts/call_api.py create --email zhang.san@example.com --name 张三 --mode SUBSCRIPTION --tier PRO --request-id FS-001
  python3 scripts/call_api.py create --email li.si@example.com --name 李四 --mode CREDIT_SHARING
  python3 scripts/call_api.py get    --email zhang.san@example.com
  python3 scripts/call_api.py delete --email zhang.san@example.com --request-id FS-OFF-001
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request



def call(method: str, url: str, api_key: str, region: str, query=None, body=None, sigv4: bool = False):
    if query:
        url = url + "?" + urllib.parse.urlencode(query)
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"x-api-key": api_key}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if sigv4:
        import boto3
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest

        creds = boto3.Session().get_credentials().get_frozen_credentials()
        req = AWSRequest(method=method, url=url, data=data, headers=headers)
        SigV4Auth(creds, "execute-api", region).add_auth(req)
        headers = dict(req.headers.items())
    http_req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(http_req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8") or "{}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["create", "get", "delete"])
    ap.add_argument("--email", required=True)
    ap.add_argument("--name", help="员工姓名（create 必填）")
    ap.add_argument("--mode", choices=["SUBSCRIPTION", "CREDIT_SHARING"])
    ap.add_argument("--tier", choices=["PRO", "PRO_PLUS", "PRO_MAX", "POWER"])
    ap.add_argument("--request-id", help="飞书审批单号，写入审计日志")
    ap.add_argument("--url", default=os.environ.get("KIRO_API_URL"))
    ap.add_argument("--region", default=None, help="API 所在区域，默认从 URL 解析（仅 --sigv4 需要）")
    ap.add_argument("--sigv4", action="store_true", help="接口启用了 requireSigV4 时使用")
    args = ap.parse_args()

    api_key = os.environ.get("KIRO_API_KEY")
    if not args.url or not api_key:
        print("请设置 KIRO_API_URL 和 KIRO_API_KEY 环境变量", file=sys.stderr)
        return 2
    region = args.region or urllib.parse.urlparse(args.url).hostname.split(".")[2]

    if args.action == "create":
        body = {"email": args.email, "displayName": args.name, "mode": args.mode}
        if args.tier:
            body["tier"] = args.tier
        if args.request_id:
            body["requestId"] = args.request_id
        status, payload = call("POST", args.url, api_key, region, body=body, sigv4=args.sigv4)
    elif args.action == "get":
        status, payload = call("GET", args.url, api_key, region, query={"email": args.email}, sigv4=args.sigv4)
    else:
        query = {"email": args.email}
        if args.request_id:
            query["requestId"] = args.request_id
        status, payload = call("DELETE", args.url, api_key, region, query=query, sigv4=args.sigv4)

    print(status)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload.get("success") else 1


if __name__ == "__main__":
    sys.exit(main())
