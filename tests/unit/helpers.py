# Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.
# SPDX-License-Identifier: Apache-2.0
"""单元测试公共工具：把 lambda/ 加入 sys.path，并提供模拟 identitystore 语义的 Fake 客户端。"""
from __future__ import annotations

import os
import sys
import uuid
from typing import Any, Dict, List, Optional, Tuple

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "lambda"))

from botocore.exceptions import ClientError  # noqa: E402

from app.config import Config  # noqa: E402
from app.idc import IdentityStore  # noqa: E402
from app.service import ProvisioningService, RequestContext  # noqa: E402

STORE_ID = "d-1234567890"


def client_error(code: str, message: str = "", op: str = "Op", reason: Optional[str] = None) -> ClientError:
    resp: Dict[str, Any] = {"Error": {"Code": code, "Message": message}, "ResponseMetadata": {"HTTPStatusCode": 400}}
    if reason:
        resp["Reason"] = reason
    return ClientError(resp, op)


class FakeIdentityStoreClient:
    """尽量贴近真实 identitystore 行为的内存实现。

    - userName 唯一（不区分大小写）；邮箱唯一（不区分大小写）
    - GetUserId(emails.value) 按原样精确匹配（用于测试大小写回退逻辑）
    - DeleteUser 同时清理组成员关系
    """

    def __init__(self, store_id: str = STORE_ID, page_size: int = 100) -> None:
        self.store_id = store_id
        self.page_size = page_size
        self.users: Dict[str, Dict[str, Any]] = {}
        self.groups: Dict[str, str] = {}
        self.memberships: Dict[str, Tuple[str, str]] = {}
        self.failures: Dict[str, List[Exception]] = {}
        self.calls: List[Tuple[str, Dict[str, Any]]] = []

    # ------------------------------------------------------------ test setup
    def add_group(self, name: str) -> str:
        gid = str(uuid.uuid4())
        self.groups[gid] = name
        return gid

    def add_user(self, user_name: str, email: str, display: str = "测试用户", user_type: Optional[str] = None) -> str:
        uid = str(uuid.uuid4())
        user: Dict[str, Any] = {
            "UserId": uid,
            "UserName": user_name,
            "DisplayName": display,
            "Emails": [{"Value": email, "Type": "work", "Primary": True}],
            "IdentityStoreId": self.store_id,
        }
        if user_type:
            user["UserType"] = user_type
        self.users[uid] = user
        return uid

    def add_membership(self, gid: str, uid: str) -> str:
        mid = str(uuid.uuid4())
        self.memberships[mid] = (gid, uid)
        return mid

    def fail_next(self, op: str, exc: Exception, times: int = 1) -> None:
        self.failures.setdefault(op, []).extend([exc] * times)

    def groups_of(self, uid: str) -> List[str]:
        return sorted(self.groups[g] for g, u in self.memberships.values() if u == uid)

    def ops(self) -> List[str]:
        return [c[0] for c in self.calls]

    # --------------------------------------------------------------- helpers
    def _enter(self, op: str, kwargs: Dict[str, Any]) -> None:
        self.calls.append((op, kwargs))
        if kwargs.get("IdentityStoreId") != self.store_id:
            raise client_error("ValidationException", "bad store", op)
        queue = self.failures.get(op)
        if queue:
            exc = queue.pop(0)
            if not queue:
                del self.failures[op]
            raise exc

    # ------------------------------------------------------------- boto3 API
    def get_user_id(self, **kw: Any) -> Dict[str, Any]:
        self._enter("get_user_id", kw)
        ua = kw["AlternateIdentifier"]["UniqueAttribute"]
        path, value = ua["AttributePath"], ua["AttributeValue"]
        for uid, u in self.users.items():
            if path == "userName" and u["UserName"].lower() == value.lower():
                return {"UserId": uid, "IdentityStoreId": self.store_id}
            if path == "emails.value" and any(e["Value"] == value for e in u.get("Emails", [])):
                return {"UserId": uid, "IdentityStoreId": self.store_id}
        raise client_error("ResourceNotFoundException", "USER not found", "GetUserId")

    def describe_user(self, **kw: Any) -> Dict[str, Any]:
        self._enter("describe_user", kw)
        user = self.users.get(kw["UserId"])
        if not user:
            raise client_error("ResourceNotFoundException", "USER not found", "DescribeUser")
        return dict(user)

    def create_user(self, **kw: Any) -> Dict[str, Any]:
        self._enter("create_user", kw)
        email = kw["Emails"][0]["Value"]
        for u in self.users.values():
            if u["UserName"].lower() == kw["UserName"].lower() or any(
                e["Value"].lower() == email.lower() for e in u.get("Emails", [])
            ):
                raise client_error(
                    "ConflictException",
                    "Duplicate UserName or Email",
                    "CreateUser",
                    reason="UNIQUENESS_CONSTRAINT_VIOLATION",
                )
        uid = str(uuid.uuid4())
        user = {k: v for k, v in kw.items() if k != "IdentityStoreId"}
        user.update({"UserId": uid, "IdentityStoreId": self.store_id})
        self.users[uid] = user
        return {"UserId": uid, "IdentityStoreId": self.store_id}

    def delete_user(self, **kw: Any) -> Dict[str, Any]:
        self._enter("delete_user", kw)
        uid = kw["UserId"]
        if uid not in self.users:
            raise client_error("ResourceNotFoundException", "USER not found", "DeleteUser")
        del self.users[uid]
        for mid in [m for m, (_, u) in self.memberships.items() if u == uid]:
            del self.memberships[mid]
        return {}

    def get_group_id(self, **kw: Any) -> Dict[str, Any]:
        self._enter("get_group_id", kw)
        value = kw["AlternateIdentifier"]["UniqueAttribute"]["AttributeValue"]
        for gid, name in self.groups.items():
            if name == value:
                return {"GroupId": gid, "IdentityStoreId": self.store_id}
        raise client_error("ResourceNotFoundException", "GROUP not found", "GetGroupId")

    def create_group_membership(self, **kw: Any) -> Dict[str, Any]:
        self._enter("create_group_membership", kw)
        gid, uid = kw["GroupId"], kw["MemberId"]["UserId"]
        if gid not in self.groups or uid not in self.users:
            raise client_error("ResourceNotFoundException", "not found", "CreateGroupMembership")
        if (gid, uid) in self.memberships.values():
            raise client_error("ConflictException", "exists", "CreateGroupMembership", reason="UNIQUENESS_CONSTRAINT_VIOLATION")
        mid = self.add_membership(gid, uid)
        return {"MembershipId": mid, "IdentityStoreId": self.store_id}

    def list_group_memberships_for_member(self, **kw: Any) -> Dict[str, Any]:
        self._enter("list_group_memberships_for_member", kw)
        uid = kw["MemberId"]["UserId"]
        items = [
            {"IdentityStoreId": self.store_id, "MembershipId": mid, "GroupId": gid, "MemberId": {"UserId": u}}
            for mid, (gid, u) in sorted(self.memberships.items())
            if u == uid
        ]
        start = int(kw.get("NextToken") or 0)
        size = min(self.page_size, kw.get("MaxResults") or 100)
        page = items[start : start + size]
        resp: Dict[str, Any] = {"GroupMemberships": page}
        if start + size < len(items):
            resp["NextToken"] = str(start + size)
        return resp

    def delete_group_membership(self, **kw: Any) -> Dict[str, Any]:
        self._enter("delete_group_membership", kw)
        if kw["MembershipId"] not in self.memberships:
            raise client_error("ResourceNotFoundException", "not found", "DeleteGroupMembership")
        del self.memberships[kw["MembershipId"]]
        return {}


