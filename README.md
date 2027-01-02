<p align="center">
  <img src="custom_components/applights_ble/brand/icon@2x.png" width="128" alt="AppLights Bluetooth icon">
</p>

# AppLights Bluetooth for Home Assistant

[![Validate](https://github.com/marc3k18/ha-applights-ble/actions/workflows/validate.yml/badge.svg)](https://github.com/marc3k18/ha-applights-ble/actions/workflows/validate.yml)
[![Marketplace](https://img.shields.io/badge/Marketplace-Custom-41BDF5.svg)](https://www.home-assistant.io/integrations/marketplace/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Local Bluetooth control of **AppLights** holiday lights (Gemmy Industries, sold as Home Accents
Holiday Lightshow) from Home Assistant: light strings, spot lights, kaleidoscopes, snowflurries and
every other product family of the official app. No cloud, no phone app, no MQTT bridge.

This is an independent community project. It is not affiliated with, endorsed by or supported by
Gemmy Industries or the AppLights brand.

## Supported hardware

### Tested

| Product | Model | Bluetooth name | Status |
| --- | --- | --- | --- |
| AppLights icicle string, 24 lights | 38497 (IC 7137C-38496, HVIN 38496-Canada V1) | `Applights Strings` | Tested |

Three firmware generations of the same model were tested. They all work, and the integration
detects which login method each one needs:

| Firmware | Login |
| --- | --- |
| Oldest (only `FFF1` exposed) | Password encoded with the Bluetooth address |
| Middle (`FFF1` and `FFF2`) | Same, plus an anti-replay byte read from the advertisement |
| Newest (`FFF6` reads `BTM2-4`) | Password encoded with the Bluetooth address |

### Other AppLights products (experimental)

Every product family that the official app (AppLights 1.8.7) recognizes is supported, with the
menu of effects the app shows for it. Only the Strings were tested on real controllers. The others
follow the code of the app and are shown as **(untested)** in the device model. Reports with the
Bluetooth name and the diagnostics file are welcome.

| Product | Bluetooth name | Effects | Extra controls |
| --- | --- | --- | --- |
| Strings, Spot Lights, Pathway, Tech Tree, Decor | `Applights …`, `LightShow …` | 140 (same menu as Strings) | Color wheel |
| Kaleidoscope | `Applights Kaleidoscope`, `LightShow Kaleidoscope` | 49 | Brightness |
| Snowflurry | `Applights Snowflurry`, `LightShow Snowflakes light`, `SnowFlurryTM` | 61, motor on/off with the effect | Brightness |
| Kaleidoscope 12 Lamps | `Kaleidoscope12lamps` | 57 | |
| Super Kaleidoscope, Star Spinner C, Megaxx | `Super Kaleidoscope`, `Star SpinnerC`, `Megaxx` | 61 | |
| Snowflurry Interface | `Snowflurry interface` | 61, motor on/off with the effect | |
| Fire, Super Fire, Star Spinner | `Fire`, `Super-fire`, `Star Spinner` | 61 | Brightness |
| Kaleidoscope String | `Kaleidoscope string` | 238 | |
| Shooting Star Icetube | `ShootingStarIcetube48` | 172 | |
| Bulb | `Bulb` | 49 | Brightness |
| Super Spot Lights | `SuperSpotLights` | 32 | Brightness, speed |
| Halloween Spot Lights | `HalloweenSpotLights` | 63 | Speed |

The older **LightShow** controllers talk without encryption and always use the password `0000`
internally. The integration detects them and ignores the password you enter.

## Features

- Automatic Bluetooth discovery, one device per controller.
- Works with a local Bluetooth adapter or an [ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy.html) with active connections.
- The product family is detected from the Bluetooth name, with the same menu of effects as the
  official app (140 combinations on the Strings).
- Older **LightShow** controllers without encryption are detected automatically.
- Color wheel on the Strings: any color is matched to the closest of the 21 preset colors, keeping the current effect.
- Brightness slider and effect speed on the products that have them in the app.
- Connection kept open 45 seconds after a command, so the next one is instant (a script that sends
  a scene twice, about 30 s apart, reuses the same link), then released for other devices.
- Up to three connection attempts per command. Controllers connect one at a time, but a
  controller that does not answer gives the others their turn between its attempts.
- Login as in the phone app: a controller that does not answer the password gets it again on the same
  link, up to three times in 5 seconds, before the link is closed.
- Controllers with an anti-replay byte in their advertisement: a new connection waits up to 3 seconds
  for an advertisement newer than the last connection.
- Immediate second try: a command that fails once the link is up (no answer to the login, GATT
  error) is sent again right away on a new link.
- Connection kept open like the phone app, if you turn on that [option](#options).
- Commands always run to their end, even when the script that sent them is stopped, so no
  half-open Bluetooth link is left behind. The light state follows, and a command that fails that
  way is caught up like any other.
- The latest command wins: an older failed command is never sent again after a newer one.
- A command sent while the controller is silent (unplugged, out of range, connected to the phone
  app) fails with a clear error. It is not kept, unless you turn on the option below.
- Automatic recovery: when a controller stops answering but still advertises, the integration
  reconnects in the background (after 30 s, 1 min, 2 min, 5 min, then every 10 min, and 5 s
  after it comes back in range). A command that just failed (under 5 minutes ago) is then sent
  again and the light state updated. Any newer command replaces it, and it is dropped if the
  controller stops advertising in the meantime. A command sent while a
  background attempt runs still gets its three attempts and its immediate second try.
- Nothing old is sent on its own: Home Assistant does not replay the light state or an old command
  by default. An [option](#options) turns this on.
- Silent controller freed: when a controller that failed stops advertising, the integration looks
  for a Bluetooth link the adapter kept open to it (this happens after the adapter crashes) and
  closes it, then checks again on the same schedule. Without this, the controller stays silent
  until Home Assistant restarts.
- Clean stop: when Home Assistant stops, the connection is closed, even one still in progress, so
  the controller is not left connected to the adapter (a connected controller does not advertise).
  No new connection starts once the stop or a reload has begun.
- Failures sensor: failed commands of the last 24 hours, with how many the immediate retry saved and
  how many the background recovery caught up.
- Firmware version on the device page.
- Reachability, last command and signal strength sensors for automations and alerts.
- Diagnostics download, with the password redacted.
- English and French translations.

### Limitations

- **No brightness on Strings.** The Strings controllers ignore the brightness command of the app. Products with a brightness slider in the app get one in Home Assistant.
- **No free RGB colors.** The DIY color command of the app has no effect on the Strings controllers, and it is not exposed for the other products yet.
- **Assumed state.** The controllers never report what they display. Home Assistant shows the last
  command it sent. Changes made with the phone app or the controller button are not seen.

## Installation

### Marketplace (recommended)

[![Open your Home Assistant instance and add this repository to the Marketplace.](https://img.shields.io/badge/Home_Assistant-Add_to_Marketplace-41BDF5?style=for-the-badge&logo=homeassistant&logoColor=white)](https://my.home-assistant.io/redirect/hacs_repository/?owner=marc3k18&repository=ha-applights-ble&category=integration)

Select the button above, then **Install**, then restart Home Assistant.

Or add it by hand:

1. Go to **Settings > Marketplace**.
2. Select **Add from link** in the upper right corner.
3. Enter `marc3k18/ha-applights-ble`, then select **Add**.
4. Open **AppLights Bluetooth**, select **Install**, then restart Home Assistant.

On Home Assistant 2026.10, before the Marketplace existed, add the same repository as a custom
repository of type **Integration** in HACS.

### Manual

1. Download the latest release.
2. Copy `custom_components/applights_ble` into the `custom_components` folder of your Home Assistant configuration.
3. Restart Home Assistant.

## Setup

1. Plug in the lights and **close the AppLights app** on your phone. A controller accepts one connection at a time.
2. Home Assistant shows a discovered **AppLights** device under **Settings > Devices & services**.
   You can also use **Add integration > AppLights Bluetooth**.
3. Enter the controller password. The factory password is `000000`.

If the password is changed later in the phone app, Home Assistant asks for the new one, even when
a background attempt is the first to find out.

## Options

Go to **Settings > Devices & services > AppLights Bluetooth**, then select **Configure** on a controller.

**Send the light state again automatically** (off by default) lets Home Assistant send light
commands without a new request:

- When a controller advertises again after a gap (a power cut, for example), a light shown on gets
  its last effect and brightness sent again. A light shown off is left alone.
- A command sent while the controller is silent waits for its return, however long that takes,
  instead of failing.
- A failed command is tried again for up to an hour instead of 5 minutes, including after a
  restart of Home Assistant.

Home Assistant does not see changes made with the phone app, and a controller stops advertising
while the app is connected. With this option on, Home Assistant can therefore overwrite what you just
set in the app. Leave it off if you use the app; turn it on if Home Assistant alone controls the lights.

**Keep the connection open** (off by default) makes Home Assistant work like the phone app: it connects
once, stays connected and reconnects after a drop, instead of closing the connection 45 seconds after
each command. Try it if your controllers stop answering until they are unplugged.

- Each controller uses one connection slot of your Bluetooth adapter or proxy all the time. An ESPHome
  proxy has three by default.
- The phone app most likely cannot connect while this is on: a controller accepts one connection at a time.
- A connected controller does not advertise. It stays reachable, but its signal strength becomes unknown.
- If the connection drops, Home Assistant makes a new one after 5 seconds. When connections keep
  dropping within 10 minutes, the pause grows from 30 seconds to 10 minutes.
- Connecting sends no light command. With the option above also on, the light state is sent again when
  a controller comes back after its connection dropped.

## Entities

Each controller becomes one device named `AppLights XXXX` (the last four characters of its
Bluetooth address). Rename it to anything you like.

| Entity | Example ID | Description |
| --- | --- | --- |
| Light | `light.applights_205f` | On, off, effect, and color or brightness depending on the product |
| Speed | `number.applights_205f_speed` | Effect speed, 1 to 10 (Super Spot Lights and Halloween Spot Lights only; unavailable while the controller is not seen) |
| Last command | `sensor.applights_205f_last_command` | `Received`, `Rejected` (wrong password), `Error` or `Waiting` (controller silent, sent on its return; only with the option on), with the command and the error as attributes |
| Last command time | `sensor.applights_205f_last_command_time` | When the last command was sent (diagnostic) |
| Failures (24 h) | `sensor.applights_205f_failures_24_h` | Commands that failed in the last 24 hours, with `retried` (saved by the immediate second try), `recovered`, `last_failure` and `last_recovery` attributes (diagnostic, counts start again at each restart) |
| Signal strength | `sensor.applights_205f_signal_strength` | Bluetooth signal, 0 to 100 % in steps of 5 % (diagnostic) |
| Reachable | `binary_sensor.applights_205f_reachable` | Home Assistant still sees the controller and the last connection worked (diagnostic) |
| RSSI | `sensor.applights_205f_rssi` | Raw signal in dBm (diagnostic, disabled by default) |

`Received` means the controller acknowledged the Bluetooth write of the command. The controllers
send no other answer to a light command (the official app gets none either), so this is the
strongest confirmation available. Changes made from the phone app are not seen by Home Assistant,
which is why the light uses an assumed state.

The signal percentage maps -100 dBm or less to 0 % and -50 dBm or more to 100 %, rounded to steps
of 5 % so that small wobbles do not fill the history. It is checked at least every minute, and
entities are written only when it moves by a step, when the controller appears or disappears, or
when the failure counts change. The RSSI sensor follows the same rhythm.

Home Assistant marks a Bluetooth device as gone after a few minutes without advertisements. At
that point Reachable turns off and a line is written to the log. The light stays available with its
last known state, because Home Assistant silently drops the commands sent to an unavailable light: use
Reachable, not the light, to know whether a controller is gone.
Another line is logged when the controller comes back.

## Effects

Pick an effect from the light's **Effect** list. Choosing an effect turns the light on.

Each product family has its own list, the same as in the official app. The list below is the one
of the Strings, Spot Lights, Pathway, Tech Tree and Decor controllers.

- **Specials:** `Christmas LightShow`, `Rainbow Wave`
- **Colors**, each with `Steady`, `Glimmer`, `Sparkle` and `Starry Night`:
  Multi, Pure White, Warm White, Polar White, Soft White, Antique White, Incandescent White,
  Gold, Red, Orange, Golden Yellow, Acid Yellow, Chartreuse, Green, Mint, Turquoise, Blue,
  Royal Blue, Lavender, Pink, Fuchsia, Purple
- **Themes**, each with `Steady`, `Glimmer`, `Sparkle`, `Starry Night` and `LightShow`:
  Valentine, St. Patrick's Day, Mardi Gras, Easter, Independence Day, Halloween, Thanksgiving,
  Red & White, Red & Green, White & Blue

Effect names are written `Theme : Effect`, for example `Halloween : Sparkle` or `Royal Blue : Starry Night`.

## Examples

Turn the lights on with a theme at sunset:

```yaml
automation:
  - alias: "Icicles on at sunset"
    triggers:
      - trigger: sun
        event: sunset
    actions:
      - action: light.turn_on
        target:
          entity_id: light.applights_205f
        data:
          effect: "Red & Green : Starry Night"
```

Pick a color from the color wheel (the closest preset is used, here `Blue`):

```yaml
action: light.turn_on
target:
  entity_id: light.applights_205f
data:
  hs_color: [240, 100]
```

Change the theme every 5 minutes:

```yaml
automation:
  - alias: "Icicles theme rotation"
    triggers:
      - trigger: time_pattern
        minutes: "/5"
    conditions:
      - condition: state
        entity_id: light.applights_205f
        state: "on"
    actions:
      - action: light.turn_on
        target:
          entity_id: light.applights_205f
        data:
          effect: >
            {{ ["Christmas LightShow", "Red & Green : Sparkle", "White & Blue : Glimmer",
                "Rainbow Wave"] | random }}
```

Control several strings as one with a native light group (**Settings > Devices & services >
Helpers > Create helper > Group > Light group**), or in YAML:

```yaml
light:
  - platform: group
    name: "AppLights All"
    entities:
      - light.applights_205f
      - light.applights_17c6
      - light.applights_3207
```

The group has the same on, off, color and effect controls and forwards them to every string.

Get a notification when a controller cannot be reached:

```yaml
automation:
  - alias: "Icicles unreachable"
    triggers:
      - trigger: state
        entity_id: binary_sensor.applights_205f_reachable
        to: "off"
        for: "00:10:00"
    actions:
      - action: notify.notify
        data:
          message: "The icicle lights are not reachable over Bluetooth."
```

## Troubleshooting

- **The device is not discovered.** Check that the lights are plugged in and that a Bluetooth
  adapter or proxy is within range. The controller only advertises when no phone is connected.
- **Commands fail or the signal is low.** Move the adapter or an ESPHome Bluetooth proxy closer.
  A signal below about 30 % is unreliable.
- **A controller stops advertising after a restart or an adapter crash.** A controller still
  connected to the adapter does not advertise. The integration closes its link when Home Assistant
  stops, and closes such leftover links when a connection fails, while the device is not found at
  startup, and while a controller that failed stays silent. Each
  leftover link it finds is logged as a warning ("Bluetooth link(s) left open"). Unplugging the
  lights for a few seconds also frees them.
- **A light stays unreachable.** The diagnostics download shows the recovery state and Home
  Assistant's own explanation of why the controller cannot be reached (no connectable adapter,
  no free connection slot, and so on). It also works while the controller is not found at startup.
- **How stable is a controller?** The `Failures (24 h)` sensor counts the commands that failed in
  the last 24 hours. Its `retried` attribute shows the failures the immediate second try saved, and
  `recovered` the times the background recovery brought the controller back.
- **The firmware version** is shown on the device page (read once, at the first connection).
- **"Password rejected".** Enter the password set in the phone app. A controller reset puts it back to `000000`.
- **Debug logs.** Add this to `configuration.yaml`:

  ```yaml
  logger:
    logs:
      custom_components.applights_ble: debug
  ```

## How it works

The controllers expose a Bluetooth service `FFF0`. The integration logs in on `FFF1`, reads the
answer on `FFF1` or `FFF7`, then writes a four byte program command. Packets are XOR encoded with
the Bluetooth address and, on some firmware, an anti-replay byte taken from the advertisement.
Older LightShow controllers whose `FFF6` does not read `BTM2` use the same commands without
encoding. The product family comes from the Bluetooth name, and each family has its own program
table, built from the two wheels of the official app menu. The Strings were checked against real
controllers; the other families follow the app.

## Development

```sh
python3.14 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
pytest --cov=custom_components/applights_ble
ruff check . && ruff format --check .
```

Every push runs the official **hassfest** and **Marketplace** validators, the tests and the linter in
GitHub Actions.

## License

[MIT](LICENSE). AppLights and Gemmy are trademarks of their respective owners. The icon is original artwork.
