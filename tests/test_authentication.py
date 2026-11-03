"""Offline regressions for the classic and JavaScript-rendered Hager SAML flow."""
from __future__ import annotations

import ast
from dataclasses import dataclass
import html as html_module
import json
from pathlib import Path
import re
import unittest
from urllib.parse import parse_qs, urljoin, urlparse

ROOT = Path(__file__).resolve().parents[1]
API_PATH = ROOT / "custom_components/hager_local/api.py"
LOGIN = "https://e3dc.e3dc.com/auth-saml/service-providers/hager/login?app=hager"
ASSERT = "https://e3dc.e3dc.com/auth-saml/service-providers/hager/assert"
FORM = "https://login.hager.com/interaction/v2/test/login?client_id=test"
BROKER = "https://auth.hagerenergy.com/realms/customer/broker/after-post-broker-login"


def load_auth():
    names = {
        "HagerApiError", "HagerApiConnectionError", "HagerAuthenticationError",
        "HagerInteractionRequiredError", "_RawCookie", "_extract_tokens_from_url",
        "_default_cookie_path", "_store_raw_cookies", "_cookie_matches_request",
        "_build_cookie_header", "_extract_login_url", "_extract_html_attribute",
        "_extract_auto_post_form", "_extract_html_redirect_url",
        "_extract_keycloak_saml_form", "async_login_with_password",
    }
    tree = ast.parse(API_PATH.read_text(encoding="utf-8"))
    body = [ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0)]
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in names:
            body.append(node)
        elif isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id.endswith("_RE") for target in node.targets
        ):
            body.append(node)
    namespace = {
        "__name__": __name__, "dataclass": dataclass, "re": re, "json": json,
        "html_module": html_module, "parse_qs": parse_qs, "urljoin": urljoin,
        "urlparse": urlparse, "FLOW_LOGIN_URL": LOGIN,
        "E3DC_AUTH_BASE_URL": "https://e3dc.e3dc.com", "USER_AGENT": "offline-test",
        "CONF_ACCESS_TOKEN": "access_token", "CONF_REAUTH_TOKEN": "re_auth_token",
        "CookieJar": lambda **kwargs: [], "ClientError": ConnectionError,
    }
    exec(compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])), str(API_PATH), "exec"), namespace)
    return namespace


def dynamic_page(fields=None, *, page_id="saml-post-form", trailing_comma=True):
    fields = fields if fields is not None else {"SAMLResponse": "SYNTHETIC_ASSERTION+/=", "url": ASSERT}
    serialized = ",\n".join(f"{json.dumps(key)}: {json.dumps(value)}" for key, value in fields.items())
    comma = "," if trailing_comma else ""
    # Hager's new page serializes JavaScript objects with a trailing comma.
    return '<script>const kcContext = (\n{' + f'"pageId": {json.dumps(page_id)}, "samlPost": {{\n{serialized}{comma}\n}}' + '\n});</script><div id="root"></div>'


