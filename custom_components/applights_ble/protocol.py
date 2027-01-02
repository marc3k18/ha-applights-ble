"""AppLights packet format (pure functions, no radio).

Matches the official app (AppLights 1.8.7) and was verified on real controllers.
"""

SERVICE_UUID = "0000fff0-0000-1000-8000-00805f9b34fb"
WRITE_UUID = "0000fff1-0000-1000-8000-00805f9b34fb"
VERSION_UUID = "0000fff6-0000-1000-8000-00805f9b34fb"
NOTIFY_UUIDS = (
    "0000fff1-0000-1000-8000-00805f9b34fb",
    "0000fff7-0000-1000-8000-00805f9b34fb",
)

LOGIN_ACCEPTED = bytes([0x37, 0xA5])
LOGIN_REJECTED = bytes([0x37, 0x5A])


def mac_bytes(address: str) -> bytes:
    """Return the six bytes of a Bluetooth address such as AA:BB:CC:DD:EE:FF."""
    parts = address.split(":")
    if len(parts) != 6:
        raise ValueError("Invalid Bluetooth address")
    return bytes(int(part, 16) for part in parts)


def advertisement_marker(address: str) -> int:
    """Marker byte of the advertisement (the app uses signed Java short arithmetic)."""
    m = mac_bytes(address)

    def short(value: int) -> int:
        return ((value + 32768) % 65536) - 32768

    value = short(short(short(m[0] * m[2]) + short(m[3] * m[5])) - short(m[1] * m[4]))
    return (1 - int(value / 2)) & 255


def challenge_block(manufacturer_data: dict[int, bytes], address: str) -> bytes | None:
    """Return the six anti-replay bytes (mode 3) of the advertisement, else None (mode 2).

    The controller picks new ones from one connection to the next.
    """
    marker = advertisement_marker(address)
    for data in manufacturer_data.values():
        if len(data) == 11 and data[4] == marker:
            return bytes(data[5:])
    return None


def challenge_from_manufacturer_data(manufacturer_data: dict[int, bytes], address: str) -> int | None:
    """Anti-replay byte (mode 3) when the advertisement carries one, else None (mode 2)."""
    if (block := challenge_block(manufacturer_data, address)) is None:
        return None
    return block[(advertisement_marker(address) ^ block[0]) % 6]


def is_applights_advertisement(manufacturer_data: dict[int, bytes], address: str) -> bool:
    """Return True if the manufacturer data carries the AppLights marker for this address."""
    marker = advertisement_marker(address)
    return any(len(d) >= 5 and d[4] == marker for d in manufacturer_data.values())


def transform(payload: bytes, address: str, challenge: int | None) -> bytes:
    """Scramble or unscramble a packet (the same XOR works both ways)."""
    key = mac_bytes(address)
    if key[-1] & 1:
        key = key[::-1]
    extra = challenge or 0
    return bytes(value ^ key[i % 6] ^ extra for i, value in enumerate(payload))


def login_payload(password: str) -> bytes:
    """Build the login packet for a 1 to 8 byte password."""
    encoded = password.encode("utf-8")
    if not 1 <= len(encoded) <= 8:
        raise ValueError("The password must be 1 to 8 bytes long")
    return bytes([0x73]) + bytes(b ^ 0xA5 for b in encoded + bytes([len(encoded)]))


def program_payload(program: int) -> bytes:
    """Same as the app: signed Java byte, each nibble ORed with 0xA0."""
    if not 0 <= program <= 255:
        raise ValueError("Program out of range")
    signed = program - 256 if program > 127 else program
    return bytes([0x67, ((signed >> 4) | 0xA0) & 0xFF, (program & 0x0F) | 0xA0, 0x00])


# Plain mode (security mode 1 of the app): older "LightShow" controllers, no encryption.
PLAIN_LOGIN = bytes([0xF1, 0x04]) + b"0000"
PLAIN_LOGIN_ACCEPTED = bytes([0xF1, 0x00])
SECURE_MARKER = b"BTM2"


def plain_payload(program: int, *, single_byte: bool, offset: int = 97) -> bytes:
    """Program command of the plain mode.

    Products driven with the app's one byte command get the program byte alone. The others
    get 01 followed by the menu index plus one, 00 to turn on and FF to turn off.
    """
    if not 0 <= program <= 255:
        raise ValueError("Program out of range")
    if single_byte:
        return bytes([program])
    if program == 0xFF:
        return bytes([0x01, 0xFF])
    if program == 0x60:
        return bytes([0x01, 0x00])
    return bytes([0x01, (program - offset + 1) & 0xFF])


def brightness_payload(percent: int) -> bytes:
    """Brightness of the app: 11 to 100."""
    return bytes([0x98, max(11, min(100, percent))])


def speed_payload(speed: int) -> bytes:
    """Speed of the app: 1 (slow) to 10 (fast)."""
    return bytes([0x9E, max(1, min(10, speed))])
