"""Canadian Kumo Cloud /login/v2 client for retrieving device credentials.

Canadian Mitsubishi Comfort / Kumo Cloud accounts (MESCA) authenticate against
https://mesca-prod.kumocloud.com using the /login/v2 endpoint and an
app-issued mobile deviceToken. Unlike US Comfort V3, /login/v2 returns each
unit's local-control credentials (password, cryptoSerial, mac, address, label,
unitType) directly inside nested zoneTable objects.

NOTE: Canadian support is community-maintained on a best-effort basis.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re

import requests

from .const import CANADA_BASE_URL

_LOGGER = logging.getLogger(__name__)

CANADA_V2_APP_VERSION = "2.28.5"
CANADA_CLOUD_TIMEOUT = (10, 30)  # (connect, read)

CANADA_V2_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "text/plain",
    "Origin": "file://",
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
    ),
}

_DEVICE_TOKEN_PREFIX_RE = re.compile(r'^"?deviceToken"?\s*:\s*(.*)$')
_DEVICE_KEY_RE = re.compile(r'"device"\s*:\s*')
_EMAIL_VERIFIED_BOUNDARY_RE = re.compile(r',\s*"emailIsVerified"\s*:')
_NEXT_KEY_OR_CLOSE_RE = re.compile(r',\s*"[^"\\]+"\s*:|\s*\}')


class KumoCloudCanadaV2:
    """Client for the Canadian MESCA /login/v2 credential endpoint."""

    def __init__(
        self,
        username: str,
        password: str,
        device_token: str | None = None,
    ) -> None:
        self._username = username
        self._password = password
        # App-issued mobile deviceToken required by mesca-prod /login/v2; never log it.
        self._device_token = device_token
        self._devices: dict = {}

    @staticmethod
    def _normalize_device_token(raw_token: str | None) -> str | None:
        """Normalize a pasted deviceToken value, rejecting obviously malformed input.

        Accepts either the bare token string or a JSON key/value snippet like
        ``deviceToken:"<token>"`` or ``"deviceToken": "<token>"``.
        """
        if not raw_token or not isinstance(raw_token, str):
            return None

        token = raw_token.strip()
        if not token:
            return None

        if token in ("deviceToken", '"deviceToken"'):
            _LOGGER.warning("Canadian /login/v2 device token format is invalid")
            return None

        match = _DEVICE_TOKEN_PREFIX_RE.match(token)
        if match:
            token = match.group(1).strip()

        token = token.rstrip(",").strip()
        if len(token) >= 2 and token[0] == '"' and token[-1] == '"':
            token = token[1:-1].strip()

        if not token:
            return None

        if '"' in token or "\r" in token or "\n" in token:
            _LOGGER.warning(
                "Canadian /login/v2 device token contains invalid characters"
            )
            return None

        return token

    @staticmethod
    def _parse_response_json(raw_text: str) -> tuple[bool, object, bool]:
        """Parse the /login/v2 response body, working around known server JSON quirks.

        Returns ``(parsed_ok, payload, device_field_redacted)``.
        """
        try:
            return True, json.loads(raw_text), False
        except ValueError:
            pass

        # Some regional responses contain unescaped control characters.
        try:
            return True, json.loads(raw_text, strict=False), False
        except ValueError:
            pass

        # The Canadian service may echo a malformed "device" field repeating the
        # submitted mobile-app token. That field is unused after login; redact it
        # in memory while preserving account and zoneTable data.
        device_match = _DEVICE_KEY_RE.search(raw_text)
        if not device_match:
            return False, None, False

        field_start = device_match.start()
        value_start = device_match.end()

        # Collect candidate end offsets for the malformed "device" value,
        # prioritizing the observed ,"emailIsVerified": boundary first.
        candidate_ends: list[int] = []
        email_match = _EMAIL_VERIFIED_BOUNDARY_RE.search(raw_text, value_start)
        if email_match:
            candidate_ends.append(email_match.start())

        for boundary in _NEXT_KEY_OR_CLOSE_RE.finditer(raw_text, value_start):
            pos = boundary.start()
            if pos not in candidate_ends:
                candidate_ends.append(pos)
            # Limit boundary probes to avoid pathological scanning on huge garbage.
            if len(candidate_ends) >= 32:
                break

        for field_end in candidate_ends:
            sanitized = (
                raw_text[:field_start] + '"device":"redacted"' + raw_text[field_end:]
            )
            try:
                return True, json.loads(sanitized, strict=False), True
            except ValueError:
                continue

        return False, None, bool(candidate_ends)

    def login(self) -> bool:
        """Authenticate against mesca-prod /login/v2 and extract device credentials."""
        self._devices = {}
        device_token = self._normalize_device_token(self._device_token)
        if not device_token:
            _LOGGER.warning("Canadian /login/v2 requires a valid device token")
            return False

        body = {
            "username": self._username,
            "password": self._password,
            "appVersion": CANADA_V2_APP_VERSION,
            "deviceToken": device_token,
        }

        try:
            resp = requests.post(
                f"{CANADA_BASE_URL}/login/v2",
                headers=CANADA_V2_HEADERS,
                data=json.dumps(body, separators=(",", ":")),
                timeout=CANADA_CLOUD_TIMEOUT,
                allow_redirects=False,
            )
        except Exception as ex:
            _LOGGER.warning("Canadian /login/v2 error: %s", ex)
            return False

        if not resp.ok:
            # Do not log response body in case credentials/deviceToken are echoed.
            _LOGGER.warning("Canadian /login/v2 failed: HTTP %s", resp.status_code)
            return False

        parsed_ok, payload, device_redacted = self._parse_response_json(resp.text)
        if not parsed_ok:
            _LOGGER.warning(
                "Canadian /login/v2 parse error (status=%s, type=%s, "
                "bytes=%d, sha256=%s, device_redacted=%s)",
                resp.status_code,
                resp.headers.get("Content-Type", ""),
                len(resp.content),
                hashlib.sha256(resp.content).hexdigest(),
                device_redacted,
            )
            return False

        if not isinstance(payload, (list, dict)):
            _LOGGER.warning(
                "Canadian /login/v2 returned unexpected JSON type: %s",
                type(payload).__name__,
            )
            return False

        self._devices = self._extract_v2_devices(payload)
        if not self._devices:
            _LOGGER.warning("Canadian /login/v2 returned no devices")
            return False

        _LOGGER.info("Canadian /login/v2 successful (%d devices)", len(self._devices))
        return True

    @staticmethod
    def _extract_v2_devices(payload: object) -> dict:
        """Extract local credentials from nested /login/v2 zoneTable records."""
        devices: dict = {}

        def _visit(node: object) -> None:
            if isinstance(node, dict):
                zone_table = node.get("zoneTable")
                if isinstance(zone_table, dict):
                    for serial, zone in zone_table.items():
                        if (
                            not isinstance(serial, str)
                            or not serial.strip()
                            or not isinstance(zone, dict)
                        ):
                            continue

                        dev = devices.setdefault(
                            serial,
                            {
                                "label": "",
                                "unitType": "ductless",
                                "mac": "",
                                "address": "",
                                "serial": serial,
                                "password": "",
                                "cryptoSerial": "",
                            },
                        )

                        for field in (
                            "label",
                            "unitType",
                            "mac",
                            "address",
                            "password",
                            "cryptoSerial",
                        ):
                            value = zone.get(field)
                            if isinstance(value, str) and value:
                                dev[field] = value

                # Continue recursing into children/siblings, but do not descend
                # into zoneTable's own zone telemetry sub-dicts.
                for key, value in node.items():
                    if key != "zoneTable":
                        _visit(value)
                return

            if isinstance(node, list):
                for item in node:
                    _visit(item)

        _visit(payload)
        return devices

    def get_all_device_credentials(self) -> dict:
        """Retrieve credentials for all devices on a Canadian MESCA account.

        Returns dict: serial -> {password, cryptoSerial, label, unitType, mac, address, serial}
        """
        if not self.login():
            _LOGGER.warning("Canadian /login/v2 login failed")
            return {}

        has_crypto = sum(1 for d in self._devices.values() if d.get("cryptoSerial"))
        has_pw = sum(1 for d in self._devices.values() if d.get("password"))
        _LOGGER.info(
            "Canadian v2 credentials: %d/%d cryptoSerial, %d/%d password",
            has_crypto,
            len(self._devices),
            has_pw,
            len(self._devices),
        )
        return self._devices
