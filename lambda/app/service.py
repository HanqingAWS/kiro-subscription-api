# Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.
# SPDX-License-Identifier: Apache-2.0
"""业务逻辑：开通 / 查询 / 删除 Kiro 账号（IAM Identity Center 组映射）。"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import (
    MANAGED_USER_TYPE,
    MODES,
    PLAN_KEYS,
    PLAN_LABELS,
    TIERS,
    Config,
    plan_key_of,
    plan_mode_tier,
)
from .errors import ApiError
from .idc import IdentityStore, UserConflict
from .names import split_name

logger = logging.getLogger(__name__)

EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)
USERNAME_RE = re.compile(r"^[A-Za-z0-9+=,.@_-]{1,128}$")
RESERVED_USERNAMES = {"administrator", "awsadministrators"}
MAX_NAME_LEN = 128
MAX_REQUEST_ID_LEN = 128

Response = Tuple[int, Dict[str, Any]]


@dataclass(frozen=True)
class RequestContext:
    api_request_id: str = ""
    source_ip: str = ""
    caller_arn: str = ""
    api_key_id: str = ""

    @classmethod
    def from_event(cls, event: Dict[str, Any]) -> "RequestContext":
        rc = (event or {}).get("requestContext") or {}
        ident = rc.get("identity") or {}
        return cls(
            api_request_id=str(rc.get("requestId") or ""),
            source_ip=str(ident.get("sourceIp") or ""),
            caller_arn=str(ident.get("userArn") or ident.get("caller") or ""),
            api_key_id=str(ident.get("apiKeyId") or ""),
        )


@dataclass(frozen=True)
class CreateRequest:
    email: str
    email_raw: str
    user_name: str
    display_name: str
    given_name: str
    family_name: str
    mode: str
    tier: str
    plan_key: str
    request_id: str


# --------------------------------------------------------------------------- 校验
def _bad(field: str, message: str) -> ApiError:
    return ApiError(400, "INVALID_PARAMETER", message, {"field": field})


def _opt_str(body: Dict[str, Any], key: str, max_len: int) -> str:
    value = body.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _bad(key, f"参数 {key} 必须是字符串。")
    value = value.strip()
    if len(value) > max_len:
        raise _bad(key, f"参数 {key} 过长（最多 {max_len} 个字符）。")
    return value


def normalize_email(raw: Any, field: str = "email") -> Tuple[str, str]:
    """返回 (小写邮箱, 原始邮箱)。"""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise _bad(field, "缺少必填参数 email（员工邮箱）。")
    if not isinstance(raw, str):
        raise _bad(field, "参数 email 必须是字符串。")
    original = raw.strip()
    if len(original) > 254 or not EMAIL_RE.match(original):
        raise _bad(field, f"邮箱格式不正确：{original}")
    return original.lower(), original


def _norm_mode(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise _bad("mode", "缺少必填参数 mode，可选值：SUBSCRIPTION（订阅）、CREDIT_SHARING（共享额度）。")
    mode = re.sub(r"[\s-]+", "_", raw.strip().upper())
    if mode == "CREDIT_POOL":
        mode = "CREDIT_SHARING"
    if mode not in MODES:
        raise _bad("mode", f"mode 取值无效：{raw}，可选值：SUBSCRIPTION（订阅）、CREDIT_SHARING（共享额度）。")
    return mode


def _norm_tier(raw: Any) -> str:
    if not isinstance(raw, str):
        raise _bad("tier", "参数 tier 必须是字符串。")
    tier = raw.strip().upper().replace("+", "_PLUS")
    tier = re.sub(r"[\s-]+", "_", tier)
    tier = tier.replace("PROPLUS", "PRO_PLUS").replace("PROMAX", "PRO_MAX")
    tier = re.sub(r"_+", "_", tier).strip("_")
    if tier not in TIERS:
        raise _bad("tier", f"tier 取值无效：{raw}，可选值：PRO、PRO_PLUS、PRO_MAX、POWER。")
    return tier


def validate_create(body: Any) -> CreateRequest:
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_PARAMETER", "请求体必须是 JSON 对象。")

    email, email_raw = normalize_email(body.get("email"))

    display_name = _opt_str(body, "displayName", MAX_NAME_LEN)
    if not display_name:
        raise _bad("displayName", "缺少必填参数 displayName（员工姓名）。")

    user_name = _opt_str(body, "userName", 128).lower() or email
    if not USERNAME_RE.match(user_name):
        raise _bad(
            "userName",
            f"用户名 {user_name} 含有不支持的字符（只允许字母、数字和 +=,.@_-），请通过 userName 参数另行指定。",
        )
    if user_name in RESERVED_USERNAMES:
        raise _bad("userName", f"用户名 {user_name} 是保留名称，不能使用。")

    given = _opt_str(body, "givenName", MAX_NAME_LEN)
    family = _opt_str(body, "familyName", MAX_NAME_LEN)
    if not given or not family:
        auto_given, auto_family = split_name(display_name)
        given = given or auto_given
        family = family or auto_family

    mode = _norm_mode(body.get("mode"))
    raw_tier = body.get("tier")
    has_tier = raw_tier is not None and not (isinstance(raw_tier, str) and not raw_tier.strip())
    if mode == "SUBSCRIPTION":
        if not has_tier:
            raise _bad("tier", "订阅方式（SUBSCRIPTION）必须指定 tier，可选值：PRO、PRO_PLUS、PRO_MAX、POWER。")
        tier = _norm_tier(raw_tier)
    else:
        if has_tier:
            raise _bad("tier", "共享额度方式（CREDIT_SHARING）不需要 tier，请去掉该参数。")
        tier = ""

    return CreateRequest(
        email=email,
        email_raw=email_raw,
        user_name=user_name,
        display_name=display_name,
        given_name=given,
        family_name=family,
        mode=mode,
        tier=tier,
        plan_key=plan_key_of(mode, tier),
        request_id=_opt_str(body, "requestId", MAX_REQUEST_ID_LEN),
    )


def _default_audit(record: Dict[str, Any]) -> None:
    print(json.dumps(record, ensure_ascii=False, sort_keys=True), flush=True)


# --------------------------------------------------------------------------- 服务
class ProvisioningService:
    def __init__(
        self,
        cfg: Config,
        idc: IdentityStore,
        audit: Callable[[Dict[str, Any]], None] = _default_audit,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.cfg = cfg
        self.idc = idc
        self._audit_sink = audit
        self._clock = clock

    # ---------------------------------------------------------------- helpers
    def _audit(self, action: str, result: str, ctx: RequestContext, **fields: Any) -> None:
        record: Dict[str, Any] = {
            "audit": "kiro-subscription-api",
            "action": action,
            "result": result,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self._clock())),
            "apiRequestId": ctx.api_request_id,
            "caller": ctx.caller_arn,
            "sourceIp": ctx.source_ip,
            "apiKeyId": ctx.api_key_id,
        }
        record.update({k: v for k, v in fields.items() if v not in (None, "")})
        try:
            self._audit_sink(record)
        except Exception:  # 审计失败不影响主流程
            logger.exception("audit sink failed")

    def _plan_groups(self) -> Dict[str, str]:
        """已存在的方案组：group_id -> plan_key。"""
        resolved: Dict[str, str] = {}
        for plan_key, group_name in self.cfg.plan_groups.items():
            gid = self.idc.group_id(group_name)
            if gid:
                resolved[gid] = plan_key
            else:
                logger.warning("plan group not found: %s=%s", plan_key, group_name)
        return resolved

    def _protected_groups(self) -> Dict[str, str]:
        resolved: Dict[str, str] = {}
        for name in self.cfg.protected_groups:
            gid = self.idc.group_id(name)
            if gid:
                resolved[gid] = name
        return resolved

    def _require_group(self, plan_key: str) -> Tuple[str, str]:
        label = PLAN_LABELS[plan_key]
        group_name = self.cfg.plan_groups.get(plan_key)
        if not group_name:
            raise ApiError(
                400,
                "PLAN_NOT_ENABLED",
                f"方案 {label} 未启用，当前可选：{self.cfg.enabled_plan_labels()}。",
                {"plan": plan_key},
            )
        gid = self.idc.group_id(group_name)
        if not gid:
            raise ApiError(
                500,
                "CONFIG_ERROR",
                f"配置错误：方案 {label} 对应的 Identity Center 组「{group_name}」不存在，请管理员检查配置。",
                {"plan": plan_key, "group": group_name},
            )
        return gid, group_name

    def _find_by_email(self, email: str, email_raw: str = "") -> Optional[str]:
        uid = self.idc.find_user_id("emails.value", email)
        if not uid and email_raw and email_raw != email:
            uid = self.idc.find_user_id("emails.value", email_raw)
        return uid

    def _plans_of(self, memberships: List[Tuple[str, str]]) -> List[Dict[str, str]]:
        plan_groups = self._plan_groups()
        plans = []
        for membership_id, gid in memberships:
            plan_key = plan_groups.get(gid)
            if plan_key:
                mode, tier = plan_mode_tier(plan_key)
                plans.append(
                    {
                        "plan": plan_key,
                        "mode": mode,
                        "tier": tier,
                        "label": PLAN_LABELS[plan_key],
                        "group": self.cfg.plan_groups[plan_key],
                        "membershipId": membership_id,
                    }
                )
        plans.sort(key=lambda p: PLAN_KEYS.index(p["plan"]))
        return plans

    @staticmethod
    def _primary_email(user: Dict[str, Any]) -> str:
        emails = user.get("Emails") or []
        for e in emails:
            if e.get("Primary"):
                return e.get("Value", "")
        return emails[0].get("Value", "") if emails else ""

    def _user_summary(self, user_id: str, user: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        user = user or {}
        return {
            "userId": user_id,
            "userName": user.get("UserName", ""),
            "displayName": user.get("DisplayName", ""),
            "email": self._primary_email(user),
            "createdByApi": user.get("UserType") == MANAGED_USER_TYPE,
        }

    @staticmethod
    def _public_plans(plans: List[Dict[str, str]]) -> List[Dict[str, str]]:
        return [{k: p[k] for k in ("plan", "mode", "tier", "label", "group")} for p in plans]

    def _already_exists(self, email: str, user_id: str) -> ApiError:
        user = self.idc.describe_user(user_id)
        summary = self._user_summary(user_id, user)
        plans = self._public_plans(self._plans_of(self.idc.list_memberships(user_id)))
        plan_text = "、".join(p["label"] for p in plans) or "无"
        return ApiError(
            409,
            "EMAIL_ALREADY_EXISTS",
            f"邮箱 {email} 已开通过 Kiro 账号（用户名：{summary['userName'] or '-'}，当前方案：{plan_text}），"
            f"无需重复申请。如需变更方案，请联系管理员。",
            {**summary, "plans": plans},
        )

    def _login_guide(self, user_name: str) -> List[str]:
        portal = self.cfg.portal_url
        return [
            f"打开 AWS 访问门户：{portal}",
            f"输入用户名 {user_name}，点击“下一步”",
            "按页面提示获取邮箱验证码（发件人 no-reply@signin.aws 或 no-reply@login.awsapps.com），然后设置密码",
            f"在 Kiro 中选择使用组织身份（IAM Identity Center）登录，Start URL 填 {portal}，Region 选 {self.cfg.idc_region}",
        ]

    # ----------------------------------------------------------------- create
    def create(self, body: Any, ctx: RequestContext) -> Response:
        req = validate_create(body)
        group_id, group_name = self._require_group(req.plan_key)
        label = PLAN_LABELS[req.plan_key]
        audit_fields = dict(
            email=req.email,
            userName=req.user_name,
            displayName=req.display_name,
            plan=req.plan_key,
            group=group_name,
            requestId=req.request_id,
        )

        existing = self._find_by_email(req.email, req.email_raw)
        if existing:
            self._audit("CREATE_USER", "REJECTED", ctx, errorCode="EMAIL_ALREADY_EXISTS", userId=existing, **audit_fields)
            raise self._already_exists(req.email, existing)
        if self.idc.find_user_id("userName", req.user_name):
            self._audit("CREATE_USER", "REJECTED", ctx, errorCode="USERNAME_ALREADY_EXISTS", **audit_fields)
            raise ApiError(
                409,
                "USERNAME_ALREADY_EXISTS",
                f"用户名 {req.user_name} 已被其他账号占用，请联系管理员处理，或通过 userName 参数指定其他用户名。",
                {"userName": req.user_name},
            )

        try:
            user_id = self.idc.create_user(
                user_name=req.user_name,
                display_name=req.display_name,
                given_name=req.given_name,
                family_name=req.family_name,
                email=req.email,
                user_type=MANAGED_USER_TYPE,
            )
        except UserConflict:
            # 并发创建或大小写差异导致的唯一性冲突
            existing = self._find_by_email(req.email, req.email_raw)
            self._audit("CREATE_USER", "REJECTED", ctx, errorCode="EMAIL_ALREADY_EXISTS", userId=existing, **audit_fields)
            if existing:
                raise self._already_exists(req.email, existing)
            raise ApiError(
                409,
                "EMAIL_ALREADY_EXISTS",
                f"邮箱 {req.email} 或用户名 {req.user_name} 已存在，无需重复申请。如有疑问请联系管理员。",
                {"email": req.email, "userName": req.user_name},
            )

        try:
            self.idc.add_member(group_id, user_id)
        except ApiError as err:
            rolled_back = False
            try:
                rolled_back = self.idc.delete_user(user_id)
            except Exception:
                logger.exception("rollback delete_user failed")
            if rolled_back:
                err.message += "（已自动回滚，没有创建账号，可以直接重试）"
            else:
                err.message += f"（自动回滚失败，请管理员在 Identity Center 中删除用户 {req.user_name} 后重试）"
            err.data.update({"rolledBack": rolled_back, "userId": user_id})
            self._audit("CREATE_USER", "FAILED", ctx, errorCode=err.code, userId=user_id, rolledBack=rolled_back, **audit_fields)
            raise

        self._audit("CREATE_USER", "SUCCESS", ctx, userId=user_id, **audit_fields)
        mode, tier = plan_mode_tier(req.plan_key)
        return 201, {
            "success": True,
            "code": "CREATED",
            "message": (
                f"已为 {req.display_name}（{req.email}）开通 Kiro {label}。请通知员工：打开 {self.cfg.portal_url} ，"
                f"用户名填写 {req.user_name}，首次登录按页面提示获取邮箱验证码并设置密码。Kiro 权限生效可能需要一段时间。"
            ),
            "data": {
                "userId": user_id,
                "userName": req.user_name,
                "email": req.email,
                "displayName": req.display_name,
                "givenName": req.given_name,
                "familyName": req.family_name,
                "plan": req.plan_key,
                "mode": mode,
                "tier": tier,
                "label": label,
                "group": group_name,
                "portalUrl": self.cfg.portal_url,
                "idcRegion": self.cfg.idc_region,
                "loginGuide": self._login_guide(req.user_name),
            },
        }

    # -------------------------------------------------------------------- get
    def get(self, email_param: Any, ctx: RequestContext) -> Response:
        email, email_raw = normalize_email(email_param)
        user_id = self._find_by_email(email, email_raw)
        if not user_id:
            return 200, {
                "success": True,
                "code": "NOT_FOUND",
                "message": f"邮箱 {email} 尚未开通 Kiro 账号。",
                "data": {"exists": False, "email": email},
            }
        user = self.idc.describe_user(user_id)
        memberships = self.idc.list_memberships(user_id)
        plans = self._public_plans(self._plans_of(memberships))
        protected = sorted(
            name for gid, name in self._protected_groups().items() if gid in {g for _, g in memberships}
        )
        summary = self._user_summary(user_id, user)
        plan_text = "、".join(p["label"] for p in plans) or "无"
        return 200, {
            "success": True,
            "code": "FOUND",
            "message": f"邮箱 {email} 已开通 Kiro 账号，当前方案：{plan_text}。",
            "data": {
                "exists": True,
                **summary,
                "plans": plans,
                "managed": bool(plans) or summary["createdByApi"],
                "protectedGroups": protected,
                "portalUrl": self.cfg.portal_url,
            },
        }

    # ----------------------------------------------------------------- delete
    def delete(self, email_param: Any, request_id_param: Any, ctx: RequestContext) -> Response:
        email, email_raw = normalize_email(email_param)
        request_id = ""
        if request_id_param is not None:
            if not isinstance(request_id_param, str) or len(request_id_param.strip()) > MAX_REQUEST_ID_LEN:
                raise _bad("requestId", f"参数 requestId 必须是不超过 {MAX_REQUEST_ID_LEN} 个字符的字符串。")
            request_id = request_id_param.strip()

        user_id = self._find_by_email(email, email_raw)
        if not user_id:
            self._audit("DELETE_USER", "REJECTED", ctx, errorCode="USER_NOT_FOUND", email=email, requestId=request_id)
            raise ApiError(
                404,
                "USER_NOT_FOUND",
                f"未找到邮箱 {email} 对应的账号，可能已经删除，无需重复操作。",
                {"email": email},
            )

        user = self.idc.describe_user(user_id)
        summary = self._user_summary(user_id, user)
        memberships = self.idc.list_memberships(user_id)
        group_ids = {gid for _, gid in memberships}
        plans = self._plans_of(memberships)
        audit_fields = dict(
            userId=user_id,
            email=email,
            userName=summary["userName"],
            displayName=summary["displayName"],
            plans=[p["plan"] for p in plans],
            requestId=request_id,
        )

        protected = sorted(name for gid, name in self._protected_groups().items() if gid in group_ids)
        if protected:
            self._audit("DELETE_USER", "REJECTED", ctx, errorCode="USER_PROTECTED", protectedGroups=protected, **audit_fields)
            raise ApiError(
                403,
                "USER_PROTECTED",
                f"账号 {email} 属于受保护的组（{'、'.join(protected)}），为防止误删，接口拒绝删除。"
                f"如确需删除，请管理员在 IAM Identity Center 控制台处理。",
                {**summary, "protectedGroups": protected},
            )
        if not plans and not summary["createdByApi"]:
            self._audit("DELETE_USER", "REJECTED", ctx, errorCode="USER_NOT_MANAGED", **audit_fields)
            raise ApiError(
                403,
                "USER_NOT_MANAGED",
                f"账号 {email} 不属于任何 Kiro 方案组，也不是由本接口创建。为防止误删管理员等账号，接口拒绝删除。"
                f"如确需删除，请管理员在 IAM Identity Center 控制台处理。",
                summary,
            )

        # 1) 先取消 Kiro 方案（移出方案组），2) 再删除 Identity Center 用户
        for p in plans:
            self.idc.remove_membership(p["membershipId"])
        try:
            self.idc.delete_user(user_id)
        except ApiError as err:
            if plans:
                err.message = (
                    f"已取消 Kiro 方案（{'、'.join(p['label'] for p in plans)}），但删除 Identity Center 用户失败："
                    f"{err.message} 可以直接重试删除。"
                )
            err.data.update({"plansRemoved": [p["plan"] for p in plans], "userId": user_id})
            self._audit("DELETE_USER", "FAILED", ctx, errorCode=err.code, **audit_fields)
            raise

        notes = self._billing_notes(plans)
        self._audit("DELETE_USER", "SUCCESS", ctx, **audit_fields)
        return 200, {
            "success": True,
            "code": "DELETED",
            "message": f"已删除 {summary['displayName'] or email}（{email}）的 Kiro 账号。" + "".join(notes),
            "data": {**summary, "plansRemoved": self._public_plans(plans), "billingNotes": notes},
        }

    @staticmethod
    def _billing_notes(plans: List[Dict[str, str]]) -> List[str]:
        notes = []
        tiers = [p["label"] for p in plans if p["mode"] == "SUBSCRIPTION"]
        if tiers:
            notes.append(f"{'、'.join(tiers)}在当月仍按全月计费，下个月 1 日起停止计费。")
        if any(p["mode"] == "CREDIT_SHARING" for p in plans):
            notes.append(
                "该用户已移出 Credit Sharing 共享池；如果共享池是预付（Prepaid）模式，空出的席位需要管理员在 Kiro 控制台移除，否则会继续计费。"
            )
        if not plans:
            notes.append("该用户当前不在任何 Kiro 方案组中，不涉及 Kiro 计费变更。")
        return notes
