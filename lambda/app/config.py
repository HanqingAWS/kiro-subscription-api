# Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.
# SPDX-License-Identifier: Apache-2.0
"""运行时配置（由 CDK 根据 config/<env>.json 注入为环境变量）。"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Dict, Mapping, Tuple

MODES = ("SUBSCRIPTION", "CREDIT_SHARING")
TIERS = ("PRO", "PRO_PLUS", "PRO_MAX", "POWER")
# 方案键：订阅档位 + 共享额度
PLAN_KEYS = TIERS + ("CREDIT_SHARING",)

PLAN_LABELS = {
    "PRO": "Pro 订阅",
    "PRO_PLUS": "Pro+ 订阅",
    "PRO_MAX": "Pro Max 订阅",
    "POWER": "Power 订阅",
    "CREDIT_SHARING": "Credit Sharing（共享额度）",
}

# 本 API 创建的用户会打上这个 UserType，用于识别“由本系统管理的账号”
MANAGED_USER_TYPE = "KiroSubscriptionApi"


def plan_key_of(mode: str, tier: str = "") -> str:
    return tier if mode == "SUBSCRIPTION" else "CREDIT_SHARING"


def plan_mode_tier(plan_key: str) -> Tuple[str, str]:
    """方案键 -> (mode, tier)。"""
    if plan_key == "CREDIT_SHARING":
        return "CREDIT_SHARING", ""
    return "SUBSCRIPTION", plan_key


@dataclass(frozen=True)
class Config:
    idc_region: str
    identity_store_id: str
    portal_url: str
    plan_groups: Dict[str, str] = field(default_factory=dict)
    protected_groups: Tuple[str, ...] = ()
    group_cache_ttl_seconds: int = 300

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "Config":
        missing = [k for k in ("IDC_REGION", "IDENTITY_STORE_ID", "PORTAL_URL") if not env.get(k)]
        if missing:
            raise ValueError(f"缺少环境变量：{', '.join(missing)}")

        plan_groups = json.loads(env.get("PLAN_GROUPS") or "{}")
        if not isinstance(plan_groups, dict):
            raise ValueError("PLAN_GROUPS 必须是 JSON 对象")
        unknown = sorted(set(plan_groups) - set(PLAN_KEYS))
        if unknown:
            raise ValueError(f"PLAN_GROUPS 含未知方案：{unknown}，可选：{list(PLAN_KEYS)}")
        plan_groups = {k: str(v).strip() for k, v in plan_groups.items() if v and str(v).strip()}
        if not plan_groups:
            raise ValueError("PLAN_GROUPS 至少需要配置一个方案")
        names = list(plan_groups.values())
        if len(set(names)) != len(names):
            raise ValueError("PLAN_GROUPS 中不同方案不能映射到同一个组")

        protected = json.loads(env.get("PROTECTED_GROUPS") or "[]")
        if not isinstance(protected, list):
            raise ValueError("PROTECTED_GROUPS 必须是 JSON 数组")
        protected_groups = tuple(str(p).strip() for p in protected if str(p).strip())
        overlap = set(protected_groups) & set(names)
        if overlap:
            raise ValueError(f"方案组不能同时是受保护组：{sorted(overlap)}")

        return cls(
            idc_region=env["IDC_REGION"],
            identity_store_id=env["IDENTITY_STORE_ID"],
            portal_url=env["PORTAL_URL"],
            plan_groups=plan_groups,
            protected_groups=protected_groups,
            group_cache_ttl_seconds=int(env.get("GROUP_CACHE_TTL_SECONDS") or 300),
        )

    def enabled_plan_labels(self) -> str:
        return "、".join(PLAN_LABELS[k] for k in PLAN_KEYS if k in self.plan_groups)
