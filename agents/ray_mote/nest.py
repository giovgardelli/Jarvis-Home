"""
nest.py — Google Nest thermostats through the Smart Device Management (SDM) API.

One Google Device Access project (NEST_PROJECT_ID) and a refresh token from
get_token.py. The API works in Celsius; everything outside this file is
Fahrenheit. Docs: developers.google.com/nest/device-access
"""
import os
import re
import time
from datetime import datetime

import requests

API = "https://smartdevicemanagement.googleapis.com/v1"
TOKEN_URL = "https://oauth2.googleapis.com/token"
TRAIT = "sdm.devices.traits."
COMMAND = "sdm.devices.commands."
CACHE_SECONDS = 30     # status questions within this window reuse the last read
FAN_SETTLES_SECONDS = 30       # Nest can take a moment to report a change to the fan

_access_token = None
_token_expiry = 0
_devices = None
_devices_at = 0
_fan_told = {}         # device name -> (when it was told, until when the fan runs)


class NestError(Exception):
    """A Nest call failed; str(e) is safe to say out loud."""


class WrongMode(NestError):
    """Nest won't do that in the mode the thermostat is in (the fan, while it's off)."""


def f_to_c(f):
    return (f - 32) * 5 / 9


def c_to_f(c):
    return c * 9 / 5 + 32 if c is not None else None


def _env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise NestError(f"Ray Mote isn't set up yet ({name} is missing).")
    return value


def _token():
    global _access_token, _token_expiry
    if _access_token and time.time() < _token_expiry - 60:
        return _access_token
    try:
        resp = requests.post(TOKEN_URL, data={
            "client_id": _env("NEST_CLIENT_ID"),
            "client_secret": _env("NEST_CLIENT_SECRET"),
            "refresh_token": _env("NEST_REFRESH_TOKEN"),
            "grant_type": "refresh_token",
        }, timeout=10)
        resp.raise_for_status()
    except requests.exceptions.RequestException as e:
        print(f"[Nest] Token refresh failed: {e}", flush=True)
        raise NestError("I couldn't sign in to Nest. The access may need renewing.")
    data = resp.json()
    _access_token = data["access_token"]
    _token_expiry = time.time() + data.get("expires_in", 3600)
    return _access_token


def _call(method, path, body=None):
    try:
        resp = requests.request(method, f"{API}/{path}", json=body, timeout=15,
                                headers={"Authorization": f"Bearer {_token()}"})
    except requests.exceptions.RequestException as e:
        print(f"[Nest] {method} {path} failed: {e}", flush=True)
        raise NestError("I couldn't reach Nest right now.")
    if resp.status_code >= 400:
        print(f"[Nest] {method} {path} → {resp.status_code}: {resp.text[:300]}", flush=True)
        if resp.status_code == 429:
            raise NestError("Nest says too many changes at once. Give it a minute.")
        if "current thermostat mode" in resp.text:
            raise WrongMode("Nest doesn't allow that in the thermostat's current mode.")
        raise NestError("I couldn't read the thermostats right now." if method == "GET"
                        else "Nest didn't accept that change.")
    return resp.json() if resp.text else {}


def _when(timestamp):
    """Unix time of Nest's "2026-12-23T03:22:54.123Z", or None."""
    try:
        return datetime.fromisoformat(re.sub(r"\.\d+", "", timestamp).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):     # none, or not a time: the thermostat still works
        return None


def _fan(name, trait):
    """(timer, until) of the fan. timer: "ON", "OFF", or None when there's no fan
    Nest can run. Off says nothing about a fan that runs with the heat, or on a
    schedule set in the app. Just after a change it's what Nest was told."""
    told, until = _fan_told.get(name, (0, 0))
    if time.time() - told < FAN_SETTLES_SECONDS:
        return ("ON", until) if until > time.time() else ("OFF", None)
    return trait.get("timerMode"), _when(trait.get("timerTimeout"))


def _parse(device):
    traits = device.get("traits", {})

    def t(name):
        return traits.get(TRAIT + name, {})

    rooms = [r.get("displayName") for r in device.get("parentRelations", []) if r.get("displayName")]
    eco = t("ThermostatEco")
    setpoint = t("ThermostatTemperatureSetpoint")
    fan, fan_until = _fan(device["name"], t("Fan"))
    return {
        "name": device["name"],
        "label": t("Info").get("customName") or (rooms[0] if rooms else "Thermostat"),
        "room": rooms[0] if rooms else "",
        "online": t("Connectivity").get("status", "ONLINE") == "ONLINE",
        "mode": t("ThermostatMode").get("mode", "OFF"),
        "modes": t("ThermostatMode").get("availableModes", []),
        "eco": eco.get("mode") == "MANUAL_ECO",
        "hvac": t("ThermostatHvac").get("status", "OFF"),
        "ambient_f": c_to_f(t("Temperature").get("ambientTemperatureCelsius")),
        "heat_f": c_to_f(setpoint.get("heatCelsius")),
        "cool_f": c_to_f(setpoint.get("coolCelsius")),
        "fan": fan,
        "fan_until": fan_until,
    }


def thermostats(fresh=False):
    """Every thermostat on the account, parsed (Fahrenheit)."""
    global _devices, _devices_at
    if fresh or _devices is None or time.time() - _devices_at > CACHE_SECONDS:
        data = _call("GET", f"enterprises/{_env('NEST_PROJECT_ID')}/devices")
        _devices = [_parse(d) for d in data.get("devices", [])
                    if d.get("type") == "sdm.devices.types.THERMOSTAT"]
        _devices_at = time.time()
    return _devices


def _command(device, command, params):
    global _devices
    _call("POST", f"{device['name']}:executeCommand", {"command": COMMAND + command, "params": params})
    _devices = None   # next read shows the change


def set_mode(device, mode):
    """HEAT, COOL, HEATCOOL or OFF."""
    _command(device, "ThermostatMode.SetMode", {"mode": mode})


def set_eco(device, on):
    _command(device, "ThermostatEco.SetMode", {"mode": "MANUAL_ECO" if on else "OFF"})


def set_heat(device, f):
    _command(device, "ThermostatTemperatureSetpoint.SetHeat", {"heatCelsius": round(f_to_c(f), 2)})


def set_cool(device, f):
    _command(device, "ThermostatTemperatureSetpoint.SetCool", {"coolCelsius": round(f_to_c(f), 2)})


def set_range(device, heat_f, cool_f):
    _command(device, "ThermostatTemperatureSetpoint.SetRange",
             {"heatCelsius": round(f_to_c(heat_f), 2), "coolCelsius": round(f_to_c(cool_f), 2)})


def set_fan(device, seconds):
    """Run the fan this long (12 hours at most); 0 turns it off."""
    _command(device, "Fan.SetTimer", {"timerMode": "ON", "duration": f"{int(seconds)}s"} if seconds
             else {"timerMode": "OFF"})
    _fan_told[device["name"]] = (time.time(), time.time() + seconds)
