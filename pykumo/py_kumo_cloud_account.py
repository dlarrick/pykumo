"""Class used to represent the Kumo Cloud service"""

import base64
import binascii
import logging
import re
from getpass import getpass
from .const import CanadaAppVersion, CanadaLoginError, KumoRegion
from .py_kumo import PyKumo
from .py_kumo_station import PyKumoStation
from .py_kumo_cloud_account_canada import (
    KumoCloudCanadaV2,
    _has_raw_device_token,
    validate_canada_app_version,
)
from .py_kumo_cloud_account_v3 import KumoCloudV3
from .py_kumo_discovery import probe_candidate_ips, probe_ip

_LOGGER = logging.getLogger(__name__)

KUMO_UNIT_TYPE_TO_CLASS = {
    "ductless": PyKumo,
    "mvz": PyKumo,
    "sez": PyKumo,
    "pead": PyKumo,
    "headless": PyKumoStation,
}

SUPPORTED_REGIONS = tuple(KumoRegion)


def _validate_region(region: KumoRegion | str) -> KumoRegion:
    """Validate that region is one of the supported KumoRegion values."""
    if isinstance(region, KumoRegion):
        return region
    if isinstance(region, str):
        try:
            return KumoRegion(region)
        except ValueError:
            pass
    valid = ", ".join(r.value for r in SUPPORTED_REGIONS)
    raise ValueError(
        f"Unsupported Kumo region {region!r}; supported regions are: {valid}"
    )


