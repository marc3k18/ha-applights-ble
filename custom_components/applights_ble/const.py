"""Constants and the program table of the AppLights "Strings" controllers.

The table follows the menu of the official app (AppLights 1.8.7): two wheels,
a theme and an effect, whose positions give the program number.
"""

DOMAIN = "applights_ble"
MANUFACTURER = "Gemmy Industries"
MODEL = "AppLights Strings"

DEFAULT_PASSWORD = "000000"

# Option, off by default: let Home Assistant send light commands on its own long after they were asked
# for (state after a gap, failed command after a restart, command asked for while the controller was
# silent). It cannot see what the phone app did in the meantime, so this can overwrite it.
CONF_RESEND = "resend"

# Option, off by default: keep the connection open and remake it when it drops, as the phone app does
# while it is open. Each controller then takes one connection slot of an adapter or proxy, and the
# phone app most likely cannot connect.
CONF_KEEP_CONNECTED = "keep_connected"

# Seconds the connection stays open after a command, without the option above. The Holiday script sends
# each scene twice, about 28 to 30 s apart: 45 s keeps the second send on the same link.
IDLE_HOLD = 45
REFRESH_INTERVAL = 60  # seconds between signal strength refreshes

PROGRAM_ON = 0x60
PROGRAM_OFF = 0xFF

# Theme wheel positions 0 and 1: no effect choice.
SPECIALS = {"Christmas LightShow": 0x61, "Rainbow Wave": 0x62}

# Theme wheel positions 2 to 23: four effects each (name, approximate RGB).
COLORS = [
    ("Multi", None),
    ("Pure White", (255, 255, 255)),
    ("Warm White", (255, 214, 170)),
    ("Polar White", (220, 235, 255)),
    ("Soft White", (255, 236, 205)),
    ("Antique White", (250, 235, 215)),
    ("Incandescent White", (255, 197, 143)),
    ("Gold", (255, 190, 0)),
    ("Red", (255, 0, 0)),
    ("Orange", (255, 110, 0)),
    ("Golden Yellow", (255, 200, 40)),
    ("Acid Yellow", (230, 255, 0)),
    ("Chartreuse", (128, 255, 0)),
    ("Green", (0, 255, 0)),
    ("Mint", (90, 255, 160)),
    ("Turquoise", (0, 230, 210)),
    ("Blue", (0, 0, 255)),
    ("Royal Blue", (40, 70, 225)),
    ("Lavender", (180, 140, 255)),
    ("Pink", (255, 120, 180)),
    ("Fuchsia", (255, 0, 200)),
    ("Purple", (140, 0, 255)),
]
COLOR_EFFECTS = {"Steady": 3, "Glimmer": 1, "Sparkle": 2, "Starry Night": 0}

# Theme wheel positions 24 to 33: five effects each.
THEMES = [
    "Valentine",
    "St. Patrick's Day",
    "Mardi Gras",
    "Easter",
    "Independence Day",
    "Halloween",
    "Thanksgiving",
    "Red & White",
    "Red & Green",
    "White & Blue",
]
THEME_EFFECTS = {"Steady": 3, "Glimmer": 1, "Sparkle": 2, "Starry Night": 0, "LightShow": 4}

EFFECT_ORDER = ["Steady", "Glimmer", "Sparkle", "Starry Night", "LightShow"]


def _build_effects() -> dict[str, int]:
    effects: dict[str, int] = dict(SPECIALS)
    for index, (name, _rgb) in enumerate(COLORS):
        for effect in EFFECT_ORDER:
            if effect in COLOR_EFFECTS:
                effects[f"{name} : {effect}"] = 0x63 + 4 * index + COLOR_EFFECTS[effect]
    for index, name in enumerate(THEMES):
        for effect in EFFECT_ORDER:
            effects[f"{name} : {effect}"] = 0xBB + 5 * index + THEME_EFFECTS[effect]
    return effects


EFFECTS: dict[str, int] = _build_effects()
PROGRAM_NAMES: dict[int, str] = {value: key for key, value in EFFECTS.items()}
