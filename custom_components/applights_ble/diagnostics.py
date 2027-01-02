"""Diagnostics, with the password redacted."""

from typing import Any

from homeassistant.components import bluetooth
from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ADDRESS, CONF_PASSWORD
from homeassistant.core import HomeAssistant

from . import AppLightsConfigEntry

TO_REDACT = {CONF_PASSWORD}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: AppLightsConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for one controller."""
    data = {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "options": dict(entry.options),
        "state": entry.state.value,
        "reason": entry.reason,
        "reachability": bluetooth.async_address_reachability_diagnostics(
            hass, entry.data[CONF_ADDRESS].upper(), bluetooth.BluetoothReachabilityIntent.CONNECTION
        ),
    }
    if entry.state is not ConfigEntryState.LOADED:
        # A silent controller at startup: no device yet, but this is when the download helps most.
        return data

    device = entry.runtime_data
    status = device.status
    stats = device.stats
    return data | {
        "bluetooth_name": device.name,
        "product": device.product.model,
        "product_tested": device.product.tested,
        "firmware": device.firmware,
        "plain_mode": device.plain,
        "advertising": device.advertising,
        "reachable": device.reachable,
        "rssi": device.rssi,
        "connection_ok": device.connection_ok,
        "resend": device.resend,
        "keep_connected": device.keep_connected,
        "connected": device.connected,
        "recovery": {
            "scheduled": device.recovery_scheduled,
            "next_delay": device.next_recovery_delay,
            "pending_command": device.pending.label if device.pending else None,
            "pending_since": device.pending.when.isoformat() if device.pending else None,
        },
        "failures_24h": {
            "failed": stats.failures,
            "retried": stats.retried,
            "recovered": stats.recovered,
            "last_failure": stats.last_failure.isoformat() if stats.last_failure else None,
            "last_recovery": stats.last_recovery.isoformat() if stats.last_recovery else None,
        },
        "last_command": {
            "result": status.result,
            "command": status.command,
            "error": status.error,
            "when": status.when.isoformat() if status.when else None,
        },
    }
