"""Tests for Canadian MESCA /login/v2 support and explicit region selection."""

import json
import logging
import unittest
from unittest.mock import MagicMock, patch

import requests

from pykumo import (
    CanadaAppVersion,
    CanadaLoginError,
    KumoCloudAccount,
    KumoCloudCanadaV2,
    KumoRegion,
)
from pykumo.const import CANADA_BASE_URL
from pykumo.py_kumo_cloud_account_canada import (
    CANADA_V2_APP_HEADERS,
    CANADA_V2_APP_VERSION,
    CANADA_V2_LEGACY_HEADERS,
)


def _sample_v2_payload(username: str, device_field: str | None = None) -> list:
    account_info = {"email": username}
    if device_field is not None:
        account_info["device"] = device_field
    return [
        account_info,
        {},
        {
            "zoneTable": None,
            "children": [
                {
                    "zoneTable": {
                        "SER_A": {
                            "label": "Living Room",
                            "unitType": "ductless",
                            "mac": "aa:bb:cc:dd:ee:01",
                            "address": "192.168.2.10",
                            "password": "cHcx",
                            "cryptoSerial": "0123456789ABCDEF01",
                            # Nested zoneTable inside a zone's telemetry must be ignored
                            "reportedCondition": {
                                "zoneTable": {
                                    "BOGUS": {
                                        "password": "cHcx",
                                        "cryptoSerial": "0123456789ABCDEF01",
                                    }
                                }
                            },
                        },
                        "BAD_NON_DICT": "ignore-me",
                    },
                    "children": [
                        {
                            "zoneTable": {
                                "SER_B": {
                                    "label": "Kumo Station",
                                    "unitType": "headless",
                                    "mac": "aa:bb:cc:dd:ee:02",
                                    "address": "192.168.2.11",
                                    "password": "cHcy",
                                    "cryptoSerial": "FEDCBA987654321002",
                                }
                            }
                        }
                    ],
                }
            ],
        },
    ]


