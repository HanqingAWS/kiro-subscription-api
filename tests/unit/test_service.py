# Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.
# SPDX-License-Identifier: Apache-2.0
import unittest

from helpers import Harness, client_error
from app.config import MANAGED_USER_TYPE
from app.errors import ApiError


class CreateTest(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def test_create_subscription_success(self):
        status, payload = self.h.svc.create(self.h.body(tier="PRO_PLUS", requestId="FS-001"), self.h.ctx)
        self.assertEqual(status, 201)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["code"], "CREATED")
        data = payload["data"]
        user = self.h.client.users[data["userId"]]
        self.assertEqual(user["UserName"], "zhang.san@example.com")
        self.assertEqual(user["UserType"], MANAGED_USER_TYPE)
        self.assertEqual(user["Name"], {"GivenName": "三", "FamilyName": "张", "Formatted": "张三"})
        self.assertEqual(self.h.client.groups_of(data["userId"]), ["kiro-pro-plus"])
        self.assertEqual((data["mode"], data["tier"], data["plan"]), ("SUBSCRIPTION", "PRO_PLUS", "PRO_PLUS"))
        self.assertIn(self.h.cfg.portal_url, payload["message"])
        self.assertEqual(len(data["loginGuide"]), 4)
        audit = self.h.audit[-1]
        self.assertEqual((audit["action"], audit["result"], audit["requestId"]), ("CREATE_USER", "SUCCESS", "FS-001"))
        self.assertEqual(audit["caller"], self.h.ctx.caller_arn)
        self.assertEqual(audit["apiKeyId"], "key-1")
        self.assertEqual(audit["audit"], "kiro-subscription-api")

    def test_create_each_plan_maps_to_its_group(self):
        cases = [("PRO", "kiro-pro"), ("PRO_PLUS", "kiro-pro-plus"), ("PRO_MAX", "kiro-pro-max"), ("POWER", "kiro-power")]
        for i, (tier, group) in enumerate(cases):
            _, p = self.h.svc.create(self.h.body(email=f"u{i}@example.com", tier=tier), self.h.ctx)
            self.assertEqual(self.h.client.groups_of(p["data"]["userId"]), [group])
        _, p = self.h.svc.create(self.h.body(email="pool@example.com", mode="CREDIT_SHARING", tier=None), self.h.ctx)
        self.assertEqual(self.h.client.groups_of(p["data"]["userId"]), ["kiro-credit-sharing"])
        self.assertEqual(p["data"]["mode"], "CREDIT_SHARING")

    def test_duplicate_email_friendly_error(self):
        self.h.svc.create(self.h.body(), self.h.ctx)
        users_before = dict(self.h.client.users)
        with self.assertRaises(ApiError) as cm:
            self.h.svc.create(self.h.body(email="ZHANG.SAN@example.com", tier="POWER"), self.h.ctx)
        err = cm.exception
        self.assertEqual((err.status, err.code), (409, "EMAIL_ALREADY_EXISTS"))
        self.assertIn("zhang.san@example.com", err.message)
        self.assertIn("Pro 订阅", err.message)  # 告诉调用方现有方案
        self.assertEqual(err.data["plans"][0]["plan"], "PRO")
        self.assertEqual(self.h.client.users, users_before)  # 没有新建用户
        self.assertEqual(self.h.audit[-1]["result"], "REJECTED")

    def test_existing_user_with_mixed_case_email_is_detected(self):
        uid = self.h.client.add_user("legacy", "Li.Si@Example.com", display="李四")
        with self.assertRaises(ApiError) as cm:
            self.h.svc.create(self.h.body(email="Li.Si@Example.com", displayName="李四"), self.h.ctx)
        self.assertEqual(cm.exception.code, "EMAIL_ALREADY_EXISTS")
        self.assertEqual(cm.exception.data["userId"], uid)

    def test_conflict_on_create_is_reported_as_duplicate(self):
        # 查询都没命中，但 CreateUser 因唯一性冲突失败（如大小写不同的旧数据、并发请求）
        self.h.client.add_user("other", "WANG.WU@EXAMPLE.COM")
        with self.assertRaises(ApiError) as cm:
            self.h.svc.create(self.h.body(email="wang.wu@example.com", displayName="王五"), self.h.ctx)
        self.assertEqual((cm.exception.status, cm.exception.code), (409, "EMAIL_ALREADY_EXISTS"))

    def test_duplicate_username(self):
        self.h.client.add_user("e1001", "someone@example.com")
        with self.assertRaises(ApiError) as cm:
            self.h.svc.create(self.h.body(userName="E1001"), self.h.ctx)
        self.assertEqual((cm.exception.status, cm.exception.code), (409, "USERNAME_ALREADY_EXISTS"))

    def test_plan_not_enabled(self):
        h = Harness(PLAN_GROUPS='{"PRO": "kiro-pro", "CREDIT_SHARING": "kiro-credit-sharing"}')
        with self.assertRaises(ApiError) as cm:
            h.svc.create(h.body(tier="POWER"), h.ctx)
        self.assertEqual((cm.exception.status, cm.exception.code), (400, "PLAN_NOT_ENABLED"))
        self.assertIn("Pro 订阅", cm.exception.message)
        self.assertEqual(h.client.users, {})

    def test_missing_group_is_config_error_and_creates_nothing(self):
        h = Harness(groups=["kiro-pro"])
        with self.assertRaises(ApiError) as cm:
            h.svc.create(h.body(tier="POWER"), h.ctx)
        self.assertEqual((cm.exception.status, cm.exception.code), (500, "CONFIG_ERROR"))
        self.assertIn("kiro-power", cm.exception.message)
        self.assertEqual(h.client.users, {})

    def test_membership_failure_rolls_back_user(self):
        self.h.client.fail_next("create_group_membership", client_error("AccessDeniedException", "denied"))
        with self.assertRaises(ApiError) as cm:
            self.h.svc.create(self.h.body(), self.h.ctx)
        err = cm.exception
        self.assertEqual((err.status, err.code), (502, "UPSTREAM_ACCESS_DENIED"))
        self.assertTrue(err.data["rolledBack"])
        self.assertIn("已自动回滚", err.message)
        self.assertEqual(self.h.client.users, {})
        self.assertEqual(self.h.audit[-1]["result"], "FAILED")
        # 回滚后重试应成功
        status, _ = self.h.svc.create(self.h.body(), self.h.ctx)
        self.assertEqual(status, 201)

    def test_membership_failure_with_failed_rollback(self):
        self.h.client.fail_next("create_group_membership", client_error("ThrottlingException", "slow down"))
        self.h.client.fail_next("delete_user", client_error("InternalServerException", "boom"))
        with self.assertRaises(ApiError) as cm:
            self.h.svc.create(self.h.body(), self.h.ctx)
        self.assertEqual(cm.exception.status, 429)
        self.assertFalse(cm.exception.data["rolledBack"])
        self.assertIn("自动回滚失败", cm.exception.message)


