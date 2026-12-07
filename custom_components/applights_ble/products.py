"""AppLights product families and their effect menus, as in the official app (AppLights 1.8.7).

The app reads the Bluetooth name and tests each pattern of NAME_PATTERNS with "contains",
in order. Each family has its own menu: a theme wheel and an effect wheel whose positions
give a program index N. The controller receives N plus an offset (97 for most families,
1 for two of them), packed by protocol.program_payload or protocol.plain_payload.

Only the Strings family was checked on real controllers. The others follow the app code.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field

from .const import EFFECTS as STRINGS_PROGRAMS

MOTOR_ON = bytes([0x93, 0xAA])
MOTOR_OFF = bytes([0x93, 0x55])


@dataclass(frozen=True)
class Effect:
    """One menu entry: program index N and, for motor products, the motor state to set."""

    index: int
    motor: bool | None = None


@dataclass(frozen=True)
class Product:
    """One product family of the app."""

    type_id: int
    model: str
    effects: dict[str, Effect] = field(default_factory=dict, compare=False)
    offset: int = 97
    # Products driven with the app's one byte command (K): in plain mode they get the
    # program byte alone. The others (L) get 01 <N + 1> in plain mode.
    single_byte: bool = False
    brightness: bool = False
    speed: bool = False
    tested: bool = False

    def program(self, effect: Effect) -> int:
        """Program byte sent in encrypted modes."""
        return (effect.index + self.offset) & 0xFF


# Effect wheels of the app.
FOUR = {"Steady": 3, "Glimmer": 1, "Sparkle": 2, "Starry Night": 0}
FADING = {"Steady": 3, "Glimmer": 1, "Flashing": 2, "Fading": 0}
EFFECT_ORDER = ["Steady", "Glimmer", "Sparkle", "Starry Night", "LightShow"]

# Theme wheels of the app.
THEMES_13 = [
    "LightShow", "Red", "Green", "Blue", "Red & Green", "Red & Blue", "Blue & Green",
    "Red, Blue & Green", "White", "Red & White", "Blue & White", "Green & White", "Red, Blue & White",
]  # fmt: skip
THEMES_15 = [
    "LightShow", "Red", "Green", "Blue", "Red, Red & Green", "Red, Red & Blue", "Blue, Blue & Green",
    "Red, Blue & Green", "White", "White & Red", "White & Blue", "White & Green", "Red, White & Blue",
    "White, Red, Green & Blue", "Red, White & Green",
]  # fmt: skip
THEMES_RGBW = [
    "LightShow", "Red", "Green", "Blue", "White", "Red & Green", "Red & Blue", "Green & Blue",
    "Red & White", "Green & White", "Blue & White", "Red, Green & Blue", "Red, Green & White",
    "Red, Blue & White", "Green, Blue & White", "Red, Green, Blue & White",
]  # fmt: skip
THEMES_HALLOWEEN = [
    "LightShow", "Green", "Orange", "Purple", "White", "Green & Orange", "Green & Purple",
    "Orange & Purple", "Green & White", "Orange & White", "Purple & White", "Green, Orange & Purple",
    "Green, Orange & White", "Green, Purple & White", "Orange, Purple & White",
    "Green, Orange, Purple & White",
]  # fmt: skip
THEMES_RGBW_CODES = [
    "Red", "Green", "Blue", "White", "RG", "RB", "GB", "RGB", "WG", "WR", "WB", "R & G", "R & B",
    "G & B", "W & R", "W & G", "W & B", "RR & GG", "RR & BB", "GG & BB", "WW & RR", "WW & GG",
    "WW & BB", "RRRR & GGGG", "RRRR & BBBB", "GGGG & BBBB", "WWWW & RRRR", "WWWW & GGGG",
    "WWWW & BBBB", "R, G & B", "RR, GG & BB", "R, G, B & W", "RR, GG, BB & WW", "WR, WG & WB",
]  # fmt: skip
COLORS_21 = [
    "Pure White", "Warm White", "Polar White", "Soft White", "Antique White", "Incandescent White",
    "Gold", "Red", "Orange", "Golden Yellow", "Acid Yellow", "Chartreuse", "Green", "Mint",
    "Turquoise", "Blue", "Royal Blue", "Lavender", "Pink", "Fuchsia", "Purple",
]  # fmt: skip
THEMES_34 = [
    "Christmas LightShow", "Rainbow Wave", "Multi", *COLORS_21, "Valentine", "St. Patrick's Day",
    "Mardi Gras", "Easter", "Independence Day", "Halloween", "Thanksgiving", "Red & White",
    "Red & Green", "White & Blue",
]  # fmt: skip
THEMES_SPOT = [
    "Christmas LightShow", "Rainbow Wave", "Color Frenzy", *COLORS_21, "Red, Green & White",
    "Warm White, Cool White & Warm White", "Aqua, Teal, Blue, Royal Blue & Purple",
    "White, Aqua, Blue & Teal", "White, Red, Pink & Chartreuse", "Pink, Red, White & Purple",
]  # fmt: skip


def _name(theme: str, effect: str) -> str:
    return f"{theme} : {effect}"


def _grid(themes: Sequence[str], wheel: dict[str, int]) -> dict[str, Effect]:
    """First theme alone (N = 0), then (t - 1) * 4 + code + 1: most menus of the app."""
    effects = {themes[0]: Effect(0)}
    for t, theme in enumerate(themes[1:], start=1):
        for effect, code in wheel.items():
            effects[_name(theme, effect)] = Effect((t - 1) * 4 + code + 1)
    return dict(sorted(effects.items(), key=lambda item: item[1].index))


def _cascade(themes: Sequence[str], *, cascade_off: bool) -> dict[str, Effect]:
    """Snowflurry menus: the effect wheel also starts or stops the motor."""
    effects = {themes[0]: Effect(0)}
    for t, theme in enumerate(themes[1:], start=1):
        base = (t - 1) * 4 + 1
        if cascade_off:
            effects[_name(theme, "Cascade off")] = Effect(base + 3, motor=False)
        effects[_name(theme, "Glimmer")] = Effect(base + 1)
        effects[_name(theme, "Sparkle")] = Effect(base + 2)
        effects[_name(theme, "Starry Night")] = Effect(base)
        effects[_name(theme, "Classic Cascade")] = Effect(base + 3, motor=True)
    return effects


def _strings() -> dict[str, Effect]:
    return {name: Effect(program - 97) for name, program in STRINGS_PROGRAMS.items()}


def _kaleidoscope_string() -> dict[str, Effect]:
    wheel = ["Steady", "Sparkle", "Glimmer", "Starry Night", "Turning", "X-Line", "LightShow"]
    return {
        _name(theme, effect): Effect(t * 7 + e)
        for t, theme in enumerate(THEMES_RGBW_CODES)
        for e, effect in enumerate(wheel)
    }


def _shooting_star() -> dict[str, Effect]:
    effects = {THEMES_34[0]: Effect(0), THEMES_34[1]: Effect(1)}
    colors = {**FOUR, "Shooting Star": 4}
    themes = {**FOUR, "LightShow": 4, "Shooting Star": 5}
    for t, theme in enumerate(THEMES_34[2:24], start=2):
        for effect, code in colors.items():
            effects[_name(theme, effect)] = Effect((t - 2) * 5 + code + 2)
    for t, theme in enumerate(THEMES_34[24:], start=24):
        for effect, code in themes.items():
            effects[_name(theme, effect)] = Effect((t - 24) * 6 + code + 112)
    return effects


def _super_spot_lights() -> dict[str, Effect]:
    effects: dict[str, Effect] = {}
    for t, theme in enumerate(THEMES_SPOT):
        if t < 24:
            effects[theme] = Effect(t)
        elif t < 26:
            effects[_name(theme, "Steady")] = Effect((t - 24) * 2 + 24)
            effects[_name(theme, "Morphing Effects")] = Effect((t - 24) * 2 + 25)
        else:
            effects[_name(theme, "Morphing Effects")] = Effect((t - 24) * 2 + 25)
    return effects


def _halloween_spot_lights() -> dict[str, Effect]:
    wheel = ["Steady", "Strobe", "Color Fading"]
    return {
        _name(color, effect): Effect(t * 3 + (2 - e))
        for t, color in enumerate(COLORS_21)
        for e, effect in enumerate(wheel)
    }


_HOME = _strings()

STRINGS = Product(1, "Strings", _HOME, single_byte=True, tested=True)
SPOT_LIGHTS = Product(2, "Spot Lights", _HOME, single_byte=True)
PATHWAY = Product(3, "Pathway", _HOME, single_byte=True)
KALEIDOSCOPE = Product(4, "Kaleidoscope", _grid(THEMES_13, FOUR), brightness=True)
SNOWFLURRY = Product(5, "Snowflurry", _cascade(THEMES_13, cascade_off=True), brightness=True)
TECH_TREE = Product(6, "Tech Tree", _HOME, single_byte=True)
DECOR = Product(7, "Decor", _HOME, single_byte=True)
KALEIDOSCOPE_12 = Product(8, "Kaleidoscope 12 Lamps", _grid(THEMES_15, FOUR))
SUPER_KALEIDOSCOPE = Product(9, "Super Kaleidoscope", _grid(THEMES_RGBW, FOUR))
SNOWFLURRY_INTERFACE = Product(10, "Snowflurry Interface", _cascade(THEMES_RGBW, cascade_off=False))
STAR_SPINNER_C = Product(11, "Star Spinner C", _grid(THEMES_RGBW, FOUR))
SUPER_FIRE = Product(12, "Super Fire", _grid(THEMES_HALLOWEEN, FADING), brightness=True)
KALEIDOSCOPE_STRING = Product(13, "Kaleidoscope String", _kaleidoscope_string(), offset=1)
SHOOTING_STAR = Product(14, "Shooting Star Icetube", _shooting_star(), offset=1)
FIRE = Product(15, "Fire", _grid(THEMES_HALLOWEEN, FADING), brightness=True)
STAR_SPINNER = Product(16, "Star Spinner", _grid(THEMES_HALLOWEEN, FADING), brightness=True)
BULB = Product(17, "Bulb", _grid(THEMES_13, FOUR), brightness=True)
SUPER_SPOT_LIGHTS = Product(18, "Super Spot Lights", _super_spot_lights(), brightness=True, speed=True)
MEGAXX = Product(19, "Megaxx", _grid(THEMES_RGBW, FOUR))
HALLOWEEN_SPOT_LIGHTS = Product(20, "Halloween Spot Lights", _halloween_spot_lights(), speed=True)

PRODUCTS: tuple[Product, ...] = (
    STRINGS, SPOT_LIGHTS, PATHWAY, KALEIDOSCOPE, SNOWFLURRY, TECH_TREE, DECOR, KALEIDOSCOPE_12,
    SUPER_KALEIDOSCOPE, SNOWFLURRY_INTERFACE, STAR_SPINNER_C, SUPER_FIRE, KALEIDOSCOPE_STRING,
    SHOOTING_STAR, FIRE, STAR_SPINNER, BULB, SUPER_SPOT_LIGHTS, MEGAXX, HALLOWEEN_SPOT_LIGHTS,
)  # fmt: skip

# (pattern, product), in the order the app tests them.
NAME_PATTERNS: tuple[tuple[str, Product], ...] = (
    ("LightShow Strings", STRINGS),
    ("Fire", FIRE),
    ("Kaleidoscope12lamps", KALEIDOSCOPE_12),
    ("Super Kaleidoscope", SUPER_KALEIDOSCOPE),
    ("Snowflurry interface", SNOWFLURRY_INTERFACE),
    ("Star SpinnerC", STAR_SPINNER_C),
    ("Super-fire", SUPER_FIRE),
    ("Kaleidoscope string", KALEIDOSCOPE_STRING),
    ("ShootingStarIcetube48", SHOOTING_STAR),
    ("LightShow 5tubetree", TECH_TREE),
    ("LightShow Decor", DECOR),
    ("LightShow Spot Lights", SPOT_LIGHTS),
    ("LightShow Pathway", PATHWAY),
    ("LightShow Kaleidoscope", KALEIDOSCOPE),
    ("LightShow Snowflakes light", SNOWFLURRY),
    ("Applights Strings", STRINGS),
    ("Applights Tech Tree", TECH_TREE),
    ("Applights Decor", DECOR),
    ("Applights Spot Lights", SPOT_LIGHTS),
    ("Applights Pathway", PATHWAY),
    ("Applights Kaleidoscope", KALEIDOSCOPE),
    ("Applights Snowflurry", SNOWFLURRY),
    ("Star Spinner", STAR_SPINNER),
    ("Bulb", BULB),
    ("SuperSpotLights", SUPER_SPOT_LIGHTS),
    ("Megaxx", MEGAXX),
    ("HalloweenSpotLights", HALLOWEEN_SPOT_LIGHTS),
    ("SnowFlurryTM", SNOWFLURRY),
)

# The older "LightShow" range may talk without encryption (security mode 1 of the app).
LIGHTSHOW_PREFIX = "LightShow"


def product_from_name(name: str | None) -> Product | None:
    """Return the product family for a Bluetooth name, or None if the app would ignore it."""
    if not name:
        return None
    for pattern, product in NAME_PATTERNS:
        if pattern in name:
            return product
    return None


def is_lightshow_name(name: str | None) -> bool:
    """Return True for the older LightShow range, which may use the plain protocol."""
    return name is not None and LIGHTSHOW_PREFIX in name
