"""Bluetooth connection to one AppLights controller, held open briefly between commands."""

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine
import contextlib
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import logging
from typing import Any

from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from bleak_retry_connector import (
    BleakClientWithServiceCache,
    close_stale_connections_by_address,
    establish_connection,
    get_connected_devices,
    get_device,
)
from homeassistant.components import bluetooth
from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .const import DOMAIN, IDLE_HOLD, PROGRAM_NAMES, PROGRAM_OFF, PROGRAM_ON
from .products import MOTOR_OFF, MOTOR_ON, STRINGS, Effect, Product, is_lightshow_name, product_from_name
from .protocol import (
    LOGIN_ACCEPTED,
    LOGIN_REJECTED,
    NOTIFY_UUIDS,
    PLAIN_LOGIN,
    PLAIN_LOGIN_ACCEPTED,
    SECURE_MARKER,
    VERSION_UUID,
    WRITE_UUID,
    brightness_payload,
    challenge_block,
    challenge_from_manufacturer_data,
    login_payload,
    plain_payload,
    program_payload,
    speed_payload,
    transform,
)

_LOGGER = logging.getLogger(__name__)

# The login is written again on the same link while the controller stays silent, as in the app (three
# writes, 1.5 s apart); LOGIN_TIMEOUT is the wait for an answer in all.
LOGIN_TIMEOUT = 5
LOGIN_WRITES = 3
LOGIN_RESEND_DELAY = 1.5
# Pauses of the app after service discovery and after the subscription.
DISCOVERY_PAUSE = 0.2
SUBSCRIBE_PAUSE = 0.1
# The anti-replay byte changes from one connection to the next. Right after a connection, the latest
# advertisement Home Assistant holds can still carry the old one: wait this long for a new one.
CHALLENGE_WAIT = 3.0
CHALLENGE_POLL = 0.25
# A command that fails once the link is up (no answer to the login, GATT error) gets a second
# try right away on a new link, after this pause. Most such failures do not happen twice.
RETRY_DELAY = 1.0
VERSION_READ_TIMEOUT = 5
# bleak-retry-connector bounds each attempt itself. Never cancel it from outside: a connection cancelled
# during service discovery can stay open in BlueZ, and a connected controller stops advertising.
CONNECT_ATTEMPTS = 3
PROBE_ATTEMPTS = 1
# Pause between two connection attempts, outside the shared connection lock: a controller that
# does not answer no longer holds the adapter for all its attempts while the others wait.
CONNECT_RETRY_DELAY = 1.0

# Background recovery of a controller that stopped answering while still advertising.
RECOVERY_DELAYS = (30, 60, 120, 300, 600)
RECOVERY_ON_RETURN = 5
# With the keep connected option, a link that dropped sooner than this counts as unstable: the next
# connection waits longer each time, so a controller that keeps hanging up is not hammered.
STABLE_LINK = timedelta(minutes=10)
PENDING_MAX_AGE = timedelta(hours=1)
# Same limit when the resend option is off: only a command the user just sent is tried again.
RETRY_MAX_AGE = timedelta(minutes=5)
# Window of the failure counts shown by the failures sensor.
STATS_WINDOW = timedelta(hours=24)

RESULT_RECEIVED = "received"
RESULT_REJECTED = "rejected"
RESULT_ERROR = "error"
RESULT_WAITING = "waiting"

# True inside a background recovery attempt. A context variable, not an attribute of the device:
# a command sent while a recovery runs is a full command (three connection attempts, immediate
# retry, counted and logged as a failure), not a background attempt.
_RECOVERING: ContextVar[bool] = ContextVar("applights_background_attempt", default=False)


# The signal sensor moves in steps of this size, so a signal that wobbles by a dB or two does not
# write a new state every minute.
SIGNAL_STEP = 5


def rssi_to_percent(rssi: int | None) -> int | None:
    """Map -100 dBm or less to 0 % and -50 dBm or more to 100 %, in steps of SIGNAL_STEP."""
    if rssi is None:
        return None
    percent = max(0, min(100, 2 * (rssi + 100)))
    return SIGNAL_STEP * round(percent / SIGNAL_STEP)


def _connect_lock(hass: HomeAssistant) -> asyncio.Lock:
    """One connection attempt at a time across controllers, so a group does not saturate the adapter."""
    domain_data: dict[str, asyncio.Lock] = hass.data.setdefault(DOMAIN, {})
    return domain_data.setdefault("connect_lock", asyncio.Lock())


# How long Home Assistant's stop waits for a connection in progress before closing the link anyway.
SHUTDOWN_LOCK_TIMEOUT = 10


