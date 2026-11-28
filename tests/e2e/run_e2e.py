#!/usr/bin/env python3
# Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.
# SPDX-License-Identifier: Apache-2.0
"""端到端测试：对已部署的 API 发真实请求，并直接读取 IAM Identity Center 校验结果。

运行前需要：调用方 AWS 凭证（环境变量）+ 已部署的 Stack。
  python3 tests/e2e/run_e2e.py --config config/test.json --stack KiroSubscriptionApi-test \
      [--remote-ssh "ssh ... ec2-user@<非白名单主机>"]

结果写入 tests/e2e/results/<runId>.json。
配置额外需要 e2eProtectedGroup：一个列在 protectedGroups 里、没有任何权限分配的测试组。
API Key 只保存在进程内存中，结果文件里只记录“已携带（已脱敏）”。
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import ReadOnlyCredentials
from botocore.exceptions import ClientError

HERE = os.path.dirname(os.path.abspath(__file__))


class Ctx:
    def __init__(self, args: argparse.Namespace) -> None:
        with open(args.config, encoding="utf-8") as f:
            self.cfg = json.load(f)
        self.region = self.cfg["region"]
        self.sigv4 = bool(self.cfg.get("requireSigV4", False))
        self.session = boto3.Session(region_name=self.region)
        cfn = self.session.client("cloudformation")
        stack = cfn.describe_stacks(StackName=args.stack)["Stacks"][0]
        self.outputs = {o["OutputKey"]: o["OutputValue"] for o in stack["Outputs"]}
        self.url = self.outputs["UsersEndpoint"]
        apigw = self.session.client("apigateway")
        self.api_key = apigw.get_api_key(apiKey=self.outputs["ApiKeyId"], includeValue=True)["value"]
        self.idc = self.session.client("identitystore", region_name=self.cfg["idcRegion"])
        self.store = self.cfg["identityStoreId"]
        self.creds = self.session.get_credentials()
        self.run_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        self.results: List[Dict[str, Any]] = []
        self.created: Dict[str, str] = {}  # email -> userId（用于兜底清理）
        self.remote_ssh = args.remote_ssh
        self.group_ids = {
            name: self.group_id(name)
            for name in list(self.cfg["planGroups"].values()) + list(self.cfg.get("protectedGroups", []))
        }

    # ------------------------------------------------------------------ IdC
    def group_id(self, name: str) -> Optional[str]:
        try:
            return self.idc.get_group_id(
                IdentityStoreId=self.store,
                AlternateIdentifier={"UniqueAttribute": {"AttributePath": "displayName", "AttributeValue": name}},
            )["GroupId"]
        except ClientError:
            return None

    def user_id(self, email: str) -> Optional[str]:
        try:
            return self.idc.get_user_id(
                IdentityStoreId=self.store,
                AlternateIdentifier={"UniqueAttribute": {"AttributePath": "emails.value", "AttributeValue": email}},
            )["UserId"]
        except ClientError:
            return None

    def user(self, uid: str) -> Optional[Dict[str, Any]]:
        try:
            return self.idc.describe_user(IdentityStoreId=self.store, UserId=uid)
        except ClientError:
            return None

    def groups_of(self, uid: Optional[str]) -> List[str]:
        if not uid:
            return []
        names = {v: k for k, v in self.group_ids.items()}
        resp = self.idc.list_group_memberships_for_member(IdentityStoreId=self.store, MemberId={"UserId": uid})
        return sorted(names.get(m["GroupId"], m["GroupId"]) for m in resp.get("GroupMemberships", []))

    def membership_id(self, uid: str, group: str) -> Optional[str]:
        try:
            return self.idc.get_group_membership_id(
                IdentityStoreId=self.store, GroupId=self.group_ids[group], MemberId={"UserId": uid}
            )["MembershipId"]
        except ClientError:
            return None

    # ----------------------------------------------------------------- HTTP
    def send(
        self,
        method: str,
        query: Optional[Dict[str, str]] = None,
        body: Any = None,
        sign: Optional[bool] = None,
        api_key: Any = True,
        bad_secret: bool = False,
        url: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any], float, Dict[str, Any]]:
        sign = self.sigv4 if sign is None else sign
        base = url or self.url
        url = base + ("?" + urllib.parse.urlencode(query) if query else "")
        data: Optional[bytes] = None
        if body is not None:
            data = (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)).encode("utf-8")
        headers = {"Content-Type": "application/json"} if data is not None else {}
        if api_key:
            headers["x-api-key"] = api_key if isinstance(api_key, str) else self.api_key
        if sign:
            c = self.creds.get_frozen_credentials()
            if bad_secret:
                c = ReadOnlyCredentials(c.access_key, "A" * 40, c.token)
            req = AWSRequest(method=method, url=url, data=data, headers=headers)
            SigV4Auth(c, "execute-api", self.region).add_auth(req)
            headers = dict(req.headers.items())
        t0 = time.time()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers, method=method), timeout=30) as r:
                status, raw = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        ms = round((time.time() - t0) * 1000)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except ValueError:
            payload = {"raw": raw.decode("utf-8", "replace")}
        desc = {
            "method": method,
            "path": urllib.parse.urlparse(base).path,
            "query": query or {},
            "body": body,
            "sigv4": "错误签名" if bad_secret else ("已签名" if sign else "无"),
            "apiKey": ("错误的 Key" if isinstance(api_key, str) else "已携带（已脱敏）") if api_key else "无",
        }
        return status, payload, ms, desc

    # --------------------------------------------------------------- record
    def record(
        self,
        cid: str,
        category: str,
        title: str,
        desc: Dict[str, Any],
        status: int,
        payload: Dict[str, Any],
        ms: float,
        expect_status: int,
        expect_code: Optional[str],
        checks: Optional[List[Tuple[str, bool]]] = None,
        note: str = "",
    ) -> bool:
        checks = list(checks or [])
        ok = status == expect_status and (expect_code is None or payload.get("code") == expect_code)
        ok = ok and all(c[1] for c in checks)
        self.results.append(
            {
                "id": cid,
                "category": category,
                "title": title,
                "request": desc,
                "expected": {"status": expect_status, "code": expect_code},
                "actual": {"status": status, "code": payload.get("code"), "body": payload},
                "latencyMs": ms,
                "checks": [{"desc": d, "ok": bool(v)} for d, v in checks],
                "note": note,
                "pass": ok,
            }
        )
        print(f"[{'PASS' if ok else 'FAIL'}] {cid} {title} -> {status} {payload.get('code')} ({ms}ms)", flush=True)
        if not ok:
            print("       body:", json.dumps(payload, ensure_ascii=False)[:600], flush=True)
            for d, v in checks:
                if not v:
                    print("       check failed:", d, flush=True)
        return ok

    def email(self, tag: str) -> str:
        return f"e2e-{self.run_id.lower()}-{tag}@example.com"


# =========================================================================== cases
def security_cases_sigv4(t: Ctx) -> None:
    q = {"email": t.email("nobody")}
    s, p, ms, d = t.send("GET", q, sign=False, api_key=False)
    t.record("S01", "安全", "匿名请求（无签名、无 API Key）被拒绝", d, s, p, ms, 403, "MISSING_AUTHENTICATION")
    s, p, ms, d = t.send("GET", q, sign=False, api_key=True)
    t.record("S02", "安全", "只有 API Key、没有 SigV4 签名被拒绝", d, s, p, ms, 403, "MISSING_AUTHENTICATION")
    s, p, ms, d = t.send("GET", q, sign=True, api_key=False)
    t.record("S03", "安全", "有 SigV4 签名但缺少 API Key 被拒绝", d, s, p, ms, 403, "INVALID_API_KEY")
    s, p, ms, d = t.send("GET", q, sign=True, api_key=True, bad_secret=True)
    t.record("S04", "安全", "SigV4 签名错误（伪造密钥）被拒绝", d, s, p, ms, 403, "INVALID_SIGNATURE")
    s, p, ms, d = t.send("GET", None)
    t.record("S05", "安全", "缺少必填查询参数 email 时网关直接拒绝", d, s, p, ms, 400, "INVALID_PARAMETER",
             [("网关返回中文提示", "email" in str(p.get("message")))])
    s, p, ms, d = t.send("GET", q)
    t.record("S06", "安全", "白名单 IP + SigV4 + API Key 正常访问（对照组）", d, s, p, ms, 200, "NOT_FOUND",
             [("返回 exists=false", p.get("data", {}).get("exists") is False)])


def remote_ip_cases_sigv4(t: Ctx) -> None:
    """从非白名单主机发起请求（通过 SSH 在远端执行 curl --aws-sigv4，凭证与 API Key 经 stdin 传入临时文件）。"""
    if not t.remote_ssh:
        return
    url = t.url + "?email=" + urllib.parse.quote(t.email("nobody"))
    remote = (
        "set -e; umask 077; CFG=$(mktemp); cat > \"$CFG\"; "
        "IP=$(curl -s --max-time 5 https://checkip.amazonaws.com); "
        "A=$(curl -s -w '\\n%{http_code}' " + shlex.quote(url) + "); "
        "eval \"$(aws configure export-credentials --format env)\"; "
        "printf 'user = \"%s:%s\"\\nheader = \"x-amz-security-token: %s\"\\n' \"$AWS_ACCESS_KEY_ID\" \"$AWS_SECRET_ACCESS_KEY\" \"$AWS_SESSION_TOKEN\" >> \"$CFG\"; "
        "B=$(curl -s -w '\\n%{http_code}' -K \"$CFG\" --aws-sigv4 'aws:amz:" + t.region + ":execute-api' " + shlex.quote(url) + "); "
        "rm -f \"$CFG\"; printf '%s\\n===A===\\n%s\\n===B===\\n%s\\n' \"$IP\" \"$A\" \"$B\""
    )
    stdin = f'header = "x-api-key: {t.api_key}"\n'
    proc = subprocess.run(
        shlex.split(t.remote_ssh) + [remote], input=stdin, capture_output=True, text=True, timeout=60
    )
    out = "\n".join(l for l in proc.stdout.splitlines() if "\x1b]0;" not in l)
    try:
        ip = out.split("\n===A===\n")[0].strip().splitlines()[-1]
        a_part = out.split("===A===\n")[1].split("\n===B===\n")[0].strip().splitlines()
        b_part = out.split("===B===\n")[1].strip().splitlines()
    except (IndexError, ValueError):
        t.record("S07", "安全", "非白名单 IP 访问被拒绝", {"remote": "解析失败"}, 0, {"raw": out[-500:] + proc.stderr[-500:]}, 0, 403, "ACCESS_DENIED")
        return

    def parse(lines: List[str]) -> Tuple[int, Dict[str, Any]]:
        status = int(lines[-1]) if lines and lines[-1].isdigit() else 0
        try:
            return status, json.loads("\n".join(lines[:-1]))
        except ValueError:
            return status, {"raw": "\n".join(lines[:-1])}

    s, p = parse(a_part)
    t.record("S07", "安全", f"非白名单 IP（{ip}）匿名请求被拒绝",
             {"method": "GET", "source": f"非白名单 EC2 {ip}", "sigv4": "无", "apiKey": "无"}, s, p, 0, 403, "MISSING_AUTHENTICATION")
    s, p = parse(b_part)
    t.record("S08", "安全", f"非白名单 IP（{ip}）即使有合法签名 + API Key 也被资源策略拒绝",
             {"method": "GET", "source": f"非白名单 EC2 {ip}", "sigv4": "已签名（实例角色）", "apiKey": "已携带（已脱敏）"},
             s, p, 0, 403, "ACCESS_DENIED",
             [("资源策略显式拒绝（explicit deny）", "explicit deny" in json.dumps(p))])


def security_cases(t: Ctx) -> None:
    if t.sigv4:
        return security_cases_sigv4(t)
    q = {"email": t.email("nobody")}
    s, p, ms, d = t.send("GET", q, api_key=False)
    t.record("S01", "安全", "没有 API Key 的请求被拒绝", d, s, p, ms, 403, "INVALID_API_KEY")
    s, p, ms, d = t.send("GET", q, api_key="wrong-" + "x" * 34)
    t.record("S02", "安全", "错误的 API Key 被拒绝", d, s, p, ms, 403, "INVALID_API_KEY")
    s, p, ms, d = t.send("GET", q, url=t.url.rsplit("/users", 1)[0] + "/admin")
    t.record("S03", "安全", "不存在的路径返回中文提示", d, s, p, ms, 403, "NOT_FOUND")
    s, p, ms, d = t.send("GET", None)
    t.record("S04", "安全", "缺少必填查询参数 email 时网关直接拒绝", d, s, p, ms, 400, "INVALID_PARAMETER",
             [("网关返回中文提示", "email" in str(p.get("message")))])
    s, p, ms, d = t.send("GET", q)
    t.record("S05", "安全", "白名单 IP + API Key 正常访问（对照组，相当于 curl -H x-api-key）", d, s, p, ms, 200, "NOT_FOUND",
             [("返回 exists=false", p.get("data", {}).get("exists") is False)])


def remote_ip_cases(t: Ctx) -> None:
    """从非白名单主机发起请求（SSH 到远端执行 curl；API Key 经 stdin 写入远端 0600 临时文件，不出现在命令行）。"""
    if t.sigv4:
        return remote_ip_cases_sigv4(t)
    if not t.remote_ssh:
        return
    url = t.url + "?email=" + urllib.parse.quote(t.email("nobody"))
    remote = (
        "set -e; umask 077; CFG=$(mktemp); cat > \"$CFG\"; "
        "IP=$(curl -s --max-time 5 https://checkip.amazonaws.com); "
        "A=$(curl -s -w '\\n%{http_code}' " + shlex.quote(url) + "); "
        "B=$(curl -s -w '\\n%{http_code}' -K \"$CFG\" " + shlex.quote(url) + "); "
        "rm -f \"$CFG\"; printf '%s\\n===A===\\n%s\\n===B===\\n%s\\n' \"$IP\" \"$A\" \"$B\""
    )
    stdin = f'header = "x-api-key: {t.api_key}"\n'
    proc = subprocess.run(shlex.split(t.remote_ssh) + [remote], input=stdin, capture_output=True, text=True, timeout=60)
    out = "\n".join(l for l in proc.stdout.splitlines() if "\x1b]0;" not in l)
    try:
        ip = out.split("\n===A===\n")[0].strip().splitlines()[-1]
        a_part = out.split("===A===\n")[1].split("\n===B===\n")[0].strip().splitlines()
        b_part = out.split("===B===\n")[1].strip().splitlines()
    except (IndexError, ValueError):
        t.record("S06", "安全", "非白名单 IP 访问被拒绝", {"remote": "解析失败"}, 0, {"raw": out[-500:] + proc.stderr[-500:]}, 0, 403, "ACCESS_DENIED")
        return

    def parse(lines: List[str]) -> Tuple[int, Dict[str, Any]]:
        status = int(lines[-1]) if lines and lines[-1].isdigit() else 0
        try:
            return status, json.loads("\n".join(lines[:-1]))
        except ValueError:
            return status, {"raw": "\n".join(lines[:-1])}

    s, p = parse(a_part)
    t.record("S06", "安全", "非白名单 IP 不带 API Key 的请求被拒绝",
             {"method": "GET", "source": "非白名单 EC2", "apiKey": "无"}, s, p, 0, 403, None,
             [("返回 403（" + str(p.get("code")) + "）", s == 403)])
    s, p = parse(b_part)
    t.record("S07", "安全", "非白名单 IP 即使带正确的 API Key 也被资源策略拒绝",
             {"method": "GET", "source": "非白名单 EC2", "apiKey": "已携带（已脱敏）"},
             s, p, 0, 403, "ACCESS_DENIED",
             [("资源策略显式拒绝（explicit deny）", "explicit deny" in json.dumps(p)),
              ("响应里带出调用方来源 IP，便于对照白名单", (p.get("data") or {}).get("sourceIp") == ip)])


def throttle_case(t: Ctx) -> None:
    q = {"email": t.email("nobody")}
    t0 = time.time()
    with cf.ThreadPoolExecutor(max_workers=60) as pool:
        futs = [pool.submit(t.send, "GET", q) for _ in range(120)]
        res = [f.result() for f in futs]
    elapsed = round(time.time() - t0, 2)
    codes: Dict[str, int] = {}
    sample = None
    for s, p, _, _ in res:
        key = f"{s} {p.get('code')}"
        codes[key] = codes.get(key, 0) + 1
        if s == 429 and sample is None:
            sample = p
    ok429 = any(k.startswith("429 THROTTLED") for k in codes)
    t.record("S09" if t.sigv4 else "S08", "安全", "120 个请求（60 并发）触发限流（rate=5/s, burst=10），返回友好 429",
             {"method": "GET", "requests": 120, "concurrency": 60, "elapsedSec": elapsed, "sigv4": "已签名" if t.sigv4 else "无", "apiKey": "已携带（已脱敏）"},
             429 if ok429 else 200, sample or {"code": None}, 0, 429, "THROTTLED",
             [("状态分布：" + json.dumps(codes, ensure_ascii=False) + f"，耗时 {elapsed}s", ok429),
              ("429 响应为中文 JSON", bool(sample) and sample.get("message") == "请求过于频繁，请稍后重试。"),
              ("其余请求均成功（200）", all(k.startswith("200") or k.startswith("429") for k in codes))])


def validation_cases(t: Ctx) -> None:
    s, p, ms, d = t.send("POST", body="{not-json")
    t.record("V01", "参数校验", "请求体不是合法 JSON", d, s, p, ms, 400, "INVALID_JSON")
    s, p, ms, d = t.send("POST", body={"displayName": "张三", "mode": "SUBSCRIPTION", "tier": "PRO"})
    t.record("V02", "参数校验", "缺少 email", d, s, p, ms, 400, "INVALID_PARAMETER", [("field=email", p.get("data", {}).get("field") == "email")])
    s, p, ms, d = t.send("POST", body={"email": "zhangsan#example.com", "displayName": "张三", "mode": "SUBSCRIPTION", "tier": "PRO"})
    t.record("V03", "参数校验", "邮箱格式错误", d, s, p, ms, 400, "INVALID_PARAMETER")
    s, p, ms, d = t.send("POST", body={"email": t.email("v4"), "displayName": "张三", "mode": "SUBSCRIPTION"})
    t.record("V04", "参数校验", "订阅方式缺少 tier", d, s, p, ms, 400, "INVALID_PARAMETER", [("field=tier", p.get("data", {}).get("field") == "tier")])
    s, p, ms, d = t.send("POST", body={"email": t.email("v5"), "displayName": "张三", "mode": "CREDIT_SHARING", "tier": "PRO"})
    t.record("V05", "参数校验", "共享额度方式不应带 tier", d, s, p, ms, 400, "INVALID_PARAMETER")
    s, p, ms, d = t.send("POST", body={"email": t.email("v6"), "displayName": "张三", "mode": "FREE"})
    t.record("V06", "参数校验", "mode 取值无效", d, s, p, ms, 400, "INVALID_PARAMETER")
    s, p, ms, d = t.send("POST", body={"email": t.email("v7"), "displayName": "张三", "mode": "SUBSCRIPTION", "tier": "ULTRA"})
    t.record("V07", "参数校验", "tier 取值无效", d, s, p, ms, 400, "INVALID_PARAMETER")
    leaked = [e for e in (t.email("v4"), t.email("v5"), t.email("v6"), t.email("v7")) if t.user_id(e)]
    t.results[-1]["checks"].append({"desc": "所有校验失败的请求都没有创建用户", "ok": not leaked})
    t.results[-1]["pass"] = t.results[-1]["pass"] and not leaked


CREATE_CASES = [
    # (id, tag, displayName, mode, tier, expected group, expected (given, family))
    ("F01", "a", "张三", "SUBSCRIPTION", "PRO", "PRO", ("三", "张")),
    ("F02", "b", "欧阳娜娜", "SUBSCRIPTION", "PRO_PLUS", "PRO_PLUS", ("娜娜", "欧阳")),
    ("F03", "c", "Sam Zhang", "SUBSCRIPTION", "Pro Max", "PRO_MAX", ("Sam", "Zhang")),
    ("F04", "d", "迪丽热巴·迪力木拉提", "SUBSCRIPTION", "POWER", "POWER", ("迪丽热巴", "迪力木拉提")),
    ("F05", "e", "李四(Lee)", "CREDIT_SHARING", None, "CREDIT_SHARING", ("四", "李")),
]


def create_cases(t: Ctx) -> None:
    for cid, tag, name, mode, tier, plan, names in CREATE_CASES:
        email = t.email(tag)
        body = {"email": email, "displayName": name, "mode": mode, "requestId": f"FS-{t.run_id}-{tag}"}
        if tier:
            body["tier"] = tier
        s, p, ms, d = t.send("POST", body=body)
        uid = (p.get("data") or {}).get("userId")
        if uid:
            t.created[email] = uid
        user = t.user(uid) if uid else None
        groups = t.groups_of(uid) if uid else []
        group = t.cfg["planGroups"][plan]
        label = {"CREDIT_SHARING": "共享额度"}.get(plan, plan)
        t.record(
            cid, "开通", f"开通 {label}（{name}）", d, s, p, ms, 201, "CREATED",
            [
                (f"IdC 中已创建用户 {email}", bool(user)),
                ("UserName = 邮箱", bool(user) and user.get("UserName") == email),
                (f"姓名拆分 名={names[0]} 姓={names[1]}", bool(user) and (user.get("Name", {}).get("GivenName"), user.get("Name", {}).get("FamilyName")) == names),
                ("UserType = KiroSubscriptionApi（本系统管理标记）", bool(user) and user.get("UserType") == "KiroSubscriptionApi"),
                (f"只加入方案组 {group}", groups == [group]),
                ("响应包含门户地址和登录指引", t.cfg["portalUrl"] in json.dumps(p, ensure_ascii=False) and len((p.get("data") or {}).get("loginGuide", [])) == 4),
            ],
        )


def duplicate_and_query_cases(t: Ctx) -> None:
    a = t.email("a")
    before = t.user_id(a)
    s, p, ms, d = t.send("POST", body={"email": a, "displayName": "张三", "mode": "SUBSCRIPTION", "tier": "POWER"})
    t.record("D01", "重复申请", "同一邮箱重复申请（换成 Power）返回友好提示", d, s, p, ms, 409, "EMAIL_ALREADY_EXISTS",
             [("提示中包含现有方案 Pro 订阅", "Pro 订阅" in str(p.get("message"))),
              ("提示中包含现有用户名", a in str(p.get("message"))),
              ("没有新建用户、没有改动方案组", t.user_id(a) == before and t.groups_of(before) == [t.cfg["planGroups"]["PRO"]])])
    s, p, ms, d = t.send("POST", body={"email": a.upper(), "displayName": "张三", "mode": "CREDIT_SHARING"})
    t.record("D02", "重复申请", "邮箱大小写不同也能识别为重复", d, s, p, ms, 409, "EMAIL_ALREADY_EXISTS")
    s, p, ms, d = t.send("GET", {"email": a})
    data = p.get("data") or {}
    t.record("Q01", "查询", "查询已开通用户", d, s, p, ms, 200, "FOUND",
             [("exists=true", data.get("exists") is True), ("plans=[PRO]", [x.get("plan") for x in data.get("plans", [])] == ["PRO"]),
              ("managed=true", data.get("managed") is True)])
    s, p, ms, d = t.send("GET", {"email": t.email("nobody")})
    t.record("Q02", "查询", "查询未开通邮箱", d, s, p, ms, 200, "NOT_FOUND", [("exists=false", (p.get("data") or {}).get("exists") is False)])


def delete_guard_cases(t: Ctx) -> None:
    # 不存在
    s, p, ms, d = t.send("DELETE", {"email": t.email("ghost")})
    t.record("X01", "删除", "删除不存在的邮箱", d, s, p, ms, 404, "USER_NOT_FOUND")

    # 受保护组：使用配置里专门的测试组（e2eProtectedGroup），不要用 admin 等真实组
    prot = t.cfg.get("e2eProtectedGroup")
    pro_group = t.cfg["planGroups"]["PRO"]
    if not prot or prot not in t.group_ids:
        raise SystemExit("config 需要 e2eProtectedGroup：一个同时列在 protectedGroups 里、没有任何权限分配的测试组")
    pe = t.email("p")
    s, p, ms, _ = t.send("POST", body={"email": pe, "displayName": "王保护", "mode": "SUBSCRIPTION", "tier": "PRO"})
    puid = (p.get("data") or {}).get("userId")
    if puid:
        t.created[pe] = puid
        t.idc.create_group_membership(IdentityStoreId=t.store, GroupId=t.group_ids[prot], MemberId={"UserId": puid})
    s, p, ms, d = t.send("DELETE", {"email": pe})
    t.record("X02", "删除", "受保护组成员拒绝删除（管理员把用户加入受保护组后）", d, s, p, ms, 403, "USER_PROTECTED",
             [("用户仍然存在", bool(puid) and t.user(puid) is not None),
              ("方案组未被移除", bool(puid) and pro_group in t.groups_of(puid))])
    if puid:
        mid = t.membership_id(puid, prot)
        if mid:
            t.idc.delete_group_membership(IdentityStoreId=t.store, MembershipId=mid)
    s, p, ms, d = t.send("DELETE", {"email": pe, "requestId": f"FS-{t.run_id}-p-off"})
    t.record("X03", "删除", "移出受保护组后可以正常删除", d, s, p, ms, 200, "DELETED",
             [("IdC 中用户已删除", bool(puid) and t.user(puid) is None)])

    # 非本系统管理的用户（管理员手工创建，未加入任何方案组）
    me = t.email("manual")
    muid = t.idc.create_user(
        IdentityStoreId=t.store, UserName=me, DisplayName="手工用户",
        Name={"GivenName": "用户", "FamilyName": "手工"}, Emails=[{"Value": me, "Type": "work", "Primary": True}],
    )["UserId"]
    t.created[me] = muid
    s, p, ms, d = t.send("DELETE", {"email": me})
    t.record("X04", "删除", "非本系统管理、不在方案组中的用户拒绝删除（防误删管理员）", d, s, p, ms, 403, "USER_NOT_MANAGED",
             [("用户仍然存在", t.user(muid) is not None)])
    t.idc.delete_user(IdentityStoreId=t.store, UserId=muid)
    t.created.pop(me, None)

    # 部分失败后重试：方案组已被移除，但用户还在（带本系统标记）
    re_ = t.email("retry")
    s, p, ms, _ = t.send("POST", body={"email": re_, "displayName": "赵重试", "mode": "SUBSCRIPTION", "tier": "PRO"})
    ruid = (p.get("data") or {}).get("userId")
    if ruid:
        t.created[re_] = ruid
        mid = t.membership_id(ruid, pro_group)
        if mid:
            t.idc.delete_group_membership(IdentityStoreId=t.store, MembershipId=mid)
    s, p, ms, d = t.send("DELETE", {"email": re_})
    t.record("X05", "删除", "模拟“已取消方案、删除用户失败”后重试删除", d, s, p, ms, 200, "DELETED",
             [("凭 UserType 标记允许删除，IdC 中用户已删除", bool(ruid) and t.user(ruid) is None),
              ("提示不涉及计费变更", "不涉及 Kiro 计费变更" in str(p.get("message")))])


def delete_cases(t: Ctx) -> None:
    for cid, tag, name, mode, _tier, plan, _ in CREATE_CASES:
        email = t.email(tag)
        uid = t.created.get(email)
        s, p, ms, d = t.send("DELETE", {"email": email, "requestId": f"FS-{t.run_id}-{tag}-off"})
        msg = str(p.get("message"))
        checks = [("IdC 中用户已删除", bool(uid) and t.user(uid) is None)]
        if mode == "SUBSCRIPTION":
            checks.append(("提示订阅当月按全月计费", "全月计费" in msg))
        else:
            checks.append(("提示共享池席位处理", "席位" in msg))
        t.record(cid.replace("F", "R"), "删除", f"删除 {name}（{plan}）", d, s, p, ms, 200, "DELETED", checks)
    s, p, ms, d = t.send("DELETE", {"email": t.email("a")})
    t.record("R06", "删除", "重复删除同一邮箱返回 404（幂等提示）", d, s, p, ms, 404, "USER_NOT_FOUND")


def audit_case(t: Ctx) -> None:
    logs = t.session.client("logs")
    group = t.outputs["FunctionLogGroup"]
    query = (
        "fields @timestamp, action, result, email, userId, plan, requestId, errorCode, sourceIp "
        f"| filter audit = 'kiro-subscription-api' and email like /{t.run_id.lower()}/ "
        "| stats count(*) as n by action, result, errorCode"
    )
    stats: List[Dict[str, str]] = []
    for _ in range(12):
        time.sleep(10)
        qid = logs.start_query(logGroupName=group, startTime=int(time.time()) - 3600, endTime=int(time.time()) + 60, queryString=query)["queryId"]
        for _ in range(30):
            r = logs.get_query_results(queryId=qid)
            if r["status"] in ("Complete", "Failed", "Cancelled"):
                break
            time.sleep(1)
        stats = [{f["field"]: f["value"] for f in row} for row in r.get("results", [])]
        total = sum(int(x.get("n", 0)) for x in stats)
        if any(x.get("action") == "DELETE_USER" and x.get("result") == "SUCCESS" and int(x.get("n", 0)) >= 7 for x in stats):
            break
    created_ok = sum(int(x["n"]) for x in stats if x.get("action") == "CREATE_USER" and x.get("result") == "SUCCESS")
    deleted_ok = sum(int(x["n"]) for x in stats if x.get("action") == "DELETE_USER" and x.get("result") == "SUCCESS")
    t.record("A01", "审计", "CloudWatch Logs Insights 能按审计字段查询本次测试的全部操作",
             {"logGroup": group, "query": query}, 200, {"code": "OK", "stats": stats}, 0, 200, "OK",
             [(f"CREATE_USER SUCCESS = {created_ok}（期望 7）", created_ok == 7),
              (f"DELETE_USER SUCCESS = {deleted_ok}（期望 7）", deleted_ok == 7),
              ("拒绝类操作也有记录（REJECTED）", any(x.get("result") == "REJECTED" for x in stats))])


def cleanup(t: Ctx) -> None:
    leftovers = []
    for email, uid in list(t.created.items()):
        if t.user(uid):
            leftovers.append(email)
            try:
                t.idc.delete_user(IdentityStoreId=t.store, UserId=uid)
            except ClientError:
                pass
    t.results.append({"id": "CLEANUP", "category": "清理", "title": "测试用户兜底清理", "leftovers": leftovers, "pass": True})
    print("cleanup leftovers:", leftovers)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config/test.json")
    ap.add_argument("--stack", default="KiroSubscriptionApi-test")
    ap.add_argument("--remote-ssh", default="")
    ap.add_argument("--only", default="", help="逗号分隔：security,remote,throttle,validation,create,dup,guard,delete,audit")
    args = ap.parse_args()
    t = Ctx(args)
    print(f"run {t.run_id} -> {t.url}")
    phases = [
        ("security", security_cases), ("remote", remote_ip_cases), ("validation", validation_cases),
        ("create", create_cases), ("dup", duplicate_and_query_cases), ("guard", delete_guard_cases),
        ("delete", delete_cases), ("throttle", throttle_case), ("audit", audit_case),
    ]
    only = set(filter(None, args.only.split(",")))
    started = time.time()
    try:
        for name, fn in phases:
            if not only or name in only:
                fn(t)
    finally:
        cleanup(t)
        out_dir = os.path.join(HERE, "results")
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, f"{t.run_id}.json")
        cases = [r for r in t.results if r["id"] != "CLEANUP"]
        summary = {
            "runId": t.run_id,
            "endpoint": t.url,
            "region": t.region,
            "idcRegion": t.cfg["idcRegion"],
            "identityStoreId": t.store,
            "durationSec": round(time.time() - started, 1),
            "total": len(cases),
            "passed": sum(1 for r in cases if r["pass"]),
            "results": t.results,
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        print(f"\n{summary['passed']}/{summary['total']} passed -> {path}")
    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
