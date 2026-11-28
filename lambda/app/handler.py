# Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.
# SPDX-License-Identifier: Apache-2.0
"""API Gateway（REST API，Lambda 代理集成）入口。

路由：
  POST   /users                创建用户并加入 Kiro 方案组
  GET    /users?email=...      查询用户和当前方案
  DELETE /users?email=...      取消 Kiro 方案并删除用户（requestId 可选）
"""
from __future__ import annotations

import base64
import json
import logging
import os
from typing import Any, Dict, Optional

from .config import Config
from .errors import ApiError
from .idc import IdentityStore
from .service import ProvisioningService, RequestContext

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_service: Optional[ProvisioningService] = None


def _get_service() -> ProvisioningService:
    global _service
    if _service is None:
        cfg = Config.from_env()
        idc = IdentityStore.create(cfg.identity_store_id, cfg.idc_region, cfg.group_cache_ttl_seconds)
        _service = ProvisioningService(cfg, idc)
    return _service


def _parse_body(event: Dict[str, Any]) -> Any:
    raw = event.get("body")
    if raw in (None, ""):
        return {}
    if event.get("isBase64Encoded"):
        try:
            raw = base64.b64decode(raw).decode("utf-8")
        except Exception as exc:
            raise ApiError(400, "INVALID_JSON", "请求体解码失败，请发送 UTF-8 编码的 JSON。") from exc
    try:
        return json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ApiError(400, "INVALID_JSON", "请求体不是合法的 JSON。") from exc


def _param(event: Dict[str, Any], name: str, body: Optional[Dict[str, Any]] = None) -> Any:
    qs = event.get("queryStringParameters") or {}
    if qs.get(name) not in (None, ""):
        return qs.get(name)
    if isinstance(body, dict):
        return body.get(name)
    return None


def _response(status: int, payload: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"},
        "body": json.dumps(payload, ensure_ascii=False),
    }


def lambda_handler(event: Dict[str, Any], context: Any = None, service: Optional[ProvisioningService] = None) -> Dict[str, Any]:
    ctx = RequestContext.from_event(event)
    method = str((event or {}).get("httpMethod") or "").upper()
    try:
        svc = service or _get_service()
        if method == "POST":
            status, payload = svc.create(_parse_body(event), ctx)
        elif method == "GET":
            status, payload = svc.get(_param(event, "email"), ctx)
        elif method == "DELETE":
            body = _parse_body(event) if event.get("body") else {}
            status, payload = svc.delete(_param(event, "email", body), _param(event, "requestId", body), ctx)
        else:
            raise ApiError(405, "METHOD_NOT_ALLOWED", f"不支持的请求方法：{method or '-'}。")
    except ApiError as err:
        logger.warning("request failed: %s %s (%s)", err.status, err.code, ctx.api_request_id)
        status, payload = err.status, {"success": False, "code": err.code, "message": err.message, "data": err.data}
    except Exception:
        logger.exception("unhandled error (%s)", ctx.api_request_id)
        status, payload = 500, {
            "success": False,
            "code": "INTERNAL_ERROR",
            "message": "服务内部错误，请稍后重试；如果持续失败，请把 requestId 提供给管理员排查。",
            "data": {},
        }
    payload["requestId"] = ctx.api_request_id
    return _response(status, payload)
