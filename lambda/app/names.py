# Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.
# SPDX-License-Identifier: Apache-2.0
"""姓名拆分：IAM Identity Center 需要 GivenName / FamilyName，飞书通常只给全名。"""
from __future__ import annotations

import re
from typing import Tuple

# 常见复姓（命中时姓取前两个字）
COMPOUND_SURNAMES = frozenset(
    """
    欧阳 司马 上官 诸葛 东方 皇甫 尉迟 公孙 慕容 长孙 宇文 司徒 夏侯 轩辕 令狐 钟离
    端木 独孤 南宫 西门 百里 呼延 澹台 公冶 太史 申屠 闻人 濮阳 赫连 万俟 鲜于 闾丘
    司空 亓官 仲孙 单于 第五 拓跋 东郭 南门 羊舌 微生 梁丘 左丘 东门 谷梁 宰父 乐正
    """.split()
)

_CJK = re.compile("[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_PAREN = re.compile(r"[（(][^）)]*[）)]")


def _has_cjk(text: str) -> bool:
    return bool(_CJK.search(text))


def split_name(display_name: str) -> Tuple[str, str]:
    """返回 (given_name, family_name)。

    - 中文名：首字为姓，命中复姓表时取前两字；“迪丽热巴·迪力木拉提”按“·”拆分。
    - 英文名：最后一个词为姓，其余为名。
    - 括号里的别名（如“张三(Sam)”）不参与拆分。
    - 无法拆分时（单字/单词），名和姓都使用全名，保证两个字段非空。
    """
    full = (display_name or "").strip()
    core = _PAREN.sub("", full).strip() or full
    if not core:
        return "", ""

    if _has_cjk(core):
        if "·" in core or "•" in core:
            parts = [p for p in re.split(r"[·•]", core) if p.strip()]
            if len(parts) >= 2:
                return parts[0].strip(), "·".join(p.strip() for p in parts[1:])
        compact = re.sub(r"\s+", "", core)
        if len(compact) >= 3 and compact[:2] in COMPOUND_SURNAMES:
            return compact[2:], compact[:2]
        if len(compact) >= 2:
            return compact[1:], compact[0]
        return compact, compact

    tokens = core.split()
    if len(tokens) >= 2:
        return " ".join(tokens[:-1]), tokens[-1]
    return core, core
