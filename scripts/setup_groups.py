#!/usr/bin/env python3
# Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.
# SPDX-License-Identifier: Apache-2.0
"""检查 / 创建配置文件中的方案组（只用公开 identitystore API）。

用法：
  python3 scripts/setup_groups.py config/prod.json            # 只检查（默认）
  python3 scripts/setup_groups.py config/prod.json --apply    # 缺失的方案组自动创建
  python3 scripts/setup_groups.py config/test.json --apply --include-protected

创建组之后，还需要管理员在 Kiro 控制台把各组绑定到对应方案（这一步没有公开 API）：
  - 订阅档位组：Kiro 控制台 → Users & Groups / Subscriptions → Add group → 选择档位
  - CREDIT_SHARING 组：Kiro 控制台 → Credit Sharing → Kiro Access Groups → Add group
"""
from __future__ import annotations

import argparse
import json
import sys

import boto3
from botocore.exceptions import ClientError


def group_id(client, store_id: str, name: str):
    try:
        return client.get_group_id(
            IdentityStoreId=store_id,
            AlternateIdentifier={"UniqueAttribute": {"AttributePath": "displayName", "AttributeValue": name}},
        )["GroupId"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceNotFoundException":
            return None
        raise


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("config")
    ap.add_argument("--apply", action="store_true", help="创建缺失的组")
    ap.add_argument("--include-protected", action="store_true", help="同时创建缺失的受保护组")
    args = ap.parse_args()

    with open(args.config, encoding="utf-8") as f:
        cfg = json.load(f)
    client = boto3.client("identitystore", region_name=cfg["idcRegion"])
    store = cfg["identityStoreId"]

    wanted = [(plan, name, "方案组") for plan, name in cfg["planGroups"].items() if name]
    if args.include_protected:
        wanted += [("PROTECTED", name, "受保护组") for name in cfg.get("protectedGroups", [])]

    missing = 0
    for plan, name, kind in wanted:
        gid = group_id(client, store, name)
        if gid:
            print(f"[OK]      {kind} {plan:<15} {name:<28} {gid}")
            continue
        if not args.apply:
            missing += 1
            print(f"[MISSING] {kind} {plan:<15} {name}")
            continue
        gid = client.create_group(
            IdentityStoreId=store,
            DisplayName=name,
            Description=f"Kiro {plan} (managed by kiro-subscription-api)" if plan != "PROTECTED" else "Protected from API deletion",
        )["GroupId"]
        print(f"[CREATED] {kind} {plan:<15} {name:<28} {gid}")

    if missing:
        print(f"\n{missing} 个组不存在。加 --apply 自动创建，然后到 Kiro 控制台绑定方案。")
        return 1
    print("\n提醒：请确认各方案组已在 Kiro 控制台绑定到对应订阅档位 / Credit Sharing。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