async def _async_open_links(address: str) -> int:
    """Return how many BlueZ links to the controller are open (0 when unknown)."""
    try:
        if (device := await get_device(address)) is None:
            return 0
        return len(await get_connected_devices(device))
    except Exception:
        _LOGGER.debug("AppLights %s: could not list open links", address, exc_info=True)
        return 0


async def async_close_stale_links(address: str, *, report: bool = True) -> bool:
    """Close any BlueZ link to the controller left from an earlier session or a failed attempt.

    Return True if a link was open. With report, that is logged as a warning: a connected
    controller stops advertising, so this is the trace of a controller that went silent.
    """
    links = await _async_open_links(address)
    if links and report:
        _LOGGER.warning(
            "AppLights %s: closing %s Bluetooth link(s) left open; the controller does not "
            "advertise while it stays connected",
            address,
            links,
        )
    try:
        await close_stale_connections_by_address(address)
    except Exception:
        _LOGGER.debug("AppLights %s: could not close stale connections", address, exc_info=True)
    return links > 0


class AppLightsError(Exception):
    """Connection or write failure."""


class AppLightsAuthError(AppLightsError):
    """The controller rejected the password."""


class AppLightsLoginTimeout(AppLightsError):
    """The controller accepted the connection but never answered the login."""


class AppLightsConnectError(AppLightsError):
    """No link could be made (bleak-retry-connector already made all its attempts)."""


def _consume_result(task: asyncio.Task[Any]) -> None:
    """Retrieve the outcome of a task whose caller went away, so it is not logged as lost."""
    if not task.cancelled():
        task.exception()


@dataclass(frozen=True)
class PendingCommand:
    """A command that failed and is sent again once the controller answers.

    restore describes the wanted light state, so the command survives a restart of Home Assistant
    (the light saves it with its state); None for commands that are not kept across restarts.
    """

    label: str
    run: Callable[[], Awaitable[None]]
    when: datetime
    restore: dict[str, Any] | None = None


@dataclass(frozen=True)
class CommandStatus:
    """Outcome of the last command, exposed by the last command sensor."""

    result: str | None = None
    command: str | None = None
    error: str | None = None
    when: datetime | None = None


@dataclass(frozen=True)
class FailureStats:
    """Failures of the last 24 hours, exposed by the failures sensor."""

    failures: int = 0
    retried: int = 0
    recovered: int = 0
    last_failure: datetime | None = None
    last_recovery: datetime | None = None


