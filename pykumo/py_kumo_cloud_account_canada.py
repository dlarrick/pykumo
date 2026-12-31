"""Canadian Kumo Cloud /login/v2 client for retrieving device credentials.

Canadian Mitsubishi Comfort / Kumo Cloud accounts (MESCA) authenticate against
https://mesca-prod.kumocloud.com using the /login/v2 endpoint. Unlike US
Comfort V3, /login/v2 returns each unit's local-control credentials (password,
cryptoSerial, mac, address, label, unitType) directly inside nested zoneTable
objects.

Two request profiles are supported:
- ``CanadaAppVersion.V2_2_0`` (legacy JSON format, no ``deviceToken``)
- ``CanadaAppVersion.V2_28_5`` (mobile app format, optional ``deviceToken``)

NOTE: Canadian support is community-maintained on a best-effort basis.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re

import requests

from .const import CANADA_BASE_URL, CanadaAppVersion, CanadaLoginError

_LOGGER = logging.getLogger(__name__)

CANADA_V2_LEGACY_APP_VERSION = CanadaAppVersion.V2_2_0.value
CANADA_V2_APP_VERSION = CanadaAppVersion.V2_28_5.value
CANADA_CLOUD_TIMEOUT = (10, 30)  # (connect, read)

SUPPORTED_CANADA_APP_VERSIONS = tuple(CanadaAppVersion)

CANADA_V2_LEGACY_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json",
}

CANADA_V2_APP_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "text/plain",
    "Origin": "file://",
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
    ),
}

# Backwards-compatible alias for 1.0.0 callers/tests
CANADA_V2_HEADERS = CANADA_V2_APP_HEADERS

_DEVICE_TOKEN_PREFIX_RE = re.compile(r'^"?deviceToken"?\s*:\s*(.*)$')
_DEVICE_KEY_RE = re.compile(r'"device"\s*:\s*')
_EMAIL_VERIFIED_BOUNDARY_RE = re.compile(r',\s*"emailIsVerified"\s*:')
_NEXT_KEY_OR_CLOSE_RE = re.compile(r',\s*"[^"\\]+"\s*:|\s*\}')


def validate_canada_app_version(
    app_version: CanadaAppVersion | str,
) -> CanadaAppVersion:
    """Validate that app_version is one of the supported CanadaAppVersion values."""
    if isinstance(app_version, CanadaAppVersion):
        return app_version
    if isinstance(app_version, str):
        try:
            return CanadaAppVersion(app_version)
        except ValueError:
            pass
    valid = ", ".join(v.value for v in SUPPORTED_CANADA_APP_VERSIONS)
    raise ValueError(
        f"Unsupported Canadian appVersion {app_version!r}; supported versions are: {valid}"
    )


def _has_raw_device_token(raw_token: object) -> bool:
    """Return True if a non-empty device_token argument was supplied."""
    if raw_token is None:
        return False
    if isinstance(raw_token, str):
        return bool(raw_token.strip())
    return True


class KumoCloudCanadaV2:
    """Client for the Canadian MESCA /login/v2 credential endpoint."""

    def __init__(
        self,
        username: str,
        password: str,
        device_token: str | None = None,
        app_version: CanadaAppVersion | str | None = None,
    ) -> None:
        self._username = username
        self._password = password
        # Optional app-issued mobile deviceToken for 2.28.5; never log it.
        self._device_token = device_token
        has_token = _has_raw_device_token(device_token)
        if app_version is None:
            self._app_version = (
                CanadaAppVersion.V2_28_5 if has_token else CanadaAppVersion.V2_2_0
            )
        else:
            self._app_version = validate_canada_app_version(app_version)

        if self._app_version == CanadaAppVersion.V2_2_0 and has_token:
            raise ValueError(
                "device_token cannot be used with Canadian appVersion 2.2.0"
            )

        self._devices: dict = {}
        self._last_error: CanadaLoginError | None = None
        self._last_status_code: int | None = None

    @property
    def app_version(self) -> CanadaAppVersion:
        """Return the resolved Canadian appVersion profile."""
        return self._app_version

    @property
    def last_error(self) -> CanadaLoginError | None:
        """Return the categorized failure reason from the most recent login attempt."""
        return self._last_error

    @property
    def last_status_code(self) -> int | None:
        """Return the HTTP status code from the most recent login attempt, if any."""
        return self._last_status_code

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
        self._last_error = None
        self._last_status_code = None

        normalized_token: str | None = None
        if _has_raw_device_token(self._device_token):
            normalized_token = self._normalize_device_token(self._device_token)
            if not normalized_token:
                self._last_error = CanadaLoginError.INVALID_DEVICE_TOKEN
                _LOGGER.warning(
                    "Canadian /login/v2 failed: reason=%s app_version=%s",
                    self._last_error.value,
                    self._app_version.value,
                )
                return False

        has_token = normalized_token is not None
        body: dict[str, str] = {
            "username": self._username,
            "password": self._password,
            "appVersion": self._app_version.value,
        }
        if has_token:
            body["deviceToken"] = normalized_token

        headers = (
            CANADA_V2_LEGACY_HEADERS
            if self._app_version == CanadaAppVersion.V2_2_0
            else CANADA_V2_APP_HEADERS
        )

        try:
            resp = requests.post(
                f"{CANADA_BASE_URL}/login/v2",
                headers=headers,
                data=json.dumps(body, separators=(",", ":")),
                timeout=CANADA_CLOUD_TIMEOUT,
                allow_redirects=False,
            )
        except (requests.exceptions.RequestException, OSError) as ex:
            self._last_error = CanadaLoginError.CANNOT_CONNECT
            _LOGGER.warning(
                "Canadian /login/v2 failed: reason=%s app_version=%s "
                "has_device_token=%s error=%s",
                self._last_error.value,
                self._app_version.value,
                has_token,
                ex,
            )
            return False

        self._last_status_code = resp.status_code

        if 300 <= resp.status_code < 400:
            self._last_error = CanadaLoginError.CANNOT_CONNECT
            _LOGGER.warning(
                "Canadian /login/v2 failed: reason=%s status=%s app_version=%s "
                "has_device_token=%s (unexpected redirect)",
                self._last_error.value,
                resp.status_code,
                self._app_version.value,
                has_token,
            )
            return False

        if not resp.ok:
            # Do not log response body in case credentials/deviceToken are echoed.
            self._last_error = (
                CanadaLoginError.INVALID_AUTH
                if resp.status_code in (401, 403)
                else CanadaLoginError.SERVER_REJECTED
            )
            _LOGGER.warning(
                "Canadian /login/v2 failed: reason=%s status=%s app_version=%s "
                "has_device_token=%s",
                self._last_error.value,
                resp.status_code,
                self._app_version.value,
                has_token,
            )
            return False

        parsed_ok, payload, device_redacted = self._parse_response_json(resp.text)
        if not parsed_ok:
            self._last_error = CanadaLoginError.INVALID_RESPONSE
            _LOGGER.warning(
                "Canadian /login/v2 parse error: reason=%s status=%s type=%s "
                "bytes=%d sha256=%s device_redacted=%s app_version=%s "
                "has_device_token=%s",
                self._last_error.value,
                resp.status_code,
                resp.headers.get("Content-Type", ""),
                len(resp.content),
                hashlib.sha256(resp.content).hexdigest(),
                device_redacted,
                self._app_version.value,
                has_token,
            )
            return False

        if not isinstance(payload, (list, dict)):
            self._last_error = CanadaLoginError.INVALID_RESPONSE
            _LOGGER.warning(
                "Canadian /login/v2 returned unexpected JSON type: reason=%s "
                "type=%s app_version=%s has_device_token=%s",
                self._last_error.value,
                type(payload).__name__,
                self._app_version.value,
                has_token,
            )
            return False

        devices = self._extract_v2_devices(payload)
        if not devices or not any(
            d.get("password") and d.get("cryptoSerial") for d in devices.values()
        ):
            self._last_error = CanadaLoginError.NO_DEVICES
            _LOGGER.warning(
                "Canadian /login/v2 failed: reason=%s status=%s app_version=%s "
                "has_device_token=%s devices_found=%d",
                self._last_error.value,
                resp.status_code,
                self._app_version.value,
                has_token,
                len(devices),
            )
            return False

        self._devices = devices
        _LOGGER.info(
            "Canadian /login/v2 successful (%d devices, app_version=%s, "
            "has_device_token=%s)",
            len(self._devices),
            self._app_version.value,
            has_token,
        )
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
