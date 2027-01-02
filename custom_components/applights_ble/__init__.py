"""AppLights Bluetooth: local control of Gemmy AppLights holiday lights."""

from datetime import datetime, timedelta

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, CONF_NAME, CONF_PASSWORD, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.event import async_track_time_interval

from .const import CONF_KEEP_CONNECTED, CONF_RESEND, DOMAIN, REFRESH_INTERVAL
from .device import AppLightsDevice, async_close_stale_links

PLATFORMS = [Platform.BINARY_SENSOR, Platform.LIGHT, Platform.NUMBER, Platform.SENSOR]

type AppLightsConfigEntry = ConfigEntry[AppLightsDevice]


async def async_setup_entry(hass: HomeAssistant, entry: AppLightsConfigEntry) -> bool:
    """Set up one AppLights controller."""
    address: str = entry.data[CONF_ADDRESS]
    if not bluetooth.async_ble_device_from_address(hass, address.upper(), connectable=True):
        # A controller still connected to the adapter (for example by a session that ended with
        # Home Assistant) does not advertise; closing that link lets it advertise again.
        await async_close_stale_links(address.upper())
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="device_not_found",
            translation_placeholders={"address": address},
        )

    name = entry.data.get(CONF_NAME)
    if name is None and (info := bluetooth.async_last_service_info(hass, address.upper(), connectable=True)):
        name = info.name
    device = AppLightsDevice(
        hass,
        address,
        entry.data[CONF_PASSWORD],
        name,
        resend=entry.options.get(CONF_RESEND, False),
        keep_connected=entry.options.get(CONF_KEEP_CONNECTED, False),
    )
    device.on_password_rejected = lambda: entry.async_start_reauth(hass)
    entry.runtime_data = device

    @callback
    def _async_advertisement(
        _info: bluetooth.BluetoothServiceInfoBleak, _change: bluetooth.BluetoothChange
    ) -> None:
        device.async_handle_advertisement()

    @callback
    def _async_unavailable(_info: bluetooth.BluetoothServiceInfoBleak) -> None:
        device.async_handle_unavailable()

    @callback
    def _async_tick(_now: datetime) -> None:
        device.async_refresh()

    async def _async_stop(_event: Event) -> None:
        await device.async_shutdown()

    entry.async_on_unload(
        bluetooth.async_register_callback(
            hass,
            _async_advertisement,
            bluetooth.BluetoothCallbackMatcher(address=device.address, connectable=True),
            bluetooth.BluetoothScanningMode.ACTIVE,
        )
    )
    entry.async_on_unload(
        bluetooth.async_track_unavailable(hass, _async_unavailable, device.address, connectable=True)
    )
    entry.async_on_unload(async_track_time_interval(hass, _async_tick, timedelta(seconds=REFRESH_INTERVAL)))
    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    device.async_start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AppLightsConfigEntry) -> bool:
    """Unload the controller and close its connection."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.async_shutdown()
    return unloaded