PLAN_GROUPS = {
    "PRO": "kiro-pro",
    "PRO_PLUS": "kiro-pro-plus",
    "PRO_MAX": "kiro-pro-max",
    "POWER": "kiro-power",
    "CREDIT_SHARING": "kiro-credit-sharing",
}


def make_env(**overrides: str) -> Dict[str, str]:
    import json

    env = {
        "IDC_REGION": "us-east-1",
        "IDENTITY_STORE_ID": STORE_ID,
        "PORTAL_URL": "https://d-1234567890.awsapps.com/start",
        "PLAN_GROUPS": json.dumps(PLAN_GROUPS),
        "PROTECTED_GROUPS": json.dumps(["kiro-admins"]),
    }
    env.update(overrides)
    return env


class Harness:
    """组装 FakeClient + IdentityStore + ProvisioningService，并收集审计日志。"""

    def __init__(self, groups: Optional[List[str]] = None, **env_overrides: str) -> None:
        self.client = FakeIdentityStoreClient()
        self.gid: Dict[str, str] = {}
        for name in groups if groups is not None else list(PLAN_GROUPS.values()) + ["kiro-admins"]:
            self.gid[name] = self.client.add_group(name)
        self.cfg = Config.from_env(make_env(**env_overrides))
        self.idc = IdentityStore(self.cfg.identity_store_id, self.client)
        self.audit: List[Dict[str, Any]] = []
        self.svc = ProvisioningService(self.cfg, self.idc, audit=self.audit.append, clock=lambda: 1764230400.0)
        self.ctx = RequestContext(
            api_request_id="req-1",
            source_ip="203.0.113.10",
            caller_arn="arn:aws:iam::111122223333:user/feishu-backend",
            api_key_id="key-1",
        )

    def body(self, **kw: Any) -> Dict[str, Any]:
        base: Dict[str, Any] = {"email": "zhang.san@example.com", "displayName": "张三", "mode": "SUBSCRIPTION", "tier": "PRO"}
        base.update(kw)
        return {k: v for k, v in base.items() if v is not None}
