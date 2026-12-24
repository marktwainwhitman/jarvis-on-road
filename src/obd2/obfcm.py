"""Contadores de operación del vehículo, servicio 09, InfoType 17."""
from struct import unpack


def decode(messages):
    for message in messages:
        data = bytes(message.data)
        if len(data) != 19 or data[:3] != bytes.fromhex("49 17 01"):
            continue
        recent, total, fuel, lifetime = unpack(">4I", data[3:])
        if not (0 < total < 0xffffffff and 0 <= lifetime < 0xffffffff):
            continue
        if recent != 0xffffffff and recent > total:
            continue
        if fuel != 0xffffffff and fuel > lifetime:
            continue
        if not 1 <= lifetime * 10 / total <= 50:
            continue
        return {"km": total / 10, "litres": lifetime / 100,
                "recent_km": None if recent == 0xffffffff else recent / 10,
                "recent_litres": None if fuel == 0xffffffff else fuel / 100}
    return None


def read(connection):
    from obd import OBDCommand
    from obd.protocols import ECU

    # Longitud libre para detectar tramas truncadas antes de cualquier relleno.
    command = OBDCommand("OBFCM", "Distance and fuel", b"0917", 0, decode, ECU.ENGINE, False)
    return connection.query(command, force=True).value
