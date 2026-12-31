"""Module to interact with Mitsubishi KumoCloud devices via their local API."""

from .const import CanadaAppVersion, CanadaLoginError, KumoRegion
from .py_kumo_cloud_account import KumoCloudAccount
from .py_kumo_cloud_account_canada import KumoCloudCanadaV2
from .py_kumo_cloud_account_v3 import KumoCloudV3
from .py_kumo_discovery import probe_candidate_ips
from .py_kumo import PyKumo
from .py_kumo_base import PyKumoBase
from .py_kumo_station import PyKumoStation

__version__ = "1.1.0"
name = "pykumo"

__all__ = [
    "CanadaAppVersion",
    "CanadaLoginError",
    "KumoCloudAccount",
    "KumoCloudCanadaV2",
    "KumoCloudV3",
    "KumoRegion",
    "probe_candidate_ips",
    "PyKumo",
    "PyKumoBase",
    "PyKumoStation",
]
