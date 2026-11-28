# Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.
# SPDX-License-Identifier: Apache-2.0
import base64
import json
import unittest

from botocore.exceptions import EndpointConnectionError

from helpers import STORE_ID, FakeIdentityStoreClient, Harness, make_env
from app.config import Config
from app.errors import ApiError
from app.handler import lambda_handler
from app.idc import IdentityStore


def event(method, body=None, qs=None, b64=False):
    raw = None if body is None else (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False))
    if raw is not None and b64:
        raw = base64.b64encode(raw.encode("utf-8")).decode()
    return {
        "httpMethod": method,
        "resource": "/users",
        "queryStringParameters": qs,
        "body": raw,
        "isBase64Encoded": b64,
        "requestContext": {
            "requestId": "apigw-req-9",
            "identity": {"sourceIp": "198.51.100.7", "userArn": "arn:aws:iam::111122223333:user/feishu", "apiKeyId": "k1"},
        },
    }


class HandlerTest(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def call(self, ev):
        resp = lambda_handler(ev, None, service=self.h.svc)
        return resp["statusCode"], json.loads(resp["body"]), resp

    def test_post_get_delete_roundtrip(self):
        status, p, resp = self.call(event("POST", self.h.body()))
        self.assertEqual(status, 201)
        self.assertEqual(p["requestId"], "apigw-req-9")
        self.assertEqual(resp["headers"]["Content-Type"], "application/json; charset=utf-8")
        self.assertIn("张三", resp["body"])  # ensure_ascii=False，中文不转义

        status, p, _ = self.call(event("GET", qs={"email": "zhang.san@example.com"}))
        self.assertEqual((status, p["data"]["exists"]), (200, True))

        status, p, _ = self.call(event("DELETE", qs={"email": "zhang.san@example.com", "requestId": "FS-9"}))
        self.assertEqual((status, p["code"]), (200, "DELETED"))
        self.assertEqual(self.h.audit[-1]["requestId"], "FS-9")
        self.assertEqual(self.h.audit[-1]["sourceIp"], "198.51.100.7")

    def test_delete_accepts_json_body(self):
        self.call(event("POST", self.h.body()))
        status, p, _ = self.call(event("DELETE", body={"email": "zhang.san@example.com"}))
        self.assertEqual(status, 200)

    def test_base64_body(self):
        status, _, _ = self.call(event("POST", self.h.body(), b64=True))
        self.assertEqual(status, 201)

    def test_invalid_json(self):
        status, p, _ = self.call(event("POST", "{not json"))
        self.assertEqual((status, p["code"], p["success"]), (400, "INVALID_JSON", False))

    def test_validation_error_envelope(self):
        status, p, _ = self.call(event("POST", {"displayName": "张三"}))
        self.assertEqual((status, p["code"]), (400, "INVALID_PARAMETER"))
        self.assertEqual(p["data"]["field"], "email")
        self.assertIn("email", p["message"])

    def test_unsupported_method(self):
        status, p, _ = self.call(event("PATCH"))
        self.assertEqual((status, p["code"]), (405, "METHOD_NOT_ALLOWED"))

    def test_unhandled_exception_is_500_without_leaking(self):
        class Boom:
            def get(self, *a, **k):
                raise RuntimeError("secret internal detail")

        resp = lambda_handler(event("GET", qs={"email": "a@example.com"}), None, service=Boom())
        p = json.loads(resp["body"])
        self.assertEqual((resp["statusCode"], p["code"]), (500, "INTERNAL_ERROR"))
        self.assertNotIn("secret", resp["body"])

    def test_transport_error_is_502(self):
        self.h.client.fail_next("get_user_id", EndpointConnectionError(endpoint_url="https://identitystore"))
        status, p, _ = self.call(event("GET", qs={"email": "a@example.com"}))
        self.assertEqual((status, p["code"]), (502, "UPSTREAM_UNAVAILABLE"))


class IdentityStoreTest(unittest.TestCase):
    def test_list_memberships_paginates(self):
        client = FakeIdentityStoreClient(page_size=2)
        uid = client.add_user("u", "u@example.com")
        for i in range(5):
            client.add_membership(client.add_group(f"g{i}"), uid)
        idc = IdentityStore(STORE_ID, client)
        self.assertEqual(len(idc.list_memberships(uid)), 5)
        self.assertEqual(client.ops().count("list_group_memberships_for_member"), 3)

    def test_group_id_cache_with_ttl(self):
        client = FakeIdentityStoreClient()
        client.add_group("kiro-pro")
        now = [0.0]
        idc = IdentityStore(STORE_ID, client, group_cache_ttl_seconds=60, clock=lambda: now[0])
        idc.group_id("kiro-pro")
        idc.group_id("kiro-pro")
        self.assertEqual(client.ops().count("get_group_id"), 1)
        now[0] = 61
        idc.group_id("kiro-pro")
        self.assertEqual(client.ops().count("get_group_id"), 2)

    def test_add_member_is_idempotent(self):
        client = FakeIdentityStoreClient()
        gid = client.add_group("g")
        uid = client.add_user("u", "u@example.com")
        idc = IdentityStore(STORE_ID, client)
        self.assertIsNotNone(idc.add_member(gid, uid))
        self.assertIsNone(idc.add_member(gid, uid))

    def test_delete_missing_user_returns_false(self):
        idc = IdentityStore(STORE_ID, FakeIdentityStoreClient())
        self.assertFalse(idc.delete_user("missing"))


class ConfigTest(unittest.TestCase):
    def test_from_env(self):
        cfg = Config.from_env(make_env())
        self.assertEqual(cfg.plan_groups["PRO"], "kiro-pro")
        self.assertEqual(cfg.protected_groups, ("kiro-admins",))

    def test_rejects_bad_config(self):
        bad = [
            make_env(PLAN_GROUPS='{"ENTERPRISE": "x"}'),
            make_env(PLAN_GROUPS="{}"),
            make_env(PLAN_GROUPS='{"PRO": "same", "POWER": "same"}'),
            make_env(PROTECTED_GROUPS='["kiro-pro"]'),
            make_env(IDENTITY_STORE_ID=""),
        ]
        for env in bad:
            with self.assertRaises(ValueError):
                Config.from_env(env)

    def test_empty_group_name_disables_plan(self):
        cfg = Config.from_env(make_env(PLAN_GROUPS='{"PRO": "kiro-pro", "POWER": ""}'))
        self.assertNotIn("POWER", cfg.plan_groups)


if __name__ == "__main__":
    unittest.main()
