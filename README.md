# pykumo
Python library to interact with Mitsubishi Kumo Cloud devices via their local API.

The hard work of generating the security token was done by https://github.com/sushilks/kumojs, and that part of pykumo is based heavily on sushilks's code, translated to Python by me. pykumo has no dependency on kumojs.

## Current Status
Mitsubishi has once again made changes that prevent us from retrieving local-control credentials from the cloud service (Comfort) in the US (see [#78](https://github.com/dlarrick/pykumo/issues/78) and [#233](https://github.com/dlarrick/hass-kumo/issues/233) / [#230](https://github.com/dlarrick/hass-kumo/issues/230)).

As of `pykumo` **1.1.0**, experimental/community-maintained support for **Canadian** accounts (`KumoRegion.CANADA`) targets Mitsubishi Electric Sales Canada's `/login/v2` endpoint (`mesca-prod.kumocloud.com`). By default it uses `appVersion` `2.2.0` **without** requiring a `deviceToken`; `appVersion` `2.28.5` (with or without an app-captured `deviceToken`) is also supported. See [Canadian Accounts](#canadian-accounts-community-supported--best-effort) below.

What does this mean for you?
* **Existing US users:** If it's working for you, **don't change anything** (especially not network-related) and **safeguard your cached credentials** (`kumo_cache.json` / `.storage/kumo.cache`).
* **New US users (or newly added units):** You are out of luck for retrieving new local credentials from the US Comfort cloud. I recommend the [esp32 route](https://github.com/dlarrick/hass-kumo/issues/190) if you have the technical skills.
* **Canadian users:** Initial local-credential retrieval works via `KumoRegion.CANADA` (try the default `2.2.0` mode without a `deviceToken` first; `2.28.5` with an optional mobile `deviceToken` is available as a fallback). Back up your saved cache immediately once it works!
* If you are a new user and are OK with a cloud-based integration, consider [ha_kumo_ws](https://github.com/EnumC/ha_kumo_ws).

## Canadian Accounts (Community-Supported / Best-Effort)

> [!WARNING]
> **Read before relying on this:** The maintainer of `pykumo` is in the United States, does **not** have a Canadian Mitsubishi account or access to `mesca-prod.kumocloud.com`, and **cannot test, reproduce, or fix** Canadian cloud login issues. Canadian support is strictly community-maintained on a best-effort basis (see [#62](https://github.com/dlarrick/pykumo/issues/62) and [hass-kumo#232](https://github.com/dlarrick/hass-kumo/issues/232)). **If Mitsubishi Canada changes its API or this stops working for you, you get to keep both broken pieces — pull requests are welcome!**

### How Canadian credential retrieval works
Canadian Mitsubishi accounts authenticate against `https://mesca-prod.kumocloud.com/login/v2` rather than the US V3 Comfort backend. `/login/v2` returns each unit's local-control `password` and `cryptoSerial` directly in its response.

`pykumo` supports three Canadian login configurations via `CanadaAppVersion`:
1. **`CanadaAppVersion.V2_2_0` (default when `device_token` is omitted):** Sends `appVersion: "2.2.0"` with `Content-Type: application/json` and omits `deviceToken`. Try this first — no proxy capture required.
2. **`CanadaAppVersion.V2_28_5` without `device_token`:** Sends `appVersion: "2.28.5"` with mobile-app headers (`Content-Type: text/plain`, `Origin: file://`) and omits `deviceToken`.
3. **`CanadaAppVersion.V2_28_5` with `device_token`:** Same as #2, plus an app-captured `deviceToken`.

Once local credentials are retrieved and cached, **all ongoing control and polling happen 100% locally over your LAN** — the Canadian cloud server is not needed again unless you lose your cache or add new indoor units.

### Obtaining your `deviceToken` (only if `2.2.0` fails)
1. Install the **Mitsubishi Comfort / Kumo Cloud** app on a phone and sign in to your Canadian account.
2. Intercept the app's HTTPS login traffic using a local proxy (such as `mitmproxy`).
3. Locate the `POST https://mesca-prod.kumocloud.com/login/v2` request body and copy the `deviceToken` value (`pykumo` accepts the bare token value or a `deviceToken:<value>` snippet).

> [!CAUTION]
> **Never post raw HAR files, proxy captures, or `deviceToken` values in GitHub issues or pull requests.** They contain your account password, `deviceToken`, session tokens, adapter `password`s, `cryptoSerial` values, and MAC/IP addresses. Always redact those fields before sharing logs.

### Using Canadian mode in Python
```python
import pykumo

# Default: appVersion 2.2.0 without a deviceToken
account = pykumo.KumoCloudAccount(
    username="your@email.ca",
    password="your-password",
    region=pykumo.KumoRegion.CANADA,
)
# If your account requires 2.28.5 (optionally with a captured deviceToken):
# account = pykumo.KumoCloudAccount(
#     username="your@email.ca",
#     password="your-password",
#     region=pykumo.KumoRegion.CANADA,
#     canada_app_version=pykumo.CanadaAppVersion.V2_28_5,
#     device_token="your-captured-device-token",  # optional
# )
# If any unit's IP is missing or changed, pass candidate_ips={"aa:bb:...": "192.168.1.50"}
account.try_setup()
# Save account.get_raw_json() immediately so future runs work 100% locally!
```

Once saved, pass `kumo_dict=<saved_json>` and call `account.try_setup(prefer_cache=True)` so the cloud server is never contacted again. **Safeguard your saved cache** — Mitsubishi Canada may eventually migrate to V3 just like the US did.

## Kumo System Components

### Outdoor Unit
The outdoor unit houses the compressor and the outdoor coil. Each indoor unit connects to its outdoor unit via a pair of refrigerant lines and an electric power supply and communication cable. (Collectively this connection is called a lineset.) Kumo Cloud does not appear to be able to communicate directly with an outdoor unit.

### Indoor Unit
Indoor units, also called air handlers, are in the conditioned space, and contain the indoor fan and heat exchanger coil, providing either cooling or heating. An indoor unit can be connected to some or all of the following:

* WiFi adapter (e.g. PAC-USWHS002-WF-2) (via CN105 connector)
* Wall-mounted controller MHK2 (via CN105 connector)
* Wireless remote sensor (via Bluetooth to the WiFi adapter)

An indoor unit with a WiFi adapter has its own IP address on your local network.

Pykumo communicates with an indoor unit via its WiFi adapter, using an API exposed by the adapter.

### MHK2
The MHK2 wall-mounted controller, if present, acts like a traditional thermostat for a single indoor unit, while also providing other controls. It also contains its own temperature and humidity sensors.

### Kumo Station
Kumo Station allows controlling traditional HVAC equipment via the Kumo Cloud app, managing switchover between Kumo and external equipment. It also provides an outdoor temperature sensor. A Kumo Station has its own IP address.

## Troubleshooting
### WiFi
The most common cause of flaky behavior is weak WiFi signal at the indoor unit. Try measuring WiFi strength (2.4 GHz only) with a phone app. Also try repositioning the Mitsubishi WiFi adapter within the unit, positioning it close to the plastic exterior rather than metal interior components. Users have also reported that isolating the indoor units to their own subnet and WiFi SSID can improve behavior.

### API errors
In early 2023 Mitsubishi appears to have made some change that makes the WiFi adapter less reliable. My educated guess is that it has a memory leak. See [Issue 105](https://github.com/dlarrick/hass-kumo/issues/105) in the hass-kumo repository for discussion.

As of mid 2024, pykumo will issue a `reboot` command to the indoor unit's WiFi adapter (at most once every 30 minutes) if `serializer_error` or `__no_memory` errors occur when performing operations.

## Interactive Use
It's possible to use pykumo in an interactive shell to do debugging, investigation of possible new features, and so on.

I recommend doing this work in a `virtualenv`. If you're not familiar with these, search the web for "python virtualenv" for details specific to your preferred operating system.

### Start an Interactive Python Shell
```
pip3 install pykumo
python3
```
### Set Up KumoCloudAccount
Inside the Python shell:
```
import pykumo
account = pykumo.KumoCloudAccount.Factory(username="your@email.com", password="your-password")
```
Alternatively, you can call it without arguments to be prompted:
```
account = pykumo.KumoCloudAccount.Factory()
```
If you have a cached configuration, you can provide it directly:
```
account = pykumo.KumoCloudAccount.Factory(kumo_dict=my_cached_dict)
```
This will set up the account using the configured regional KumoCloud API (US Comfort V3 by default, or Canada `/login/v2` when `region=pykumo.KumoRegion.CANADA` is specified) for credential retrieval and local IP discovery.

```
account.get_indoor_units()
```
If successful, `get_indoor_units` prints a list of your indoor units' serial numbers.

### Get Indoor Units
```
kumos = account.make_pykumos()
unit = kumos['<indoor unit name>']
unit.update_status()
```
The indoor unit name is the human-readable name. If successful, `update_status` prints `True`. You can then make various API calls on the `unit` object.

### Get Raw Information from Indoor Unit
You can print the internal state of the indoor unit object, which includes the JSON information fetched from the unit itself. This is a good place to look when requesting support for additional pykumo features.
```
import pprint
pp = pprint.PrettyPrinter()
pp.pprint(unit.__dict__)
```

### Reboot a unit's WiFi adapter
If an indoor unit is reachable but returns error responses to legitimate commands, a reboot may help.

```
unit.do_reboot()
```

### Use an external temperature sensor
The WiFi adapter can source its room temperature reading from the API instead of a physical thermistor. This lets you use an external sensor of your choice as the unit's temperature input.

```
unit.set_temp_source('api')
unit.set_injected_room_temp(18.5)
```

To restore the unit's own return-air sensor:
```
unit.set_temp_source('returnair')
```

Writes are applied asynchronously, so the response may have a stale value if queried immediately. Re-send the temperature periodically (roughly every 20 seconds) to keep it fresh. activeThermistor reports which temp source is currently in effect. If an updated temperature is not supplied for a while, the device automatically falls back to using the internal thermistor.


Note that the temperature source setting persists across adapter reboots, so be sure to restore it when you're done.

### Query or Command an Indoor Unit Directly
Indoor units speak a simple protocol of nested JSON. I'm not documenting the protocol here (though documentation patches would be welcome!), but if you look through the `pykumo.py` code for calls to `self._request` you can see the queries and commands that are already enabled. For example:
```
query = '{"c":{"indoorUnit":{"status":{}}}}'.encode('utf-8')
unit._request(query)
```
This prints the primary record, the `status` object. Most of the valid queries and commands were discovered by snooping the traffic between the Kumo Cloud app and the indoor unit. A few were determined by experimentation. It's possible that additional values and controls are available beyond those already discovered, especially on indoor units newer than those owned by this author. I welcome details on these via pull requests or issues on this repo.

Note on CN105 passthrough (`indoorUnit.settings.rawITPFrame`): although the adapter exposes a `rawITPFrame` field (`{"frame", "len", "id"}`), testing has shown that writing CN105 read (`0x42`) frames (such as `0x42`/`0x06` for operating state and compressor frequency or `0x42`/`0x02` for settings) does not return a `0x62` response (`frame` remains `""` and `id` remains `-1`). It does not appear to act as a general CN105 read passthrough, so true operating state and compressor frequency are not available via the WiFi adapter's local API.

## Development

Pull requests are welcome for new features or bug fixes. The primary maintainer's day job may make response times somewhat slow.

Pre-commit is configured on this repo. To make development easier, run `pre-commit install`. Pre-commit and unit tests will run on pull requests. For PRs from forked repos, this will happen after maintainer approval.