class KumoCloudAccount:
    """API to talk to KumoCloud servers"""

    def __init__(
        self,
        username,
        password,
        kumo_dict=None,
        region: KumoRegion | str = KumoRegion.US,
        device_token: str | None = None,
        canada_app_version: CanadaAppVersion | str | None = None,
    ):
        """Constructor from credentials and optional cached config."""
        self._username = username
        self._password = password
        self._region = _validate_region(region)
        self._device_token = device_token
        self._canada_app_version = (
            validate_canada_app_version(canada_app_version)
            if canada_app_version is not None
            else None
        )
        if (
            self._region == KumoRegion.CANADA
            and self._canada_app_version == CanadaAppVersion.V2_2_0
            and _has_raw_device_token(device_token)
        ):
            raise ValueError(
                "device_token cannot be used with Canadian appVersion 2.2.0"
            )
        self._last_canada_error: CanadaLoginError | None = None
        self._last_canada_status_code: int | None = None
        self._units = {}
        self._kumo_dict = kumo_dict
        self._need_fetch = kumo_dict is None
        if kumo_dict:
            self._load_from_cache()

    @property
    def last_canada_error(self) -> CanadaLoginError | None:
        """Return categorized Canadian login failure reason from the last setup attempt."""
        return self._last_canada_error

    @property
    def last_canada_status_code(self) -> int | None:
        """Return HTTP status code from the last Canadian login attempt, if any."""
        return self._last_canada_status_code

    def _load_from_cache(self):
        """Populate _units from existing _kumo_dict."""
        cached_units = self._extract_cached_units()
        self._units = {}
        for serial, unit_data in cached_units.items():
            if unit_data.get("password") and unit_data.get("cryptoSerial"):
                self._units[serial] = self._parse_unit(unit_data)
        _LOGGER.info("Initialized with %d units from cache", len(self._units))

    @staticmethod
    def Factory(
        username=None,
        password=None,
        kumo_dict=None,
        region: KumoRegion | str = KumoRegion.US,
        device_token: str | None = None,
        canada_app_version: CanadaAppVersion | str | None = None,
    ):
        """Factory that prompts for credentials if not given."""
        resolved_region = _validate_region(region)
        resolved_app_version = (
            validate_canada_app_version(canada_app_version)
            if canada_app_version is not None
            else None
        )
        if kumo_dict is None:
            if username is None:
                username = input("Kumo Cloud username: ")
            if password is None:
                password = getpass()
            if (
                resolved_region == KumoRegion.CANADA
                and resolved_app_version == CanadaAppVersion.V2_28_5
                and device_token is None
            ):
                device_token = (
                    getpass("Kumo Cloud device token (Canada, optional): ") or None
                )

        return KumoCloudAccount(
            username,
            password,
            kumo_dict,
            region=resolved_region,
            device_token=device_token,
            canada_app_version=resolved_app_version,
        )

    @staticmethod
    def _is_valid_local_credential(unit: dict) -> bool:
        """Return True if unit has decodable base64 password and >=9-byte hex cryptoSerial."""
        password = unit.get("password")
        crypto_serial = unit.get("cryptoSerial")
        if (
            not isinstance(password, str)
            or not isinstance(crypto_serial, str)
            or not password
            or not crypto_serial
        ):
            return False
        try:
            base64.b64decode(password, validate=True)
            crypto_bytes = bytearray.fromhex(crypto_serial)
        except (binascii.Error, ValueError):
            return False
        return len(crypto_bytes) >= 9

    @staticmethod
    def _parse_unit(raw_unit):
        """Parse needed fields from raw json and return dict representing
        a unit
        """
        fields = {
            "serial",
            "label",
            "address",
            "password",
            "cryptoSerial",
            "mac",
            "unitType",
            "reachable",
        }
        # Not all fields are always present; e.g. 'address'
        common_fields = fields & raw_unit.keys()
        return {field: raw_unit[field] for field in common_fields}

    def _fetch_if_needed(self):
        """Fetch configuration from server if not already done."""
        if self._need_fetch:
            self.try_setup()

    def try_setup(self, candidate_ips=None, prefer_cache=False):
        """Set up the account via the configured regional cloud API and preserve cache.

        Args:
            candidate_ips: Optional dict of {mac_address: ip_address} from
                          DHCP discovery. Used to discover device IPs.
            prefer_cache: If True, skip Cloud fetch when all cached units have
                          valid decodable local credentials.
        """
        # 1. Extract Cache
        cached_units = self._extract_cached_units()
        cache_is_valid = bool(cached_units) and all(
            self._is_valid_local_credential(u) for u in cached_units.values()
        )

        # 2. Cloud Fetch
        cloud_devices = {}
        cloud_error = None
        self._last_canada_error = None
        self._last_canada_status_code = None
        if not (prefer_cache and cache_is_valid) and self._username and self._password:
            if self._region == KumoRegion.US:
                cloud_client = KumoCloudV3(self._username, self._password)
            elif self._region == KumoRegion.CANADA:
                cloud_client = KumoCloudCanadaV2(
                    self._username,
                    self._password,
                    device_token=self._device_token,
                    app_version=self._canada_app_version,
                )
            else:
                raise ValueError(f"Unsupported Kumo region {self._region!r}")

            try:
                cloud_devices = cloud_client.get_all_device_credentials()
            except Exception as ex:
                cloud_error = str(ex)
                _LOGGER.warning(
                    "%s cloud fetch failed: %s",
                    str(self._region).upper(),
                    cloud_error,
                )
            if self._region == KumoRegion.CANADA:
                self._last_canada_error = getattr(cloud_client, "last_error", None)
                self._last_canada_status_code = getattr(
                    cloud_client, "last_status_code", None
                )

        # 3. Handle Cloud Failure / Merge
        # If Cloud failed entirely or returned nothing, fall back to Cache
        if not cloud_devices and cached_units:
            _LOGGER.info("Using %d cached units as primary source", len(cached_units))
            source_devices = cached_units
        else:
            source_devices = cloud_devices
            # Supplement Cloud with Cache if Cloud is incomplete
            for serial, cached_dev in cached_units.items():
                if serial not in source_devices:
                    _LOGGER.info(
                        "Preserving unit %s from cache (missing in Cloud)", serial
                    )
                    source_devices[serial] = cached_dev
                else:
                    cloud_dev = source_devices[serial]
                    for field in ("password", "cryptoSerial", "address", "mac"):
                        if not cloud_dev.get(field) and cached_dev.get(field):
                            cloud_dev[field] = cached_dev[field]

        if not source_devices:
            _LOGGER.warning("No devices found in Cloud or Cache")
            return False

        # 4. Address Resolution & Validation
        final_units = {}
        for serial, dev in source_devices.items():
            unit = {
                "serial": serial,
                "label": dev.get("label", ""),
                "password": dev.get("password", ""),
                "cryptoSerial": dev.get("cryptoSerial", ""),
                "mac": dev.get("mac", ""),
                "unitType": dev.get("unitType", "ductless"),
                "address": dev.get("address", ""),
            }

            # Check reachability if we have an address
            reachable = False
            if unit["address"]:
                try:
                    # The local API expects:
                    # password: bytes (base64 decoded)
                    # crypto_serial: bytearray (hex decoded)
                    creds = {
                        "password": base64.b64decode(unit["password"]),
                        "crypto_serial": bytearray.fromhex(unit["cryptoSerial"]),
                    }
                    if probe_ip(unit["address"], creds, timeout=2.0):
                        reachable = True
                    else:
                        _LOGGER.info(
                            "Unit %s unreachable at %s; will attempt discovery",
                            serial,
                            unit["address"],
                        )
                except Exception as ex:
                    _LOGGER.info("Skipping reachability check for %s: %s", serial, ex)

            unit["reachable"] = reachable
            final_units[serial] = unit

        # 5. Discovery for unaddressed/unreachable units
        to_discover = {s: u for s, u in final_units.items() if not u["reachable"]}
        if to_discover and candidate_ips:
            _LOGGER.info(
                "Probing %d candidate IPs for %d missing/unreachable units",
                len(candidate_ips),
                len(to_discover),
            )
            ips_to_probe = list(candidate_ips.values())
            ip_to_mac = {ip: mac for mac, ip in candidate_ips.items()}
            matched = probe_candidate_ips(to_discover, ips_to_probe)
            for serial, ip in matched.items():
                final_units[serial]["address"] = ip
                final_units[serial]["reachable"] = True
                if not final_units[serial].get("mac"):
                    final_units[serial]["mac"] = ip_to_mac.get(ip, "")
                _LOGGER.info(
                    "Discovered %s -> %s (mac=%s)",
                    serial,
                    ip,
                    final_units[serial]["mac"],
                )

        # 6. Finalize & Preservation
        # Build _units map (only those with credentials)
        self._units = {}
        for serial, unit_data in final_units.items():
            if unit_data.get("password") and unit_data.get("cryptoSerial"):
                # We keep the unit in _units even if address is missing,
                # though PyKumo will fail to connect. This preserves HA entities.
                self._units[serial] = self._parse_unit(unit_data)

        # Update kumo_dict for future caching
        # We wrap it in the expected v2-like structure for HA compatibility
        zone_table = {s: u for s, u in final_units.items()}
        self._kumo_dict = [
            {},  # account info placeholder
            {},  # preferences placeholder
            {"children": [{"zoneTable": zone_table}]},
        ]
        self._need_fetch = False
        _LOGGER.info("Setup complete: %d units configured", len(self._units))
        return len(self._units) > 0

    def try_setup_v3_only(self, candidate_ips=None):
        """Deprecated: Use try_setup instead."""
        return self.try_setup(candidate_ips)

    def _extract_cached_units(self) -> dict:
        """Extract units from current kumo_dict, requiring only identity credentials."""
        units = {}
        if not self._kumo_dict:
            return units

        required = ["serial", "password", "cryptoSerial"]
        optional = ["label", "address", "mac", "unitType", "reachable"]

        try:
            for child in self._kumo_dict[2]["children"]:
                for raw_unit in child["zoneTable"].values():
                    saved_unit = {}
                    # Always copy required fields
                    for field in required:
                        if raw_unit.get(field):
                            saved_unit[field] = raw_unit[field]

                    # Only copy optional if present, no need for truthy check
                    for field in optional:
                        saved_unit[field] = raw_unit.get(field, "")

                    if all(field in saved_unit for field in required):
                        serial = saved_unit["serial"]
                        units[serial] = saved_unit

                # Same logic for grandchildren if they exist
                for grandchild in child.get("children", []):
                    for raw_unit in grandchild["zoneTable"].values():
                        saved_unit = {}
                        for field in required:
                            if raw_unit.get(field):
                                saved_unit[field] = raw_unit[field]
                        for field in optional:
                            saved_unit[field] = raw_unit.get(field, "")
                        if all(field in saved_unit for field in required):
                            serial = saved_unit["serial"]
                            units[serial] = saved_unit
        except (KeyError, IndexError, TypeError):
            pass

        if units:
            _LOGGER.info("Preserved %d cached units", len(units))
        return units

    def get_raw_json(self):
        """Return raw dict retrieved from KumoCloud"""
        return self._kumo_dict

    def get_zone_table(self) -> dict:
        """Return cached zone table mapping serial -> unit dict."""
        try:
            return self._kumo_dict[2]["children"][0]["zoneTable"]
        except (TypeError, KeyError, IndexError):
            return {}

    def get_unreachable_units(self) -> dict:
        """Return dict of units (serial -> dict) that were unreachable during setup."""
        return {
            serial: unit
            for serial, unit in self.get_zone_table().items()
            if not unit.get("reachable")
        }

    def set_unit_address(self, serial: str, address: str) -> bool:
        """Update the IP address and mark reachable for a unit."""
        table = self.get_zone_table()
        if serial in table:
            table[serial]["address"] = address
            table[serial]["reachable"] = True
            if serial in self._units:
                self._units[serial]["address"] = address
                self._units[serial]["reachable"] = True
            return True
        return False

    def rediscover_unreachable_units(self, candidate_ips: list[str]) -> dict[str, str]:
        """Probe candidate IPs for currently unreachable units.

        Updates internal unit address and zone table for any matched units.
        Returns dict of {serial: new_ip} for any moved units.
        """
        unreachable = self.get_unreachable_units()
        if not unreachable or not candidate_ips:
            return {}

        table = self.get_zone_table()
        in_use = {u.get("address") for u in table.values() if u.get("reachable")}
        ips = [ip for ip in candidate_ips if ip and ip not in in_use]
        if not ips:
            return {}

        matched = probe_candidate_ips(unreachable, ips)
        moved = {}
        for serial, ip in matched.items():
            if ip != unreachable[serial].get("address"):
                self.set_unit_address(serial, ip)
                moved[serial] = ip

        return moved

    def get_all_units(self):
        """Return list of all unit serial numbers"""
        self._fetch_if_needed()

        return self._units.keys()

    def get_indoor_units(self):
        """Return list of indoor unit serial numbers"""

        return list(filter(lambda x: self.is_indoor_unit(x), self.get_all_units()))

    def get_kumo_stations(self):
        """Return list of kumo station serial numbers"""

        return list(filter(lambda x: self.is_headless_unit(x), self.get_all_units()))

    def get_name(self, unit):
        """Return name of given unit"""
        self._fetch_if_needed()

        try:
            return self._units[unit]["label"]

        except KeyError:
            pass

        return None

    def is_indoor_unit(self, unit):
        """Return whether unit is an indoor unit"""
        self._fetch_if_needed()

        unit_type = self.get_unit_type(unit)
        if unit_type == "headless":
            return False
        return True

    def is_headless_unit(self, unit):
        """Return whether unit is a headless unit (KumoStation)"""
        self._fetch_if_needed()

        unit_type = self.get_unit_type(unit)
        if unit_type == "headless":
            return True
        return False

    def get_unit_type(self, unit):
        """Return unit type of given unit"""
        self._fetch_if_needed()

        try:
            return self._units[unit]["unitType"]

        except KeyError:
            pass

        return None

    def get_address(self, unit):
        """Return IP address of named unit"""
        self._fetch_if_needed()

        try:
            return self._units[unit]["address"]

        except KeyError:
            pass

        return None

    def get_mac(self, unit):
        """Return mac address of named unit"""
        self._fetch_if_needed()

        try:
            return self._units[unit]["mac"]

        except KeyError:
            pass

        return None

    def get_credentials(self, unit):
        """Return dict of credentials required to talk to unit"""
        self._fetch_if_needed()

        try:
            credentials = {
                "password": self._units[unit]["password"],
                "crypto_serial": self._units[unit]["cryptoSerial"],
            }
            return credentials

        except KeyError:
            pass

        return None

    def make_pykumos(
        self,
        timeouts=None,
        init_update_status=True,
        use_schedule=False,
        min_request_interval=None,
    ):
        """Return a dict mapping names of all indoor units to newly-created
        `PyKumoBase` objects

        min_request_interval: minimum seconds between requests to each
        adapter; None uses UNIT_MIN_REQUEST_INTERVAL_SECONDS, 0 disables.
        """
        kumos = {}
        for unitSerial in list(self.get_all_units()):
            name = self.get_name(unitSerial)
            if name in kumos:
                # I'm not sure if it's possible to have the same name repeated,
                # but just in case...
                m = re.match(r"(.*) \(([0-9]*)\)", name)
                if m:
                    name = m.group(1) + " ({})".format(int(m.group(2)) + 1)
                else:
                    kumos[name + " (1)"] = kumos.pop(name)
                    name = name + " (2)"
                # results in a name like "A/C unit (2)"
            unitType = self.get_unit_type(unitSerial)

            kumo_class = KUMO_UNIT_TYPE_TO_CLASS.get(unitType, PyKumo)
            kumos[name] = kumo_class(
                name=name,
                addr=self.get_address(unitSerial),
                cfg_json=self.get_credentials(unitSerial),
                timeouts=timeouts,
                serial=unitSerial,
                use_schedule=use_schedule,
                min_request_interval=min_request_interval,
            )

        if init_update_status:
            for pk in kumos.values():
                pk.update_status()

        return kumos