class TestKumoCloudCanadaV2(unittest.TestCase):
    def setUp(self):
        self.username = "canadian@example.ca"
        self.password = "super-secret-pass"
        self.device_token = "tok_abc123_secret_mobile_token"

    def test_app_version_resolution_and_validation(self):
        # Default without token -> 2.2.0
        c_default = KumoCloudCanadaV2(self.username, self.password)
        self.assertEqual(c_default.app_version, CanadaAppVersion.V2_2_0)

        # Backwards-compatible default with token -> 2.28.5
        c_compat = KumoCloudCanadaV2(
            self.username, self.password, device_token=self.device_token
        )
        self.assertEqual(c_compat.app_version, CanadaAppVersion.V2_28_5)

        # Explicit 2.28.5 without token is valid
        c_28_notok = KumoCloudCanadaV2(
            self.username,
            self.password,
            device_token=None,
            app_version=CanadaAppVersion.V2_28_5,
        )
        self.assertEqual(c_28_notok.app_version, CanadaAppVersion.V2_28_5)

        # Explicit 2.2.0 with blank/whitespace token is valid
        c_20_blank = KumoCloudCanadaV2(
            self.username,
            self.password,
            device_token="   ",
            app_version="2.2.0",
        )
        self.assertEqual(c_20_blank.app_version, CanadaAppVersion.V2_2_0)

        # 2.2.0 with non-empty token is rejected
        with self.assertRaisesRegex(ValueError, "2.2.0"):
            KumoCloudCanadaV2(
                self.username,
                self.password,
                device_token=self.device_token,
                app_version=CanadaAppVersion.V2_2_0,
            )

        # Unsupported appVersion is rejected
        for bad_ver in ("1.0.0", "3.2.4", "", 220):
            with self.assertRaisesRegex(ValueError, "Unsupported Canadian appVersion"):
                KumoCloudCanadaV2(self.username, self.password, app_version=bad_ver)

    def test_normalize_device_token_variants(self):
        self.assertEqual(
            KumoCloudCanadaV2._normalize_device_token("  abc123  "), "abc123"
        )
        self.assertEqual(
            KumoCloudCanadaV2._normalize_device_token("deviceToken:abc123"), "abc123"
        )
        self.assertEqual(
            KumoCloudCanadaV2._normalize_device_token('"deviceToken": "abc123",'),
            "abc123",
        )
        self.assertEqual(
            KumoCloudCanadaV2._normalize_device_token('deviceToken:"abc:def:123"'),
            "abc:def:123",
        )
        # Bare tokens whose value happens to start with "deviceToken" must not be mangled
        self.assertEqual(
            KumoCloudCanadaV2._normalize_device_token("deviceToken_real_value"),
            "deviceToken_real_value",
        )
        self.assertEqual(
            KumoCloudCanadaV2._normalize_device_token("deviceToken123:abc"),
            "deviceToken123:abc",
        )

    def test_normalize_device_token_rejects_invalid(self):
        for bad in (
            None,
            "",
            "   ",
            "deviceToken",
            '"deviceToken"',
            '"deviceToken": ""',
            'abc"def',
            "abc\ndef",
            "abc\rdef",
        ):
            self.assertIsNone(KumoCloudCanadaV2._normalize_device_token(bad))

    @patch("pykumo.py_kumo_cloud_account_canada.requests.post")
    def test_login_v2_2_0_omits_device_token_and_uses_json_headers(self, mock_post):
        payload = _sample_v2_payload(self.username)
        mock_post.return_value = MagicMock(
            ok=True,
            status_code=200,
            text=json.dumps(payload),
            content=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )

        client = KumoCloudCanadaV2(self.username, self.password)
        creds = client.get_all_device_credentials()

        mock_post.assert_called_once()
        self.assertEqual(mock_post.call_args.args[0], f"{CANADA_BASE_URL}/login/v2")
        self.assertIs(mock_post.call_args.kwargs["allow_redirects"], False)
        self.assertEqual(
            mock_post.call_args.kwargs["headers"], CANADA_V2_LEGACY_HEADERS
        )
        self.assertNotIn("Origin", mock_post.call_args.kwargs["headers"])
        self.assertNotIn("User-Agent", mock_post.call_args.kwargs["headers"])
        sent_body = json.loads(mock_post.call_args.kwargs["data"])
        self.assertEqual(
            sent_body,
            {
                "username": self.username,
                "password": self.password,
                "appVersion": "2.2.0",
            },
        )
        self.assertNotIn("deviceToken", sent_body)
        self.assertIsNone(client.last_error)
        self.assertEqual(client.last_status_code, 200)
        self.assertEqual(set(creds.keys()), {"SER_A", "SER_B"})

    @patch("pykumo.py_kumo_cloud_account_canada.requests.post")
    def test_login_v2_28_5_without_device_token_omits_key_and_uses_app_headers(
        self, mock_post
    ):
        payload = _sample_v2_payload(self.username)
        mock_post.return_value = MagicMock(
            ok=True,
            status_code=200,
            text=json.dumps(payload),
            content=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )

        client = KumoCloudCanadaV2(
            self.username,
            self.password,
            device_token="   ",
            app_version=CanadaAppVersion.V2_28_5,
        )
        creds = client.get_all_device_credentials()

        mock_post.assert_called_once()
        self.assertEqual(mock_post.call_args.kwargs["headers"], CANADA_V2_APP_HEADERS)
        sent_body = json.loads(mock_post.call_args.kwargs["data"])
        self.assertEqual(
            sent_body,
            {
                "username": self.username,
                "password": self.password,
                "appVersion": CANADA_V2_APP_VERSION,
            },
        )
        self.assertNotIn("deviceToken", sent_body)
        self.assertIsNone(client.last_error)
        self.assertEqual(set(creds.keys()), {"SER_A", "SER_B"})

    @patch("pykumo.py_kumo_cloud_account_canada.requests.post")
    def test_login_calls_mesca_v2_directly_and_extracts_nested_zonetables(
        self, mock_post
    ):
        payload = _sample_v2_payload(self.username, device_field=self.device_token)
        mock_resp = MagicMock(
            ok=True,
            status_code=200,
            text=json.dumps(payload),
            content=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        mock_post.return_value = mock_resp

        client = KumoCloudCanadaV2(
            self.username,
            self.password,
            device_token=f"deviceToken:{self.device_token}",
        )
        creds = client.get_all_device_credentials()

        # Must hit mesca-prod /login/v2 directly (single POST, no redirects, never /v3/login)
        mock_post.assert_called_once()
        url = mock_post.call_args.args[0]
        self.assertEqual(url, f"{CANADA_BASE_URL}/login/v2")
        self.assertIs(mock_post.call_args.kwargs["allow_redirects"], False)
        sent_body = json.loads(mock_post.call_args.kwargs["data"])
        self.assertEqual(
            sent_body,
            {
                "username": self.username,
                "password": self.password,
                "appVersion": CANADA_V2_APP_VERSION,
                "deviceToken": self.device_token,
            },
        )
        self.assertEqual(mock_post.call_args.kwargs["headers"], CANADA_V2_APP_HEADERS)
        self.assertIsNone(client.last_error)
        self.assertEqual(client.last_status_code, 200)

        self.assertEqual(set(creds.keys()), {"SER_A", "SER_B"})
        self.assertEqual(creds["SER_A"]["label"], "Living Room")
        self.assertEqual(creds["SER_A"]["address"], "192.168.2.10")
        self.assertEqual(creds["SER_A"]["password"], "cHcx")
        self.assertEqual(creds["SER_A"]["cryptoSerial"], "0123456789ABCDEF01")
        self.assertEqual(creds["SER_B"]["unitType"], "headless")
        self.assertEqual(creds["SER_B"]["address"], "192.168.2.11")

    def test_extract_v2_devices_ignores_non_string_fields_and_merges_partials(self):
        payload = [
            {
                "zoneTable": {
                    "SER1": {
                        "label": "Bedroom",
                        "address": 12345,  # non-string ignored
                        "password": ["bad"],  # non-string ignored
                        "cryptoSerial": "0123456789ABCDEF01",
                    }
                }
            },
            {
                "zoneTable": {
                    "SER1": {
                        "address": "192.168.1.99",
                        "password": "cHcx",
                    }
                }
            },
        ]
        devices = KumoCloudCanadaV2._extract_v2_devices(payload)
        self.assertEqual(devices["SER1"]["label"], "Bedroom")
        self.assertEqual(devices["SER1"]["unitType"], "ductless")
        self.assertEqual(devices["SER1"]["address"], "192.168.1.99")
        self.assertEqual(devices["SER1"]["password"], "cHcx")
        self.assertEqual(devices["SER1"]["cryptoSerial"], "0123456789ABCDEF01")

    @patch("pykumo.py_kumo_cloud_account_canada.requests.post")
    def test_login_sanitizes_malformed_device_field_before_email_is_verified(
        self, mock_post
    ):
        raw = (
            '[{"device":"bad"unquoted"token", "emailIsVerified": true},'
            "{},"
            '{"children":[{"zoneTable":{"SER1":{'
            '"label":"Den","password":"cHcx","cryptoSerial":"0123456789ABCDEF01",'
            '"mac":"aa:bb:cc:dd:ee:ff","unitType":"ductless"}}}]}]'
        )
        mock_post.return_value = MagicMock(
            ok=True,
            status_code=200,
            text=raw,
            content=raw.encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )

        client = KumoCloudCanadaV2(
            self.username, self.password, device_token=self.device_token
        )
        creds = client.get_all_device_credentials()

        self.assertIn("SER1", creds)
        self.assertEqual(creds["SER1"]["label"], "Den")

    @patch("pykumo.py_kumo_cloud_account_canada.requests.post")
    def test_login_sanitizes_malformed_device_field_with_whitespace_and_braces(
        self, mock_post
    ):
        raw = (
            '[{"device":"{"embedded":"brace"}", "meta": {"a": 1}},'
            "{},"
            '{"children":[{"zoneTable":{"SER2":{'
            '"label":"Office","password":"cHcy","cryptoSerial":"0123456789ABCDEF02",'
            '"mac":"11:22:33:44:55:66","unitType":"ductless"}}}]}]'
        )
        mock_post.return_value = MagicMock(
            ok=True,
            status_code=200,
            text=raw,
            content=raw.encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )

        client = KumoCloudCanadaV2(
            self.username, self.password, device_token=self.device_token
        )
        creds = client.get_all_device_credentials()

        self.assertIn("SER2", creds)
        self.assertEqual(creds["SER2"]["label"], "Office")

    @patch("pykumo.py_kumo_cloud_account_canada.requests.post")
    def test_login_sanitizes_malformed_device_field_as_last_key(self, mock_post):
        raw = (
            '[{"emailIsVerified":true,"device":"bad"unquoted"},'
            "{},"
            '{"children":[{"zoneTable":{"SER4":{'
            '"label":"Hall","password":"cHcx","cryptoSerial":"0123456789ABCDEF04",'
            '"mac":"11:22:33:44:55:88","unitType":"ductless"}}}]}]'
        )
        mock_post.return_value = MagicMock(
            ok=True,
            status_code=200,
            text=raw,
            content=raw.encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )

        client = KumoCloudCanadaV2(
            self.username, self.password, device_token=self.device_token
        )
        creds = client.get_all_device_credentials()
        self.assertIn("SER4", creds)

    @patch("pykumo.py_kumo_cloud_account_canada.requests.post")
    def test_login_handles_unescaped_control_chars(self, mock_post):
        raw = (
            '[{"note":"line1\nline2"},'
            "{},"
            '{"children":[{"zoneTable":{"SER3":{'
            '"label":"Basement","password":"cHcz","cryptoSerial":"0123456789ABCDEF03",'
            '"mac":"11:22:33:44:55:77","unitType":"ductless"}}}]}]'
        )
        mock_post.return_value = MagicMock(
            ok=True,
            status_code=200,
            text=raw,
            content=raw.encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )

        client = KumoCloudCanadaV2(
            self.username, self.password, device_token=self.device_token
        )
        creds = client.get_all_device_credentials()

        self.assertIn("SER3", creds)

    @patch("pykumo.py_kumo_cloud_account_canada.requests.post")
    def test_login_malformed_device_token_fails_without_network_call(self, mock_post):
        for bad_token in ("deviceToken", '"deviceToken": ""', 'bad"tok', "bad\ntok"):
            client = KumoCloudCanadaV2(
                self.username,
                self.password,
                device_token=bad_token,
                app_version=CanadaAppVersion.V2_28_5,
            )
            self.assertEqual(client.get_all_device_credentials(), {})
            self.assertEqual(client.last_error, CanadaLoginError.INVALID_DEVICE_TOKEN)
            self.assertIsNone(client.last_status_code)
        mock_post.assert_not_called()

    @patch("pykumo.py_kumo_cloud_account_canada.requests.post")
    def test_login_http_auth_errors_classify_as_invalid_auth(self, mock_post):
        for status_code in (401, 403):
            mock_post.return_value = MagicMock(
                ok=False,
                status_code=status_code,
                text=f'{{"error":"denied","username":"{self.username}","password":"{self.password}"}}',
                content=b"err",
                headers={"Content-Type": "application/json"},
            )
            client = KumoCloudCanadaV2(self.username, self.password)
            with self.assertLogs(
                "pykumo.py_kumo_cloud_account_canada", level=logging.WARNING
            ) as cm:
                creds = client.get_all_device_credentials()

            self.assertEqual(creds, {})
            self.assertEqual(client.last_error, CanadaLoginError.INVALID_AUTH)
            self.assertEqual(client.last_status_code, status_code)
            combined_logs = "\n".join(cm.output)
            self.assertIn("reason=invalid_auth", combined_logs)
            self.assertIn(f"status={status_code}", combined_logs)
            self.assertNotIn(self.password, combined_logs)
            self.assertNotIn(self.username, combined_logs)

    @patch("pykumo.py_kumo_cloud_account_canada.requests.post")
    def test_login_http_server_rejection_does_not_log_secrets(self, mock_post):
        for status_code in (400, 422, 500, 503):
            mock_post.return_value = MagicMock(
                ok=False,
                status_code=status_code,
                text=f'{{"error":"bad","deviceToken":"{self.device_token}"}}',
                content=b"err",
                headers={"Content-Type": "application/json"},
            )

            client = KumoCloudCanadaV2(
                self.username, self.password, device_token=self.device_token
            )
            with self.assertLogs(
                "pykumo.py_kumo_cloud_account_canada", level=logging.WARNING
            ) as cm:
                creds = client.get_all_device_credentials()

            self.assertEqual(creds, {})
            self.assertEqual(client.last_error, CanadaLoginError.SERVER_REJECTED)
            self.assertEqual(client.last_status_code, status_code)
            combined_logs = "\n".join(cm.output)
            self.assertIn("reason=server_rejected", combined_logs)
            self.assertIn(f"status={status_code}", combined_logs)
            self.assertNotIn(self.device_token, combined_logs)
            self.assertNotIn(self.password, combined_logs)

    @patch("pykumo.py_kumo_cloud_account_canada.requests.post")
    def test_login_redirect_classifies_as_cannot_connect(self, mock_post):
        mock_post.return_value = MagicMock(
            ok=True,  # requests.Response.ok is True for 3xx!
            status_code=302,
            text="",
            content=b"",
            headers={"Location": "https://other.example/login"},
        )
        client = KumoCloudCanadaV2(self.username, self.password)
        with self.assertLogs(
            "pykumo.py_kumo_cloud_account_canada", level=logging.WARNING
        ) as cm:
            creds = client.get_all_device_credentials()

        self.assertEqual(creds, {})
        self.assertEqual(client.last_error, CanadaLoginError.CANNOT_CONNECT)
        self.assertEqual(client.last_status_code, 302)
        self.assertIn("unexpected redirect", "\n".join(cm.output))

    @patch("pykumo.py_kumo_cloud_account_canada.requests.post")
    def test_login_parse_error_does_not_log_secrets(self, mock_post):
        raw_html = (
            f"<html>error {self.device_token} {self.password} 0123456789ABCDEF01</html>"
        )
        mock_post.return_value = MagicMock(
            ok=True,
            status_code=200,
            text=raw_html,
            content=raw_html.encode("utf-8"),
            headers={"Content-Type": "text/html"},
        )

        client = KumoCloudCanadaV2(
            self.username, self.password, device_token=self.device_token
        )
        with self.assertLogs(
            "pykumo.py_kumo_cloud_account_canada", level=logging.WARNING
        ) as cm:
            creds = client.get_all_device_credentials()

        self.assertEqual(creds, {})
        self.assertEqual(client.last_error, CanadaLoginError.INVALID_RESPONSE)
        self.assertEqual(client.last_status_code, 200)
        combined_logs = "\n".join(cm.output)
        self.assertIn("parse error", combined_logs)
        self.assertIn("sha256=", combined_logs)
        self.assertNotIn(self.device_token, combined_logs)
        self.assertNotIn(self.password, combined_logs)
        self.assertNotIn("0123456789ABCDEF01", combined_logs)

    @patch("pykumo.py_kumo_cloud_account_canada.requests.post")
    def test_login_handles_non_container_empty_missing_creds_and_network_errors(
        self, mock_post
    ):
        # Non-container JSON -> INVALID_RESPONSE
        for body in ("null", "123", '"oops"'):
            mock_post.return_value = MagicMock(
                ok=True,
                status_code=200,
                text=body,
                content=body.encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            client = KumoCloudCanadaV2(self.username, self.password)
            self.assertEqual(client.get_all_device_credentials(), {})
            self.assertEqual(client.last_error, CanadaLoginError.INVALID_RESPONSE)
            self.assertEqual(client.last_status_code, 200)

        # Valid JSON container with no usable devices/credentials -> NO_DEVICES
        missing_creds_payload = json.dumps(
            [
                {},
                {},
                {
                    "children": [
                        {
                            "zoneTable": {
                                "SER_EMPTY": {
                                    "label": "Stripped Unit",
                                    "mac": "aa:bb:cc:dd:ee:01",
                                }
                            }
                        }
                    ]
                },
            ]
        )
        for body in ("[]", "{}", '{"error": "invalid"}', missing_creds_payload):
            mock_post.return_value = MagicMock(
                ok=True,
                status_code=200,
                text=body,
                content=body.encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            client = KumoCloudCanadaV2(self.username, self.password)
            self.assertEqual(client.get_all_device_credentials(), {})
            self.assertEqual(client.last_error, CanadaLoginError.NO_DEVICES)
            self.assertEqual(client.last_status_code, 200)

        # Network errors -> CANNOT_CONNECT
        for err in (
            requests.exceptions.Timeout("timed out"),
            requests.exceptions.ConnectionError("dns failed"),
        ):
            mock_post.side_effect = err
            client = KumoCloudCanadaV2(self.username, self.password)
            self.assertEqual(client.get_all_device_credentials(), {})
            self.assertEqual(client.last_error, CanadaLoginError.CANNOT_CONNECT)
            self.assertIsNone(client.last_status_code)


class TestKumoCloudAccountRegionDispatch(unittest.TestCase):
    def setUp(self):
        self.valid_cache = [
            {},
            {},
            {
                "children": [
                    {
                        "zoneTable": {
                            "SER_CA": {
                                "serial": "SER_CA",
                                "label": "Maple Room",
                                "address": "192.168.2.50",
                                "password": "cHcx",
                                "cryptoSerial": "0123456789ABCDEF01",
                                "mac": "aa:bb:cc:dd:ee:01",
                                "unitType": "ductless",
                            }
                        }
                    }
                ]
            },
        ]

    def test_invalid_region_raises_value_error(self):
        for bad_region in ("mars", "US", "", None, 123):
            with self.assertRaisesRegex(
                ValueError, r"Unsupported Kumo region .* supported regions are: us, ca"
            ):
                KumoCloudAccount("u", "p", region=bad_region)
            with self.assertRaisesRegex(
                ValueError, r"Unsupported Kumo region .* supported regions are: us, ca"
            ):
                KumoCloudAccount.Factory(username="u", password="p", region=bad_region)

    def test_invalid_canada_app_version_or_token_combo_raises_value_error(self):
        with self.assertRaisesRegex(ValueError, "Unsupported Canadian appVersion"):
            KumoCloudAccount("u", "p", region=KumoRegion.CANADA, canada_app_version="9")

        with self.assertRaisesRegex(ValueError, "2.2.0"):
            KumoCloudAccount(
                "u",
                "p",
                region=KumoRegion.CANADA,
                canada_app_version=CanadaAppVersion.V2_2_0,
                device_token="tok-123",
            )

    @patch("pykumo.py_kumo_cloud_account.KumoCloudCanadaV2")
    @patch("pykumo.py_kumo_cloud_account.KumoCloudV3")
    @patch("pykumo.py_kumo_cloud_account.probe_ip")
    def test_canada_region_uses_canada_client_only_and_probes_returned_address(
        self, mock_probe_ip, mock_v3, mock_canada
    ):
        mock_canada.return_value.get_all_device_credentials.return_value = {
            "SER_CA": {
                "serial": "SER_CA",
                "label": "Maple Room",
                "address": "192.168.2.50",
                "password": "cHcx",
                "cryptoSerial": "0123456789ABCDEF01",
                "mac": "aa:bb:cc:dd:ee:01",
                "unitType": "ductless",
            }
        }
        mock_canada.return_value.last_error = None
        mock_canada.return_value.last_status_code = 200
        mock_probe_ip.return_value = True

        # String region "ca" and canada_app_version also accepted in __init__
        account = KumoCloudAccount(
            "canadian@example.ca",
            "account-pw",
            region="ca",
            device_token="tok-123",
            canada_app_version="2.28.5",
        )
        self.assertTrue(account.try_setup())

        mock_v3.assert_not_called()
        mock_canada.assert_called_once_with(
            "canadian@example.ca",
            "account-pw",
            device_token="tok-123",
            app_version=CanadaAppVersion.V2_28_5,
        )
        self.assertIsNone(account.last_canada_error)
        self.assertEqual(account.last_canada_status_code, 200)
        self.assertEqual(account.get_address("SER_CA"), "192.168.2.50")

        # Verify saved raw JSON does not retain account password or device_token
        raw_str = json.dumps(account.get_raw_json())
        self.assertNotIn("tok-123", raw_str)
        self.assertNotIn("account-pw", raw_str)

    @patch("pykumo.py_kumo_cloud_account.KumoCloudCanadaV2")
    def test_canada_login_failure_propagates_error_and_status(self, mock_canada):
        mock_canada.return_value.get_all_device_credentials.return_value = {}
        mock_canada.return_value.last_error = CanadaLoginError.SERVER_REJECTED
        mock_canada.return_value.last_status_code = 500

        account = KumoCloudAccount(
            "canadian@example.ca",
            "account-pw",
            region=KumoRegion.CANADA,
            canada_app_version=CanadaAppVersion.V2_2_0,
        )
        self.assertFalse(account.try_setup())
        self.assertEqual(account.last_canada_error, CanadaLoginError.SERVER_REJECTED)
        self.assertEqual(account.last_canada_status_code, 500)

    @patch("pykumo.py_kumo_cloud_account.KumoCloudCanadaV2")
    @patch("pykumo.py_kumo_cloud_account.probe_ip")
    def test_canada_prefer_cache_skips_cloud_and_preserves_on_failure(
        self, mock_probe_ip, mock_canada
    ):
        mock_probe_ip.return_value = True

        account = KumoCloudAccount(
            "ca@example.ca",
            "pw",
            kumo_dict=self.valid_cache,
            region=KumoRegion.CANADA,
            device_token=None,
        )
        self.assertTrue(account.try_setup(prefer_cache=True))
        mock_canada.assert_not_called()
        self.assertEqual(account.get_address("SER_CA"), "192.168.2.50")

        # Without prefer_cache, cloud error falls back cleanly to cached units
        mock_canada.return_value.get_all_device_credentials.side_effect = RuntimeError(
            "cloud down"
        )
        mock_canada.return_value.last_error = None
        mock_canada.return_value.last_status_code = None
        self.assertTrue(account.try_setup(prefer_cache=False))
        self.assertEqual(account.get_address("SER_CA"), "192.168.2.50")

    @patch("pykumo.py_kumo_cloud_account.KumoCloudCanadaV2")
    @patch("pykumo.py_kumo_cloud_account.KumoCloudV3")
    @patch("pykumo.py_kumo_cloud_account.probe_candidate_ips")
    def test_default_us_region_uses_v3_client_only(
        self, mock_probe_candidate, mock_v3, mock_canada
    ):
        mock_v3.return_value.get_all_device_credentials.return_value = {
            "SER_US": {
                "serial": "SER_US",
                "label": "Living Room",
                "password": "cHcx",
                "cryptoSerial": "0123456789ABCDEF01",
                "mac": "aa:bb:cc:dd:ee:01",
                "unitType": "ductless",
            }
        }
        mock_probe_candidate.return_value = {"SER_US": "192.168.1.50"}

        account = KumoCloudAccount("us@example.com", "pw")
        self.assertTrue(
            account.try_setup(candidate_ips={"aa:bb:cc:dd:ee:01": "192.168.1.50"})
        )

        mock_canada.assert_not_called()
        mock_v3.assert_called_once_with("us@example.com", "pw")

    @patch("pykumo.py_kumo_cloud_account.getpass")
    @patch("builtins.input", return_value="ca@example.ca")
    def test_factory_interactive_canada_prompts_only_for_v2_28_5(
        self, mock_input, mock_getpass
    ):
        # Default (2.2.0): only prompts for password, not device_token
        mock_getpass.side_effect = ["pw"]
        account_default = KumoCloudAccount.Factory(region=KumoRegion.CANADA)
        self.assertEqual(account_default._region, KumoRegion.CANADA)
        self.assertIsNone(account_default._device_token)
        self.assertEqual(mock_getpass.call_count, 1)

        # Explicit 2.28.5: prompts for optional device_token
        mock_getpass.reset_mock()
        mock_getpass.side_effect = ["pw", "tok-from-prompt"]
        account_28 = KumoCloudAccount.Factory(
            region=KumoRegion.CANADA,
            canada_app_version=CanadaAppVersion.V2_28_5,
        )
        self.assertEqual(account_28._device_token, "tok-from-prompt")
        self.assertEqual(mock_getpass.call_count, 2)

        # Explicit 2.28.5 with blank device_token prompt -> None
        mock_getpass.reset_mock()
        mock_getpass.side_effect = ["pw", ""]
        account_28_blank = KumoCloudAccount.Factory(
            region=KumoRegion.CANADA,
            canada_app_version=CanadaAppVersion.V2_28_5,
        )
        self.assertIsNone(account_28_blank._device_token)

        # Providing kumo_dict skips prompting
        mock_getpass.reset_mock()
        cached_account = KumoCloudAccount.Factory(
            kumo_dict=self.valid_cache, region=KumoRegion.CANADA
        )
        mock_getpass.assert_not_called()
        self.assertEqual(cached_account._region, KumoRegion.CANADA)

    def test_is_valid_local_credential(self):
        self.assertTrue(
            KumoCloudAccount._is_valid_local_credential(
                {"password": "cHcx", "cryptoSerial": "0123456789ABCDEF01"}
            )
        )
        for bad in (
            {"password": "not!base64", "cryptoSerial": "0123456789ABCDEF01"},
            {"password": "cHcx", "cryptoSerial": "not-hex"},
            {"password": "cHcx", "cryptoSerial": "0102"},  # < 9 bytes
            {"password": 123, "cryptoSerial": "0123456789ABCDEF01"},
            {"password": "cHcx", "cryptoSerial": ["0123456789ABCDEF01"]},
            {},
        ):
            self.assertFalse(KumoCloudAccount._is_valid_local_credential(bad))


if __name__ == "__main__":
    unittest.main()
