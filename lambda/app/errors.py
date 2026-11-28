# Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.
# SPDX-License-Identifier: Apache-2.0
"""统一的业务错误类型。

Lambda 内部任何需要返回给调用方的失败都抛 ApiError，由 handler 统一转换成
{"success": false, "code": ..., "message": ..., "data": ...} 的响应。
"""
from __future__ import annotations

from typing import Any, Dict, Optional


class ApiError(Exception):
    """携带 HTTP 状态码、机器可读错误码和面向用户的中文提示。"""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        data: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.data: Dict[str, Any] = dict(data or {})

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"ApiError({self.status}, {self.code!r}, {self.message!r})"
