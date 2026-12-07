"""Diagnostics, with the password redacted."""

from typing import Any

from homeassistant.components import bluetooth
from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant

from . import AppLightsConfigEntry

TO_REDACT = {CONF_PASSWORD}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: AppLightsConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for one controller."""
    device = entry.runtime_data
    status = device.status
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "bluetooth_name": device.name,
        "product": device.product.model,
        "product_tested": device.product.tested,
        "plain_mode": device.plain,
        "advertising": device.advertising,
        "reachable": device.reachable,
        "rssi": device.rssi,
        "connection_ok": device.connection_ok,
        "recovery": {
            "scheduled": device.recovery_scheduled,
            "next_delay": device.next_recovery_delay,
            "pending_command": device.pending.label if device.pending else None,
            "pending_since": device.pending.when.isoformat() if device.pending else None,
        },
        "reachability": bluetooth.async_address_reachability_diagnostics(
            hass, device.address, bluetooth.BluetoothReachabilityIntent.CONNECTION
        ),
        "last_command": {
            "result": status.result,
            "command": status.command,
            "error": status.error,
            "when": status.when.isoformat() if status.when else None,
        },
    }
