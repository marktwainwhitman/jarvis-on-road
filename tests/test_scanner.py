import json
from pathlib import Path
from struct import pack
from types import SimpleNamespace
from unittest.mock import patch

from obd.protocols import ECU

from scripts.import_scanner import parse
from src.obd2.obfcm import decode, read
from src.storage.history import HistoryStore


def packet(*values):
    return SimpleNamespace(data=bytes.fromhex("49 17 01") + pack(">4I", *values), ecu=ECU.ENGINE)


def test_scanner_report_and_obd_command():
    report = json.loads((Path(__file__).parents[1] / "src/web/static/scanner.json").read_bytes())
    assert report["lifetime"]["propulsion_s"] == 699452
    assert report["lifetime"]["city_s"] == 328697
    assert len(report["modules"]) == 10

    def query(command, force):
        assert force and command.command == b"0917"
        return command([packet(27412, 87433, 17569, 61267)])

    data = read(SimpleNamespace(query=query))
    for key in ("km", "litres"):
        assert data[key] == report["lifetime"][key]
        assert data["recent_" + key] == report["recent"][key]


def test_import_excludes_identifiers():
    source = """VIN: PRIVATE
Distancia total recorrida (reciente) [km]: 1,2000000003
Distancia total recorrida (acumulada) [km]: 12
Total de combustible consumido (reciente) [litros]: 0,10
Consumo total de combustible (vida útil) [litros]: 1
--------------------
Dashboard
ECU serial number: PRIVATE
Manufacturer spare part number: ABC123
"""
    report = parse(source)
    assert "PRIVATE" not in str(report)
    assert report["recent"]["km"] == 1.2


def test_reject_invalid_counters():
    assert decode([]) is None
    assert decode([packet(10, 5, 1, 1)]) is None
    assert decode([packet(10, 100, 1, 0xffffffff)]) is None
    msg = packet(10, 100, 1, 70)
    msg.data = msg.data[:-1]
    assert decode([msg]) is None


def test_trip_counters_and_resets(tmp_path):
    store = HistoryStore(str(tmp_path / "test.db"), flush_interval=600)
    store.start()
    try:
        for tick, km, fuel in [(0, 8743.3, 612.67), (60, 8744.3, 612.74),
                               (61, 10, 1), (62, 9000, 620)]:
            with patch("src.storage.trips.time") as clock:
                clock.monotonic.return_value = tick
                store.record({"_engine_state": "running", "_obfcm": {"km": km, "litres": fuel}})
        store._flush()
        trip, = store.get_trips()
        assert trip["ecu_km"] == 1 and trip["fuel_l"] == 0.07
        with patch("src.storage.trips.time") as clock:
            clock.monotonic.return_value = 90
            store.record({"_engine_state": "running"})
        store._flush()
        assert store.get_trips()[0]["fuel_l"] is None
    finally:
        store.stop()
