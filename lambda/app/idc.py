# Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.
# SPDX-License-Identifier: Apache-2.0
"""IAM Identity Center（identitystore）公开 API 的薄封装。

只使用 boto3 已文档化的 identitystore 操作；把 AWS 错误翻译成带中文提示的 ApiError。
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

from .errors import ApiError

logger = logging.getLogger(__name__)


class UserConflict(Exception):
    """CreateUser 违反唯一性约束（用户名或邮箱已存在）。"""


def _error_code(exc: ClientError) -> str:
    return exc.response.get("Error", {}).get("Code", "") or ""


def _error_message(exc: ClientError) -> str:
    return exc.response.get("Error", {}).get("Message", "") or ""


def _conflict_reason(exc: ClientError) -> str:
    return exc.response.get("Reason") or exc.response.get("Error", {}).get("Reason") or ""


def translate_error(operation: str, exc: ClientError) -> ApiError:
    code = _error_code(exc)
    detail = {"operation": operation, "awsErrorCode": code}
    if code in ("ThrottlingException", "TooManyRequestsException"):
        return ApiError(429, "THROTTLED", "IAM Identity Center 请求过于频繁，请稍后重试。", detail)
    if code == "AccessDeniedException":
        return ApiError(
            502,
            "UPSTREAM_ACCESS_DENIED",
            f"后端角色无权调用 IAM Identity Center（{operation}），请管理员检查部署配置。",
            detail,
        )
    if code == "ValidationException":
        return ApiError(
            400,
            "INVALID_PARAMETER",
            f"IAM Identity Center 拒绝了请求参数：{_error_message(exc)}",
            detail,
        )
    if code == "ServiceQuotaExceededException":
        return ApiError(409, "QUOTA_EXCEEDED", "IAM Identity Center 用户或组数量已达上限，请联系管理员。", detail)
    if code == "ConflictException":
        return ApiError(409, "CONFLICT", "资源正在被并发修改，请稍后重试。", detail)
    return ApiError(502, "UPSTREAM_ERROR", f"IAM Identity Center 返回错误（{code or 'Unknown'}），请稍后重试。", detail)


class IdentityStore:
    """identitystore 客户端封装，带组 ID 的 TTL 缓存。"""

    def __init__(
        self,
        identity_store_id: str,
        client: Any,
        group_cache_ttl_seconds: int = 300,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.store_id = identity_store_id
        self.client = client
        self._ttl = group_cache_ttl_seconds
        self._clock = clock
        self._group_cache: Dict[str, Tuple[float, Optional[str]]] = {}

    @classmethod
    def create(cls, identity_store_id: str, region: str, group_cache_ttl_seconds: int = 300) -> "IdentityStore":
        client = boto3.client(
            "identitystore",
            region_name=region,
            config=BotoConfig(
                retries={"mode": "standard", "max_attempts": 4},
                connect_timeout=5,
                read_timeout=10,
            ),
        )
        return cls(identity_store_id, client, group_cache_ttl_seconds)

    # ------------------------------------------------------------------ helpers
    def _call(self, operation: str, allow: Tuple[str, ...] = (), **kwargs: Any) -> Dict[str, Any]:
        try:
            return getattr(self.client, operation)(IdentityStoreId=self.store_id, **kwargs)
        except ClientError as exc:
            if _error_code(exc) in allow:
                raise
            logger.warning("identitystore %s failed: %s", operation, _error_code(exc))
            raise translate_error(operation, exc) from exc
        except BotoCoreError as exc:
            logger.warning("identitystore %s transport error: %s", operation, type(exc).__name__)
            raise ApiError(
                502,
                "UPSTREAM_UNAVAILABLE",
                "连接 IAM Identity Center 失败（网络或超时），请稍后重试。",
                {"operation": operation},
            ) from exc

    # -------------------------------------------------------------------- users
    def find_user_id(self, attribute_path: str, value: str) -> Optional[str]:
        """按唯一属性（userName / emails.value）查用户 ID，不存在返回 None。"""
        try:
            resp = self._call(
                "get_user_id",
                allow=("ResourceNotFoundException",),
                AlternateIdentifier={
                    "UniqueAttribute": {"AttributePath": attribute_path, "AttributeValue": value}
                },
            )
        except ClientError:
            return None
        return resp.get("UserId")

    def describe_user(self, user_id: str) -> Optional[Dict[str, Any]]:
        try:
            return self._call("describe_user", allow=("ResourceNotFoundException",), UserId=user_id)
        except ClientError:
            return None

    def create_user(
        self,
        user_name: str,
        display_name: str,
        given_name: str,
        family_name: str,
        email: str,
        user_type: str,
    ) -> str:
        try:
            resp = self._call(
                "create_user",
                allow=("ConflictException",),
                UserName=user_name,
                DisplayName=display_name,
                Name={"GivenName": given_name, "FamilyName": family_name, "Formatted": display_name},
                Emails=[{"Value": email, "Type": "work", "Primary": True}],
                UserType=user_type,
            )
        except ClientError as exc:
            if _conflict_reason(exc) == "CONCURRENT_MODIFICATION":
                raise translate_error("create_user", exc) from exc
            raise UserConflict(_error_message(exc)) from exc
        return resp["UserId"]

    def delete_user(self, user_id: str) -> bool:
        """删除用户；用户已不存在时返回 False（幂等）。"""
        try:
            self._call("delete_user", allow=("ResourceNotFoundException",), UserId=user_id)
        except ClientError:
            return False
        return True

    # ------------------------------------------------------------------- groups
    def group_id(self, display_name: str) -> Optional[str]:
        now = self._clock()
        cached = self._group_cache.get(display_name)
        if cached and now - cached[0] < self._ttl:
            return cached[1]
        try:
            resp = self._call(
                "get_group_id",
                allow=("ResourceNotFoundException",),
                AlternateIdentifier={
                    "UniqueAttribute": {"AttributePath": "displayName", "AttributeValue": display_name}
                },
            )
            gid: Optional[str] = resp.get("GroupId")
        except ClientError:
            gid = None
        self._group_cache[display_name] = (now, gid)
        return gid

    def add_member(self, group_id: str, user_id: str) -> Optional[str]:
        """把用户加入组，返回 MembershipId；已经是成员时返回 None（幂等）。"""
        try:
            resp = self._call(
                "create_group_membership",
                allow=("ConflictException",),
                GroupId=group_id,
                MemberId={"UserId": user_id},
            )
        except ClientError as exc:
            if _conflict_reason(exc) == "CONCURRENT_MODIFICATION":
                raise translate_error("create_group_membership", exc) from exc
            return None
        return resp.get("MembershipId")

    def list_memberships(self, user_id: str) -> List[Tuple[str, str]]:
        """返回用户所属的 [(membership_id, group_id), ...]（自动翻页）。"""
        result: List[Tuple[str, str]] = []
        token: Optional[str] = None
        while True:
            kwargs: Dict[str, Any] = {"MemberId": {"UserId": user_id}, "MaxResults": 100}
            if token:
                kwargs["NextToken"] = token
            resp = self._call("list_group_memberships_for_member", **kwargs)
            for m in resp.get("GroupMemberships", []):
                result.append((m["MembershipId"], m["GroupId"]))
            token = resp.get("NextToken")
            if not token:
                return result

    def remove_membership(self, membership_id: str) -> bool:
        try:
            self._call("delete_group_membership", allow=("ResourceNotFoundException",), MembershipId=membership_id)
        except ClientError:
            return False
        return True