class GetTest(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def test_get_not_found(self):
        status, p = self.h.svc.get("nobody@example.com", self.h.ctx)
        self.assertEqual(status, 200)
        self.assertFalse(p["data"]["exists"])
        self.assertEqual(p["code"], "NOT_FOUND")

    def test_get_existing_user_with_plans(self):
        _, created = self.h.svc.create(self.h.body(tier="PRO_MAX"), self.h.ctx)
        status, p = self.h.svc.get("Zhang.San@example.com", self.h.ctx)
        self.assertEqual(status, 200)
        d = p["data"]
        self.assertTrue(d["exists"])
        self.assertEqual(d["userId"], created["data"]["userId"])
        self.assertEqual([x["plan"] for x in d["plans"]], ["PRO_MAX"])
        self.assertTrue(d["managed"])
        self.assertNotIn("membershipId", d["plans"][0])

    def test_get_validates_email(self):
        with self.assertRaises(ApiError) as cm:
            self.h.svc.get(None, self.h.ctx)
        self.assertEqual(cm.exception.code, "INVALID_PARAMETER")


class DeleteTest(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def _create(self, **kw):
        _, p = self.h.svc.create(self.h.body(**kw), self.h.ctx)
        return p["data"]["userId"]

    def test_delete_subscription_user(self):
        uid = self._create(tier="POWER")
        status, p = self.h.svc.delete("zhang.san@example.com", "FS-OFF-1", self.h.ctx)
        self.assertEqual(status, 200)
        self.assertEqual(p["code"], "DELETED")
        self.assertNotIn(uid, self.h.client.users)
        self.assertIn("全月计费", p["message"])
        self.assertEqual(p["data"]["plansRemoved"][0]["plan"], "POWER")
        ops = self.h.client.ops()
        # 先移出方案组，再删除用户
        self.assertLess(ops.index("delete_group_membership"), ops.index("delete_user"))
        audit = self.h.audit[-1]
        self.assertEqual((audit["action"], audit["result"], audit["requestId"]), ("DELETE_USER", "SUCCESS", "FS-OFF-1"))
        self.assertEqual(audit["userId"], uid)
        self.assertEqual(audit["plans"], ["POWER"])

    def test_delete_credit_sharing_user_mentions_seat(self):
        self._create(mode="CREDIT_SHARING", tier=None)
        _, p = self.h.svc.delete("zhang.san@example.com", None, self.h.ctx)
        self.assertIn("席位", p["message"])

    def test_delete_not_found(self):
        with self.assertRaises(ApiError) as cm:
            self.h.svc.delete("ghost@example.com", None, self.h.ctx)
        self.assertEqual((cm.exception.status, cm.exception.code), (404, "USER_NOT_FOUND"))

    def test_delete_refuses_unmanaged_user(self):
        uid = self.h.client.add_user("admin1", "admin1@example.com")
        with self.assertRaises(ApiError) as cm:
            self.h.svc.delete("admin1@example.com", None, self.h.ctx)
        self.assertEqual((cm.exception.status, cm.exception.code), (403, "USER_NOT_MANAGED"))
        self.assertIn(uid, self.h.client.users)

    def test_delete_refuses_protected_user_even_if_in_plan_group(self):
        uid = self._create()
        self.h.client.add_membership(self.h.gid["kiro-admins"], uid)
        with self.assertRaises(ApiError) as cm:
            self.h.svc.delete("zhang.san@example.com", None, self.h.ctx)
        self.assertEqual((cm.exception.status, cm.exception.code), (403, "USER_PROTECTED"))
        self.assertIn(uid, self.h.client.users)
        self.assertEqual(self.h.client.groups_of(uid), ["kiro-admins", "kiro-pro"])  # 什么都没改

    def test_delete_manually_created_user_in_plan_group_is_allowed(self):
        uid = self.h.client.add_user("old.user", "old.user@example.com")
        self.h.client.add_membership(self.h.gid["kiro-pro"], uid)
        status, _ = self.h.svc.delete("old.user@example.com", None, self.h.ctx)
        self.assertEqual(status, 200)
        self.assertNotIn(uid, self.h.client.users)

    def test_retry_after_partial_failure(self):
        uid = self._create()
        self.h.client.fail_next("delete_user", client_error("InternalServerException", "boom"))
        with self.assertRaises(ApiError) as cm:
            self.h.svc.delete("zhang.san@example.com", None, self.h.ctx)
        self.assertIn("已取消 Kiro 方案", cm.exception.message)
        self.assertEqual(self.h.client.groups_of(uid), [])  # 方案组已移除
        # 重试：用户已不在方案组，但带有本系统的 UserType 标记，允许继续删除
        status, p = self.h.svc.delete("zhang.san@example.com", None, self.h.ctx)
        self.assertEqual(status, 200)
        self.assertNotIn(uid, self.h.client.users)
        self.assertIn("不涉及 Kiro 计费变更", p["message"])

    def test_delete_then_delete_again_is_404(self):
        self._create()
        self.h.svc.delete("zhang.san@example.com", None, self.h.ctx)
        with self.assertRaises(ApiError) as cm:
            self.h.svc.delete("zhang.san@example.com", None, self.h.ctx)
        self.assertEqual(cm.exception.code, "USER_NOT_FOUND")


class ErrorMappingTest(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def test_throttling_is_429(self):
        self.h.client.fail_next("get_user_id", client_error("ThrottlingException", "rate"))
        with self.assertRaises(ApiError) as cm:
            self.h.svc.get("a@example.com", self.h.ctx)
        self.assertEqual((cm.exception.status, cm.exception.code), (429, "THROTTLED"))

    def test_access_denied_is_502(self):
        self.h.client.fail_next("get_user_id", client_error("AccessDeniedException", "no"))
        with self.assertRaises(ApiError) as cm:
            self.h.svc.get("a@example.com", self.h.ctx)
        self.assertEqual((cm.exception.status, cm.exception.code), (502, "UPSTREAM_ACCESS_DENIED"))

    def test_validation_exception_is_400(self):
        self.h.client.fail_next("create_user", client_error("ValidationException", "DisplayName invalid"))
        with self.assertRaises(ApiError) as cm:
            self.h.svc.create(self.h.body(), self.h.ctx)
        self.assertEqual((cm.exception.status, cm.exception.code), (400, "INVALID_PARAMETER"))
        self.assertIn("DisplayName invalid", cm.exception.message)

    def test_concurrent_modification_is_retryable_conflict(self):
        self.h.client.fail_next(
            "create_user", client_error("ConflictException", "busy", reason="CONCURRENT_MODIFICATION")
        )
        with self.assertRaises(ApiError) as cm:
            self.h.svc.create(self.h.body(), self.h.ctx)
        self.assertEqual((cm.exception.status, cm.exception.code), (409, "CONFLICT"))


if __name__ == "__main__":
    unittest.main()
