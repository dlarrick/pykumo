"""Tests for Canadian MESCA /login/v2 support and explicit region selection."""

import json
import logging
import unittest
from unittest.mock import MagicMock, patch

import requests

from pykumo import KumoCloudAccount, KumoCloudCanadaV2, KumoRegion
from pykumo.const import CANADA_BASE_URL
from pykumo.py_kumo_cloud_account_canada import CANADA_V2_APP_VERSION


class TestKumoCloudCanadaV2(unittest.TestCase):
    def setUp(self):
        self.username = "canadian@example.ca"
        self.password = "super-secret-pass"
        self.device_token = "tok_abc123_secret_mobile_token"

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
    def test_login_calls_mesca_v2_directly_and_extracts_nested_zonetables(
        self, mock_post
    ):
        payload = [
            {"email": self.username, "device": self.device_token},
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
        self.assertEqual(
            mock_post.call_args.kwargs["headers"]["Content-Type"], "text/plain"
        )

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
    def test_login_missing_device_token_does_not_call_network(self, mock_post):
        client = KumoCloudCanadaV2(self.username, self.password, device_token=None)
        self.assertEqual(client.get_all_device_credentials(), {})
        mock_post.assert_not_called()

    @patch("pykumo.py_kumo_cloud_account_canada.requests.post")
    def test_login_http_error_does_not_log_secrets(self, mock_post):
        mock_post.return_value = MagicMock(
            ok=False,
            status_code=500,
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
        combined_logs = "\n".join(cm.output)
        self.assertNotIn(self.device_token, combined_logs)
        self.assertNotIn(self.password, combined_logs)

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
        combined_logs = "\n".join(cm.output)
        self.assertIn("parse error", combined_logs)
        self.assertIn("sha256=", combined_logs)
        self.assertNotIn(self.device_token, combined_logs)
        self.assertNotIn(self.password, combined_logs)
        self.assertNotIn("0123456789ABCDEF01", combined_logs)

    @patch("pykumo.py_kumo_cloud_account_canada.requests.post")
    def test_login_handles_null_empty_and_network_exceptions(self, mock_post):
        for body in ("null", "[]", "{}", '{"error": "invalid"}'):
            mock_post.return_value = MagicMock(
                ok=True,
                status_code=200,
                text=body,
                content=body.encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            client = KumoCloudCanadaV2(
                self.username, self.password, device_token=self.device_token
            )
            self.assertEqual(client.get_all_device_credentials(), {})

        mock_post.side_effect = requests.exceptions.Timeout("timed out")
        client = KumoCloudCanadaV2(
            self.username, self.password, device_token=self.device_token
        )
        self.assertEqual(client.get_all_device_credentials(), {})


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
        mock_probe_ip.return_value = True

        # String region "ca" also accepted in __init__
        account = KumoCloudAccount(
            "canadian@example.ca",
            "account-pw",
            region="ca",
            device_token="tok-123",
        )
        self.assertTrue(account.try_setup())

        mock_v3.assert_not_called()
        mock_canada.assert_called_once_with(
            "canadian@example.ca", "account-pw", device_token="tok-123"
        )
        self.assertEqual(account.get_address("SER_CA"), "192.168.2.50")

        # Verify saved raw JSON does not retain account password or device_token
        raw_str = json.dumps(account.get_raw_json())
        self.assertNotIn("tok-123", raw_str)
        self.assertNotIn("account-pw", raw_str)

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
    def test_factory_interactive_canada_prompts_for_device_token(
        self, mock_input, mock_getpass
    ):
        mock_getpass.side_effect = ["pw", "tok-from-prompt"]
        account = KumoCloudAccount.Factory(region=KumoRegion.CANADA)
        self.assertEqual(account._region, KumoRegion.CANADA)
        self.assertEqual(account._device_token, "tok-from-prompt")
        self.assertEqual(mock_getpass.call_count, 2)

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
