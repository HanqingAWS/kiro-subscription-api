# Copyright 2026 © Amazon.com and Affiliates: This deliverable is considered Developed Content as defined in the AWS Service Terms.
# SPDX-License-Identifier: Apache-2.0
import unittest

import helpers  # noqa: F401  (sets sys.path)
from app.errors import ApiError
from app.names import split_name
from app.service import validate_create


class SplitNameTest(unittest.TestCase):
    def test_chinese_single_surname(self):
        self.assertEqual(split_name("张三"), ("三", "张"))
        self.assertEqual(split_name("王小明"), ("小明", "王"))

    def test_chinese_compound_surname(self):
        self.assertEqual(split_name("欧阳娜娜"), ("娜娜", "欧阳"))
        self.assertEqual(split_name("司马懿"), ("懿", "司马"))

    def test_two_char_name_starting_with_compound_prefix_is_not_compound(self):
        # “欧阳”本身两个字时不能当复姓，否则名为空
        self.assertEqual(split_name("欧阳"), ("阳", "欧"))

    def test_minority_name_with_dot(self):
        self.assertEqual(split_name("迪丽热巴·迪力木拉提"), ("迪丽热巴", "迪力木拉提"))

    def test_alias_in_parentheses_ignored(self):
        self.assertEqual(split_name("张三(Sam)"), ("三", "张"))
        self.assertEqual(split_name("李四（Lee）"), ("四", "李"))

    def test_english_names(self):
        self.assertEqual(split_name("Sam Zhang"), ("Sam", "Zhang"))
        self.assertEqual(split_name("Mary Jane Watson"), ("Mary Jane", "Watson"))

    def test_single_token_fills_both(self):
        self.assertEqual(split_name("Cursor"), ("Cursor", "Cursor"))
        self.assertEqual(split_name("张"), ("张", "张"))


class ValidateCreateTest(unittest.TestCase):
    def base(self, **kw):
        body = {"email": "Zhang.San@Example.com", "displayName": "张三", "mode": "SUBSCRIPTION", "tier": "PRO"}
        body.update(kw)
        return {k: v for k, v in body.items() if v is not None}

    def assertInvalid(self, body, field):
        with self.assertRaises(ApiError) as cm:
            validate_create(body)
        self.assertEqual(cm.exception.status, 400)
        self.assertEqual(cm.exception.code, "INVALID_PARAMETER")
        self.assertEqual(cm.exception.data.get("field"), field)
        return cm.exception

    def test_normalizes_email_and_username(self):
        req = validate_create(self.base())
        self.assertEqual(req.email, "zhang.san@example.com")
        self.assertEqual(req.email_raw, "Zhang.San@Example.com")
        self.assertEqual(req.user_name, "zhang.san@example.com")
        self.assertEqual((req.given_name, req.family_name), ("三", "张"))
        self.assertEqual(req.plan_key, "PRO")

    def test_missing_and_bad_email(self):
        self.assertIn("email", self.assertInvalid(self.base(email=None), "email").message)
        self.assertInvalid(self.base(email="not-an-email"), "email")
        self.assertInvalid(self.base(email=123), "email")

    def test_missing_display_name(self):
        self.assertInvalid(self.base(displayName="  "), "displayName")

    def test_mode_rules(self):
        self.assertInvalid(self.base(mode=None), "mode")
        self.assertInvalid(self.base(mode="FREE"), "mode")
        self.assertInvalid(self.base(tier=None), "tier")
        self.assertInvalid(self.base(mode="CREDIT_SHARING"), "tier")  # 共享额度不应带 tier
        self.assertInvalid(self.base(tier="ULTRA"), "tier")

    def test_mode_and_tier_aliases(self):
        self.assertEqual(validate_create(self.base(mode="credit-pool", tier=None)).plan_key, "CREDIT_SHARING")
        self.assertEqual(validate_create(self.base(tier="Pro+")).plan_key, "PRO_PLUS")
        self.assertEqual(validate_create(self.base(tier="pro max")).plan_key, "PRO_MAX")
        self.assertEqual(validate_create(self.base(tier="power")).plan_key, "POWER")

    def test_explicit_names_and_username(self):
        req = validate_create(self.base(userName="E1001", givenName="San", familyName="Zhang"))
        self.assertEqual(req.user_name, "e1001")
        self.assertEqual((req.given_name, req.family_name), ("San", "Zhang"))

    def test_username_rules(self):
        self.assertInvalid(self.base(email="o'brien@example.com"), "userName")  # 邮箱合法但不适合作用户名
        self.assertInvalid(self.base(userName="Administrator"), "userName")

    def test_body_must_be_object(self):
        with self.assertRaises(ApiError) as cm:
            validate_create(["x"])
        self.assertEqual(cm.exception.code, "INVALID_PARAMETER")

    def test_request_id_length(self):
        self.assertInvalid(self.base(requestId="x" * 129), "requestId")
        self.assertEqual(validate_create(self.base(requestId=" A-1 ")).request_id, "A-1")


if __name__ == "__main__":
    unittest.main()