class AppLightsDevice:
    """One AppLights controller reached through Home Assistant's Bluetooth stack."""

    def __init__(
        self,
        hass: HomeAssistant,
        address: str,
        password: str,
        name: str | None = None,
        *,
        resend: bool = False,
        keep_connected: bool = False,
    ) -> None:
        """Initialize the controller (no connection is made yet).

        resend is the option that lets old commands and the light state be sent without a new request.
        keep_connected is the option that holds the connection open instead of closing it when idle.
        """
        self.hass = hass
        self.resend = resend
        self.keep_connected = keep_connected
        self.address = address.upper()
        self.password = password
        self.name = name
        # Unknown names keep the historical behavior: the Strings menu.
        self.product: Product = product_from_name(name) or STRINGS
        self.plain: bool = False
        self.status = CommandStatus()
        self.connection_ok: bool | None = None
        self._client: BleakClientWithServiceCache | None = None
        self._challenge: int | None = None
        self._used_challenges: deque[bytes] = deque(maxlen=8)
        self._link_since: datetime | None = None
        self._unstable_links = 0
        self._lock = asyncio.Lock()
        self._cancel_idle_timer: CALLBACK_TYPE | None = None
        self._login_future: asyncio.Future[bytes] | None = None
        self._listeners: list[Callable[[], None]] = []
        self._unavailable_logged = False
        self._last_snapshot: tuple[bool, bool, int | None, FailureStats] | None = None
        self.pending: PendingCommand | None = None
        self._command_id = 0
        # Called when a background attempt finds that the password was changed.
        self.on_password_rejected: Callable[[], None] | None = None
        self._recovery_step = 0
        self._cancel_recovery: CALLBACK_TYPE | None = None
        self._recovery_running = False
        self._closed = False
        self.firmware: str | None = None
        self._failures: deque[datetime] = deque()
        self._retried: deque[datetime] = deque()
        self._recoveries: deque[datetime] = deque()
        self._resync: Callable[[], Callable[[], Awaitable[None]] | None] | None = None

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call listener on every change; return a function that removes it."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def async_notify_listeners(self) -> None:
        """Tell every entity to write its state."""
        for listener in list(self._listeners):
            listener()

    @callback
    def async_set_resync(
        self, resync: Callable[[], Callable[[], Awaitable[None]] | None]
    ) -> Callable[[], None]:
        """Register what to send when the controller advertises again after a gap."""
        self._resync = resync

        def _remove() -> None:
            self._resync = None

        return _remove

    @property
    def stats(self) -> FailureStats:
        """Return the failures, immediate retries and recoveries of the last 24 hours."""
        cutoff = dt_util.utcnow() - STATS_WINDOW
        for times in (self._failures, self._retried, self._recoveries):
            while times and times[0] < cutoff:
                times.popleft()
        return FailureStats(
            failures=len(self._failures),
            retried=len(self._retried),
            recovered=len(self._recoveries),
            last_failure=self._failures[-1] if self._failures else None,
            last_recovery=self._recoveries[-1] if self._recoveries else None,
        )

    @callback
    def async_refresh(self) -> None:
        """Write state only when presence, signal (in steps of 5 %) or the failure counts changed."""
        snapshot = (self.advertising, self.connected, rssi_to_percent(self.rssi), self.stats)
        if snapshot != self._last_snapshot:
            self._last_snapshot = snapshot
            self.async_notify_listeners()

    @callback
    def async_handle_advertisement(self) -> None:
        """Handle a new advertisement from the controller."""
        if self._unavailable_logged:
            self._unavailable_logged = False
            _LOGGER.info("AppLights %s is advertising again", self.address)
            if not self.resend:
                # The phone app may have been used during the gap: send nothing nobody just asked for.
                self.pending = None
            elif self.pending is not None:
                # The latest state asked for: it holds however long the controller was away, just as
                # the state sent again below. Its age counts from now.
                self.pending = replace(self.pending, when=dt_util.utcnow())
            elif self._resync is not None and (action := self._resync()):
                # Back from a power cut: the controller runs its own last program, which may not be
                # the one Home Assistant shows. Send the light's state again.
                self.pending = PendingCommand("RESYNC", action, dt_util.utcnow())
            if self._needs_recovery:
                # Back in range: try again soon instead of waiting for the backoff.
                self._recovery_step = 0
                self._schedule_recovery(RECOVERY_ON_RETURN)
        self.async_refresh()

    @callback
    def async_handle_unavailable(self) -> None:
        """Handle the controller no longer advertising."""
        if self.keep_connected and self.connected:
            # Expected: a connected controller does not advertise. _on_disconnect takes over.
            self.async_refresh()
            return
        if not self._unavailable_logged:
            self._unavailable_logged = True
            _LOGGER.info("AppLights %s stopped advertising (unplugged or out of range)", self.address)
            if not self.resend:
                self.pending = None
            if not self._closed:
                # A link BlueZ kept open (after an adapter crash, for one) silences the controller.
                self.hass.async_create_background_task(
                    self._async_release_links(), f"applights_release_links_{self.address}"
                )
        self.async_refresh()

    async def _async_release_links(self) -> bool:
        """Close the links BlueZ kept to a silent controller; return True if one was open.

        Our own session is left alone: the shared lock waits for any connection in progress.
        """
        if self._closed:
            return False
        async with self._lock:
            if self._closed or (self._client is not None and self._client.is_connected):
                return False
            return await async_close_stale_links(self.address)

    def _service_info(self) -> bluetooth.BluetoothServiceInfoBleak | None:
        """Return the latest advertisement, if any."""
        return bluetooth.async_last_service_info(self.hass, self.address, connectable=True)

    @property
    def advertising(self) -> bool:
        """Return True while the controller is advertising."""
        return bluetooth.async_address_present(self.hass, self.address, connectable=True)

    @property
    def silent(self) -> bool:
        """Return True if no command can be sent now: not advertising, and no open connection."""
        return not self.advertising and not self.connected

    @property
    def connected(self) -> bool:
        """Return True while our own connection is open."""
        return self._client is not None and self._client.is_connected

    @property
    def _wants_link(self) -> bool:
        """Return True if the connection should be open and is not."""
        return self.keep_connected and not self._closed and not self.connected

    @property
    def _needs_recovery(self) -> bool:
        """Return True if a background attempt has something to do."""
        return self.connection_ok is False or self.pending is not None or self._wants_link

    @property
    def reachable(self) -> bool:
        """Return True if advertising or connected, and the last connection did not fail."""
        return not self.silent and self.connection_ok is not False

    @property
    def rssi(self) -> int | None:
        """Return the signal of the latest advertisement, in dBm."""
        info = self._service_info()
        return None if info is None else info.rssi

    async def turn_on(self) -> None:
        """Turn the string on with its last program."""
        await self.send_program(PROGRAM_ON, "ON")

    async def turn_off(self) -> None:
        """Turn the string off."""
        await self.send_program(PROGRAM_OFF, "OFF")

    async def send_effect(self, name: str) -> None:
        """Send an effect of the product menu, then the motor state it needs."""
        effect: Effect = self.product.effects[name]
        await self.send_program(self.product.program(effect), name)
        if effect.motor is not None:
            await self.send_command(MOTOR_ON if effect.motor else MOTOR_OFF, "MOTOR")

    async def set_brightness(self, percent: int) -> None:
        """Set the brightness, 11 to 100 % as in the app."""
        await self.send_command(brightness_payload(percent), f"BRIGHTNESS {percent}")

    async def set_speed(self, speed: int) -> None:
        """Set the effect speed, 1 to 10."""
        await self.send_command(speed_payload(speed), f"SPEED {speed}")

    async def send_program(self, program: int, label: str | None = None) -> None:
        """Send a program and record the outcome.

        "received" means the controller acknowledged the Bluetooth write. The
        controller sends no other answer to a program, the official app included.
        """
        label = label or PROGRAM_NAMES.get(program, f"0x{program:02X}")
        await self._send(lambda: self._program_packet(program), label)

    async def send_command(self, payload: bytes, label: str) -> None:
        """Send any other command (brightness, speed, motor)."""
        await self._send(lambda: payload, label)

    def _program_packet(self, program: int) -> bytes:
        if self.plain:
            return plain_payload(program, single_byte=self.product.single_byte, offset=self.product.offset)
        return program_payload(program)

    async def _send(self, build: Callable[[], bytes], label: str) -> None:
        """Write a command and record the outcome. build runs after login (mode known)."""
        await self.async_shielded(self._send_locked(build, label))

    async def async_shielded[T](self, work: Coroutine[Any, Any, T]) -> T:
        """Run Bluetooth work to its end even if the caller is cancelled.

        A script stopped or restarted in the middle of a connection would otherwise cancel it
        during service discovery or login, and BlueZ can keep that half-open link: a connected
        controller stops advertising and stays silent until unplugged.
        """
        task = asyncio.ensure_future(work)
        try:
            # Not asyncio.shield: it logs the error of a task whose caller went away as unhandled.
            await asyncio.wait([task])
        except asyncio.CancelledError:
            if not task.done():
                task.add_done_callback(_consume_result)
            raise
        return task.result()

    async def _send_locked(self, build: Callable[[], bytes], label: str) -> None:
        async with self._lock:
            try:
                try:
                    await self._async_write(build)
                except AppLightsAuthError, AppLightsConnectError:
                    raise
                except (AppLightsError, BleakError, TimeoutError) as err:
                    if _RECOVERING.get():
                        # Background attempts stay short; the next one comes with the backoff.
                        raise
                    # The link was up: no answer to the login, a GATT error or a held link gone
                    # stale. A new link almost always works; try once more right away.
                    _LOGGER.debug("AppLights %s: %s, retrying on a new link", self.address, err)
                    await self._drop_connection()
                    await asyncio.sleep(RETRY_DELAY)
                    await self._async_write(build)
                    self._retried.append(dt_util.utcnow())
            except AppLightsAuthError as err:
                await self._drop_connection()
                self._stop_recovery()
                self._record(RESULT_REJECTED, label, str(err))
                raise
            except (AppLightsError, BleakError, TimeoutError) as err:
                await self._drop_connection()
                self.connection_ok = False
                message = str(err) or type(err).__name__
                recovering = _RECOVERING.get()
                if not recovering:
                    self._failures.append(dt_util.utcnow())
                self._record(RESULT_ERROR, label, message)
                if not recovering:
                    self._schedule_recovery()
                raise AppLightsError(message) from err
            self._mark_answering()
            self._record(RESULT_RECEIVED, label, None)
            self._schedule_idle()

    async def _async_write(self, build: Callable[[], bytes]) -> None:
        """Write one packet, connecting and logging in first if needed."""
        client = await self._ensure_session()
        await client.write_gatt_char(WRITE_UUID, self._encode(build()), response=True)

    def _encode(self, payload: bytes) -> bytes:
        """Scramble a packet, except in plain mode."""
        return payload if self.plain else transform(payload, self.address, self._challenge)

    async def verify_login(self) -> None:
        """Connect and log in once, then disconnect (used by the config flow)."""
        await self.async_shielded(self._verify_login_locked())

    async def _verify_login_locked(self) -> None:
        async with self._lock:
            try:
                await self._ensure_session()
            finally:
                await self._drop_connection()

    async def async_shutdown(self) -> None:
        """Close the connection and stop background recovery.

        The pending command is kept: the light saves it with its state when Home Assistant stops.
        A link left open by a stop in the middle of a connection, or held for IDLE_HOLD, would keep
        the controller connected to the adapter after the restart, and it would not advertise.
        """
        self._closed = True
        self._cancel_recovery_timer()
        try:
            async with asyncio.timeout(SHUTDOWN_LOCK_TIMEOUT):
                await self._lock.acquire()
        except TimeoutError:
            _LOGGER.debug("AppLights %s: connection still busy at shutdown, closing it anyway", self.address)
            await self._drop_connection()
        else:
            try:
                await self._drop_connection()
            finally:
                self._lock.release()
        await async_close_stale_links(self.address, report=False)

    @callback
    def async_set_pending(
        self,
        run: Callable[[], Awaitable[None]],
        *,
        label: str | None = None,
        restore: dict[str, Any] | None = None,
        when: datetime | None = None,
    ) -> None:
        """Remember the latest failed command; it is sent again when the controller answers."""
        self.pending = PendingCommand(
            label or self.status.command or "command", run, when or dt_util.utcnow(), restore
        )
        if self._closed:
            return
        if self._cancel_recovery is None and not self._recovery_running:
            self._schedule_recovery()

    @property
    def pending_restore(self) -> dict[str, Any] | None:
        """Return the pending light state to save across a restart, with its time, if any."""
        pending = self.pending
        if not self.resend or pending is None or pending.restore is None:
            return None
        if dt_util.utcnow() - pending.when > PENDING_MAX_AGE:
            return None
        return {**pending.restore, "label": pending.label, "when": pending.when.isoformat()}

    @callback
    def async_new_command(self) -> int:
        """Forget the failed command, which a newer one replaces; return the id of the newer one."""
        self.pending = None
        self._command_id += 1
        return self._command_id

    @callback
    def async_is_latest(self, command_id: int) -> bool:
        """Return True if no command was asked for after this one."""
        return command_id == self._command_id

    @callback
    def async_hold_command(
        self, run: Callable[[], Awaitable[None]], label: str, restore: dict[str, Any] | None
    ) -> None:
        """Keep a command asked for while the controller is silent; it is sent when it comes back."""
        _LOGGER.info("AppLights %s is not advertising, %s waits for its return", self.address, label)
        self.async_set_pending(run, label=label, restore=restore)
        self._record(RESULT_WAITING, label, None)

    @callback
    def async_refuse_command(self, label: str) -> None:
        """Record a command asked for while the controller is silent, which is not kept.

        The background checks still look for a link that keeps the controller silent.
        """
        self.connection_ok = False
        self._failures.append(dt_util.utcnow())
        self._record(RESULT_ERROR, label, "Controller is not advertising or is out of range")
        if self._cancel_recovery is None and not self._recovery_running:
            self._schedule_recovery()

    @property
    def next_recovery_delay(self) -> int:
        """Return the delay before the next recovery attempt, in seconds."""
        return RECOVERY_DELAYS[min(self._recovery_step, len(RECOVERY_DELAYS) - 1)]

    @property
    def recovery_scheduled(self) -> bool:
        """Return True while a recovery attempt is waiting to run."""
        return self._cancel_recovery is not None

    @callback
    def _schedule_recovery(self, delay: float | None = None) -> None:
        if self._closed:
            return
        if self._cancel_recovery is not None:
            self._cancel_recovery()
        delay = self.next_recovery_delay if delay is None else delay
        _LOGGER.debug("AppLights %s: next recovery attempt in %s s", self.address, delay)
        self._cancel_recovery = async_call_later(
            self.hass, delay, HassJob(self._async_recover, cancel_on_shutdown=True)
        )

    @callback
    def _cancel_recovery_timer(self) -> None:
        if self._cancel_recovery is not None:
            self._cancel_recovery()
            self._cancel_recovery = None

    @callback
    def _stop_recovery(self) -> None:
        self._cancel_recovery_timer()
        self._recovery_step = 0
        self.pending = None

    @callback
    def _mark_answering(self) -> None:
        if self.connection_ok is False:
            _LOGGER.info("AppLights %s answers again", self.address)
            self._recoveries.append(dt_util.utcnow())
        self.connection_ok = True
        self._recovery_step = 0
        if self._cancel_recovery is not None and self.pending is None and not self._wants_link:
            self._cancel_recovery()
            self._cancel_recovery = None

    def _take_pending(self) -> PendingCommand | None:
        pending, self.pending = self.pending, None
        max_age = PENDING_MAX_AGE if self.resend else RETRY_MAX_AGE
        if pending is not None and dt_util.utcnow() - pending.when > max_age:
            _LOGGER.debug("AppLights %s: dropping %s, too old to send again", self.address, pending.label)
            return None
        return pending

    async def _async_recover(self, _now: datetime | None = None) -> None:
        """Reconnect a controller that stopped answering, then send the failed command again."""
        self._cancel_recovery = None
        if self._closed or not self._needs_recovery:
            return
        if self.silent:
            # Unplugged, out of range, or held silent by a link BlueZ kept open: close such links
            # and check again later. Its next advertisement starts a new attempt right away.
            await self._async_release_links()
            self._recovery_step += 1
            self._schedule_recovery()
            return
        pending = self._take_pending()
        if pending is None and not self._needs_recovery:
            return
        command_id = self._command_id
        self._recovery_running = True
        token = _RECOVERING.set(True)
        try:
            if pending is not None:
                _LOGGER.debug("AppLights %s: sending %s again", self.address, pending.label)
                await pending.run()
            else:
                await self._async_probe()
        except AppLightsAuthError:
            self._stop_recovery()
            if self.on_password_rejected is not None and not self._closed:
                self.on_password_rejected()
        except (AppLightsError, BleakError, TimeoutError) as err:
            _LOGGER.debug("AppLights %s: recovery attempt failed: %s", self.address, err)
            self.connection_ok = False
            if pending is not None and self.pending is None and self.async_is_latest(command_id):
                self.pending = pending
            self._recovery_step += 1
            self._schedule_recovery()
        else:
            self._mark_answering()
            if self._wants_link:
                # Dropped again before this attempt was over.
                self._schedule_recovery(self._relink_delay())
        finally:
            _RECOVERING.reset(token)
            self._recovery_running = False
            self.async_notify_listeners()

    @callback
    def async_start(self) -> None:
        """Open the connection soon after the setup when it is to be kept open."""
        if self._wants_link and self._cancel_recovery is None:
            self._schedule_recovery(RECOVERY_ON_RETURN)

    async def _async_probe(self) -> None:
        """Connect and log in without sending a command; the link then idles out unless kept open."""
        await self.async_shielded(self._probe_locked())

    async def _probe_locked(self) -> None:
        async with self._lock:
            try:
                await self._ensure_session()
            except BaseException:
                await self._drop_connection()
                raise
            self._schedule_idle()

    @callback
    def _record(self, result: str, command: str, error: str | None) -> None:
        self.status = CommandStatus(result=result, command=command, error=error, when=dt_util.utcnow())
        if error:
            # Background attempts fail quietly; the first failure was already reported.
            log = _LOGGER.debug if _RECOVERING.get() else _LOGGER.warning
            log("AppLights %s: %s (%s)", self.address, error, command)
        self.async_notify_listeners()

    def _ble_device(self) -> BLEDevice:
        device = bluetooth.async_ble_device_from_address(self.hass, self.address, connectable=True)
        if device is None:
            raise AppLightsConnectError("Controller is not advertising or is out of range")
        return device

    def _raise_if_closed(self) -> None:
        """Refuse to connect after a stop or a reload: nothing would close that link."""
        if self._closed:
            raise AppLightsConnectError("The integration is stopping")

    async def _ensure_session(self) -> BleakClientWithServiceCache:
        self._raise_if_closed()
        if self._client is not None and self._client.is_connected:
            self._cancel_idle()
            return self._client
        await self._drop_connection()
        # Background attempts stay short so they never hold the adapter for long.
        attempts = PROBE_ATTEMPTS if _RECOVERING.get() else CONNECT_ATTEMPTS
        attempt = 1
        while True:
            await self._async_wait_challenge()
            # One connection at a time across controllers, but only for one attempt: between two
            # attempts, the other controllers get their turn.
            async with _connect_lock(self.hass):
                self._raise_if_closed()
                # Mode 3 controllers expect the anti-replay byte from their latest advertisement,
                # read again for each attempt.
                data = self._manufacturer_data()
                challenge = challenge_from_manufacturer_data(data, self.address)
                try:
                    client = await self._async_open(challenge, challenge_block(data, self.address))
                    break
                except AppLightsConnectError:
                    if attempt >= attempts:
                        raise
            _LOGGER.debug("AppLights %s: connection attempt %s failed, trying again", self.address, attempt)
            attempt += 1
            await asyncio.sleep(CONNECT_RETRY_DELAY)
        if self._closed:
            # Stopped while this connection was being made.
            with contextlib.suppress(Exception):
                await client.disconnect()
            self._raise_if_closed()
        self._client = client
        self._challenge = challenge
        self._link_since = dt_util.utcnow()
        if self.firmware is None:
            await self._async_read_firmware(client)
        return client

    def _manufacturer_data(self) -> dict[int, bytes]:
        """Return the advertised data to log in with, one not used by an earlier connection if any.

        Home Assistant keeps the advertisement of one adapter or proxy; another may have heard the
        controller more recently.
        """
        info = self._service_info()
        latest = {} if info is None else info.manufacturer_data
        block = challenge_block(latest, self.address)
        if info is not None and block in self._used_challenges:
            for seen in bluetooth.async_scanner_devices_by_address(self.hass, self.address, connectable=True):
                data = seen.advertisement.manufacturer_data
                other = challenge_block(data, self.address)
                heard = seen.scanner.discovered_device_timestamps.get(self.address, 0)
                if other is not None and other not in self._used_challenges and heard > info.time:
                    return data
        return latest

    async def _async_wait_challenge(self) -> None:
        """Wait a little for an advertisement newer than the last connection (mode 3 only)."""
        for _ in range(round(CHALLENGE_WAIT / CHALLENGE_POLL)):
            block = challenge_block(self._manufacturer_data(), self.address)
            if block is None or block not in self._used_challenges:
                return
            await asyncio.sleep(CHALLENGE_POLL)
        _LOGGER.debug("AppLights %s: no newer advertisement, using the last one", self.address)

    async def _async_open(self, challenge: int | None, block: bytes | None) -> BleakClientWithServiceCache:
        """Make one connection attempt and log in. Runs under the shared connection lock."""
        # A link the adapter kept from an earlier session would be reused and never answer the login.
        await async_close_stale_links(self.address, report=not _RECOVERING.get())
        client = await self._async_connect(use_cache=True)
        if block is not None and block not in self._used_challenges:
            self._used_challenges.append(block)
        if client.services.get_characteristic(WRITE_UUID) is None:
            _LOGGER.debug("AppLights %s: cached services incomplete, rediscovering", self.address)
            with contextlib.suppress(Exception):
                await client.clear_cache()
            with contextlib.suppress(Exception):
                await client.disconnect()
            client = await self._async_connect(use_cache=False)
            if client.services.get_characteristic(WRITE_UUID) is None:
                with contextlib.suppress(Exception):
                    await client.disconnect()
                raise AppLightsError("Write characteristic FFF1 not found on the controller")
        try:
            await self._async_login(client, challenge)
        except BaseException:
            with contextlib.suppress(Exception):
                await client.disconnect()
            raise
        return client

    async def _async_read_firmware(self, client: BleakClientWithServiceCache) -> None:
        """Read the firmware version (FFF6) once and show it on the device page."""
        char = client.services.get_characteristic(VERSION_UUID)
        if char is None or "read" not in char.properties:
            return
        try:
            async with asyncio.timeout(VERSION_READ_TIMEOUT):
                raw = bytes(await client.read_gatt_char(char))
        except BleakError, TimeoutError:
            _LOGGER.debug("AppLights %s: could not read the firmware version", self.address)
            return
        version = raw.split(b"\x00", 1)[0].decode("ascii", "replace").strip()
        if not version:
            return
        self.firmware = version
        registry = dr.async_get(self.hass)
        for entry in registry.async_get_devices(identifiers={(DOMAIN, self.address)}):
            registry.async_update_device(entry.id, sw_version=version)

    async def _async_connect(self, *, use_cache: bool) -> BleakClientWithServiceCache:
        """Make one connection attempt; _ensure_session makes the next ones outside the shared lock."""
        try:
            return await establish_connection(
                BleakClientWithServiceCache,
                self._ble_device(),
                self.address,
                disconnected_callback=self._on_disconnect,
                max_attempts=1,
                use_services_cache=use_cache,
            )
        except Exception as err:
            # A failed attempt can leave a half-open link in BlueZ that silences the controller.
            await async_close_stale_links(self.address, report=not _RECOVERING.get())
            if isinstance(err, AppLightsConnectError):
                raise
            message = "Connection timed out" if isinstance(err, TimeoutError) else str(err)
            raise AppLightsConnectError(message or type(err).__name__) from err

    async def _async_detect_plain(self, client: BleakClientWithServiceCache) -> bool:
        """Older LightShow controllers whose FFF6 does not read BTM2 talk without encryption."""
        if not is_lightshow_name(self.name):
            return False
        char = client.services.get_characteristic(VERSION_UUID)
        if char is None or "read" not in char.properties:
            return True
        try:
            version = bytes(await client.read_gatt_char(char))
        except BleakError:
            return True
        _LOGGER.debug("AppLights %s: FFF6 reads %s", self.address, version)
        return SECURE_MARKER not in version

    async def _async_login(self, client: BleakClientWithServiceCache, challenge: int | None) -> None:
        self._challenge = challenge
        self.plain = await self._async_detect_plain(client)
        self._login_future = asyncio.get_running_loop().create_future()
        await asyncio.sleep(DISCOVERY_PAUSE)
        for uuid in NOTIFY_UUIDS:
            char = client.services.get_characteristic(uuid)
            if char is not None and "notify" in char.properties:
                await client.start_notify(char, self._on_notification)
        if self.plain:
            login = PLAIN_LOGIN
        else:
            login = transform(login_payload(self.password), self.address, challenge)
        await asyncio.sleep(SUBSCRIBE_PAUSE)
        # The last write gets what is left of LOGIN_TIMEOUT.
        last_wait = max(0, LOGIN_TIMEOUT - LOGIN_RESEND_DELAY * (LOGIN_WRITES - 1))
        for remaining in reversed(range(LOGIN_WRITES)):
            await client.write_gatt_char(WRITE_UUID, login, response=True)
            await asyncio.wait([self._login_future], timeout=LOGIN_RESEND_DELAY if remaining else last_wait)
            if self._login_future.done():
                break
            _LOGGER.debug("AppLights %s: no answer to the login, %s writes left", self.address, remaining)
        else:
            raise AppLightsLoginTimeout("No answer to the login")
        answer = self._login_future.result()
        if self.plain:
            if answer[:2] != PLAIN_LOGIN_ACCEPTED:
                raise AppLightsError(f"Unexpected login answer: {answer.hex(' ')}")
            return
        if answer[:2] == LOGIN_REJECTED:
            raise AppLightsAuthError("Password rejected by the controller")
        if answer[:2] != LOGIN_ACCEPTED:
            raise AppLightsError(f"Unexpected login answer: {answer.hex(' ')}")

    def _on_notification(self, _char: object, data: bytearray) -> None:
        decoded = bytes(data) if self.plain else transform(bytes(data), self.address, self._challenge)
        expected = b"\xf1" if self.plain else b"\x37"
        if decoded[:1] == expected and self._login_future is not None and not self._login_future.done():
            self._login_future.set_result(decoded)

    def _on_disconnect(self, client: object) -> None:
        if self._client is client:
            self._client = None
            self._cancel_idle()
            if self._wants_link:
                self._async_link_lost()

    @callback
    def _async_link_lost(self) -> None:
        """Plan a new connection after the one to keep open dropped."""
        age = None if self._link_since is None else dt_util.utcnow() - self._link_since
        self._unstable_links = self._unstable_links + 1 if age is not None and age < STABLE_LINK else 0
        _LOGGER.debug("AppLights %s: connection lost after %s", self.address, age)
        if self._cancel_recovery is None and not self._recovery_running:
            self._schedule_recovery(self._relink_delay())
        if not self.advertising:
            # Home Assistant already reported it gone while we were connected.
            self.async_handle_unavailable()
        self.async_refresh()

    def _relink_delay(self) -> float:
        """Return the pause before the next connection, longer after each link that did not last."""
        if not self._unstable_links:
            return RECOVERY_ON_RETURN
        return RECOVERY_DELAYS[min(self._unstable_links, len(RECOVERY_DELAYS)) - 1]

    def _schedule_idle(self) -> None:
        if self._closed:
            return
        self._cancel_idle()
        if self.keep_connected:
            return
        self._cancel_idle_timer = async_call_later(self.hass, IDLE_HOLD, self._async_idle_timeout)

    async def _async_idle_timeout(self, _now: datetime) -> None:
        self._cancel_idle_timer = None
        async with self._lock:
            if self._cancel_idle_timer is None:
                await self._drop_connection()

    def _cancel_idle(self) -> None:
        if self._cancel_idle_timer is not None:
            self._cancel_idle_timer()
            self._cancel_idle_timer = None

    async def _drop_connection(self) -> None:
        self._cancel_idle()
        client, self._client = self._client, None
        self._challenge = None
        if client is not None:
            with contextlib.suppress(Exception):
                await client.disconnect()