class SamlParserTests(unittest.TestCase):
    def setUp(self):
        self.auth = load_auth()

    def parse(self, page):
        return self.auth["_extract_keycloak_saml_form"](page)

    def test_current_hager_page_with_trailing_comma(self):
        self.assertEqual(self.parse(dynamic_page()), (ASSERT, {"SAMLResponse": "SYNTHETIC_ASSERTION+/="}))

    def test_standard_json_object_and_ftl_page_id(self):
        self.assertEqual(self.parse(dynamic_page(page_id="saml-post-form.ftl", trailing_comma=False))[0], ASSERT)

    def test_escaped_relay_state_is_preserved_as_json_not_html(self):
        relay = 'a="quote"&amp;b=1\\path\nnext'
        self.assertEqual(self.parse(dynamic_page({"url": ASSERT, "SAMLResponse": "a+/=", "RelayState": relay})),
                         (ASSERT, {"SAMLResponse": "a+/=", "RelayState": relay}))

    def test_unrelated_page_is_ignored(self):
        for page in ("", dynamic_page(page_id="login"), dynamic_page().replace("kcContext", "unrelated")):
            self.assertIsNone(self.parse(page))

    def test_non_script_text_is_ignored(self):
        self.assertIsNone(self.parse(dynamic_page().replace("<script>", "<pre>").replace("</script>", "</pre>")))

    def test_untrusted_destinations_are_rejected_without_payload_in_error(self):
        for destination in ("http://e3dc.e3dc.com/auth-saml/service-providers/hager/assert",
                            "https://e3dc.e3dc.com.attacker.invalid/assert",
                            "https://attacker.invalid/assert", ASSERT + "?next=evil", "/assert"):
            with self.subTest(destination=destination):
                with self.assertRaises(self.auth["HagerAuthenticationError"]) as error:
                    self.parse(dynamic_page({"url": destination, "SAMLResponse": "PRIVATE_SENTINEL"}))
                self.assertNotIn("PRIVATE_SENTINEL", str(error.exception))
                self.assertNotIn(destination, str(error.exception))

    def test_missing_empty_or_non_string_fields_are_rejected(self):
        for fields in ({"url": ASSERT}, {"url": ASSERT, "SAMLResponse": ""},
                       {"url": ASSERT, "SAMLResponse": None}, {"url": ASSERT, "SAMLResponse": 3},
                       {"SAMLResponse": "synthetic"}):
            with self.subTest(fields=fields), self.assertRaises(self.auth["HagerAuthenticationError"]):
                self.parse(dynamic_page(fields))

    def test_duplicate_fields_and_executable_javascript_are_rejected(self):
        pages = [dynamic_page().replace('"url":', '"SAMLResponse": "duplicate", "url":'),
                 dynamic_page().replace('"SYNTHETIC_ASSERTION+/="', 'stealCredentials()')]
        for page in pages:
            with self.assertRaises(self.auth["HagerAuthenticationError"]):
                self.parse(page)

    def test_legacy_html_form_still_works(self):
        page = f'<form method="post" action="{ASSERT}"><input name="SAMLResponse" value="legacy+/="><input name="RelayState" value="a&amp;b"></form>'
        self.assertEqual(self.auth["_extract_auto_post_form"](page), (ASSERT, {"SAMLResponse": "legacy+/=", "RelayState": "a&b"}))


class Headers(dict):
    def getall(self, name, default):
        return self.get(name, default)


class Response:
    def __init__(self, url, status=200, body="", location=None):
        self.url, self.status, self.body = url, status, body
        self.headers = Headers({"Location": location} if location else {})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def text(self):
        return self.body


class Session:
    def __init__(self, responses):
        self.responses, self.requests, self.cookie_jar = iter(responses), [], []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    def request(self, method, url, **kwargs):
        self.requests.append((method, url, kwargs))
        response = next(self.responses)
        if response.url != url:
            raise AssertionError(f"Unexpected URL: {url}")
        return response

    def get(self, url, **kwargs):
        return self.request("get", url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("post", url, **kwargs)


class LoginFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.auth = load_auth()

    async def login(self, page, *, destination=ASSERT):
        auth = self.auth
        session = Session([
            Response(LOGIN, 302, location=FORM), Response(FORM),
            Response(FORM, 303, location=BROKER), Response(BROKER, body=page),
            Response(destination, 302, location="https://flow.hager.com/?token=synthetic-access&reAuthToken=synthetic-refresh"),
        ])
        auth["ClientSession"] = lambda **kwargs: session
        tokens = await auth["async_login_with_password"]("synthetic@example.invalid", "synthetic-password")
        return tokens, session

    async def test_dynamic_saml_page_completes_login(self):
        tokens, session = await self.login(dynamic_page())
        self.assertEqual(tokens, {"access_token": "synthetic-access", "re_auth_token": "synthetic-refresh"})
        self.assertEqual(session.requests[-1][2]["data"], {"SAMLResponse": "SYNTHETIC_ASSERTION+/="})
        self.assertNotIn("synthetic-password", str(session.requests[-1]))

    async def test_classic_saml_page_completes_login(self):
        tokens, _ = await self.login(f'<form method="post" action="{ASSERT}"><input name="SAMLResponse" value="legacy"></form>')
        self.assertEqual(tokens["access_token"], "synthetic-access")

    async def test_invalid_dynamic_target_is_never_contacted(self):
        with self.assertRaisesRegex(self.auth["HagerAuthenticationError"], "SAML"):
            await self.login(dynamic_page({"url": "https://attacker.invalid/", "SAMLResponse": "synthetic"}))


if __name__ == "__main__":
    unittest.main()
