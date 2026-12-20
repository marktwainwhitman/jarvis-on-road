"""Tests para la reconexión automática del lector OBD-II."""

import csv
import sqlite3
import threading
from unittest.mock import patch

import pytest
import time

import src.obd2.reader as reader_module
from src.obd2.connector import PIDReading
from src.obd2.reader import OBD2Reader
from src.obd2.csv_logger import CSVLogger
from src.storage.history import HistoryStore


class FakeConnection:
    def __init__(self, connected=True, rpm=42.0):
        self._connected = connected
        self._rpm = rpm
        self.closed = False

    def is_connected(self):
        return self._connected

    def query(self, pid_name):
        return self._rpm if pid_name == "RPM" else 42

    def query_pid(self, pid_name):
        value = self._rpm if pid_name == "RPM" else 42.0
        return PIDReading(
            pid=pid_name,
            value=value,
            unit=None,
            status="ZERO" if value == 0 else "VALID",
            raw_value=f"FAKE:{pid_name}",
            ecu="FAKE",
        )

    def close(self):
        self.closed = True

    def status(self):
        return {"connected": self._connected, "port": "FAKE", "pids": []}

    def get_dtcs(self):
        return []

    def protocol_name(self):
        return "FAKE"

    def ecu_address(self):
        return "FAKE"


def test_reader_without_connection_has_default_status():
    reader = OBD2Reader.__new__(OBD2Reader)  # evita __init__ para no tocar SETTINGS/threads
    reader._connection = None
    reader._conn_lock = threading.Lock()
    reader._pids = ["RPM"]
    status = reader.get_status()
    assert status["connected"] is False


def _patch_reader(reader):
    # Asegura los campos internos que __init__ normalmente inicializa, para
    # poder instanciar OBD2Reader(connection=None) sin tocar SETTINGS.
    reader._lock = threading.Lock()
    reader._conn_lock = threading.Lock()
    reader._consecutive_failures = 0
    return reader


def test_try_connect_creates_connection_on_success(monkeypatch):
    fake_conn = FakeConnection()
    monkeypatch.setattr(reader_module, "create_obd_connection", lambda *a, **k: fake_conn)

    reader = _patch_reader(OBD2Reader(connection=None))
    reader._manage_connection = True
    reader._reconnect_interval = 0  # sin límite de tasa para el test
    reader._max_reconnect_interval = 10000
    reader._last_connect_attempt = 0.0

    reader._try_connect()

    assert reader._connection is fake_conn


def test_try_connect_keeps_existing_connected_connection(monkeypatch):
    fake_conn = FakeConnection(connected=True)
    reader = _patch_reader(OBD2Reader(connection=None))
    reader._manage_connection = True
    reader._connection = fake_conn

    def _create(*a, **k):
        raise AssertionError("no debe recrear una conexión que sigue activa")

    monkeypatch.setattr(reader_module, "create_obd_connection", _create)

    reader._try_connect()

    assert reader._connection is fake_conn
    assert fake_conn.closed is False


def test_try_connect_discards_connection_that_did_not_connect(monkeypatch):
    fake_conn = FakeConnection(connected=False)
    monkeypatch.setattr(
        reader_module, "create_obd_connection", lambda *a, **k: fake_conn
    )

    reader = _patch_reader(OBD2Reader(connection=None))
    reader._manage_connection = True
    reader._reconnect_interval = 0
    reader._max_reconnect_interval = 10000
    reader._last_connect_attempt = 0.0

    reader._try_connect()

    assert reader._connection is None
    assert fake_conn.closed is True
    assert reader._consecutive_failures == 1


def test_try_connect_keeps_connection_none_on_failure(monkeypatch):
    def _raise(*a, **k):
        raise RuntimeError("adaptador no disponible")

    monkeypatch.setattr(reader_module, "create_obd_connection", _raise)

    reader = _patch_reader(OBD2Reader(connection=None))
    reader._manage_connection = True
    reader._reconnect_interval = 0
    reader._max_reconnect_interval = 10000
    reader._last_connect_attempt = 0.0

    reader._try_connect()

    assert reader._connection is None


def test_try_connect_respects_backoff_interval(monkeypatch):
    calls = []

    def _create(*a, **k):
        calls.append(1)
        return FakeConnection()

    monkeypatch.setattr(reader_module, "create_obd_connection", _create)

    reader = _patch_reader(OBD2Reader(connection=None))
    reader._manage_connection = True
    reader._reconnect_interval = 1000  # muy largo, para forzar el rate-limit
    reader._max_reconnect_interval = 10000
    reader._last_connect_attempt = 0.0
    reader._connection = None

    reader._try_connect()
    reader._try_connect()

    assert len(calls) == 1


def test_backoff_increases_after_consecutive_failures(monkeypatch):
    def _create(*a, **k):
        raise RuntimeError("adaptador no disponible")

    monkeypatch.setattr(reader_module, "create_obd_connection", _create)

    reader = _patch_reader(OBD2Reader(connection=None))
    reader._manage_connection = True
    reader._reconnect_interval = 1.0
    reader._max_reconnect_interval = 10.0
    reader._last_connect_attempt = 0.0
    reader._connection = None

    reader._try_connect()  # fallo 1
    reader._try_connect()  # debe respetar backoff corto todavia
    first_backoff = min(
        reader._reconnect_interval * (2 ** max(0, reader._consecutive_failures - 1)),
        reader._max_reconnect_interval,
    )
    assert first_backoff >= reader._reconnect_interval

    # Simulamos que ha pasado suficiente tiempo para el siguiente intento
    reader._last_connect_attempt = time.time() - first_backoff - 0.1
    reader._try_connect()  # fallo 2 -> backoff mayor
    second_backoff = min(
        reader._reconnect_interval * (2 ** max(0, reader._consecutive_failures - 1)),
        reader._max_reconnect_interval,
    )
    assert second_backoff >= first_backoff


def test_success_resets_backoff(monkeypatch):
    monkeypatch.setattr(reader_module, "create_obd_connection", lambda *a, **k: FakeConnection())

    reader = _patch_reader(OBD2Reader(connection=None))
    reader._manage_connection = True
    reader._consecutive_failures = 3
    reader._reconnect_interval = 0
    reader._max_reconnect_interval = 10000
    reader._last_connect_attempt = 0.0
    reader._connection = None

    reader._try_connect()

    assert reader._consecutive_failures == 0
    assert reader._connection is not None


def test_injected_connection_is_not_auto_managed(monkeypatch):
    fake_conn = FakeConnection(connected=False)
    reader = OBD2Reader(connection=fake_conn)

    def _create(*a, **k):
        raise AssertionError("no debería llamarse a create_connection con conexión inyectada")

    monkeypatch.setattr(reader_module, "create_obd_connection", _create)

    reader._try_connect()  # no debe intentar crear ni fallar

    assert reader._connection is fake_conn


def test_get_status_is_safe_without_connection():
    reader = _patch_reader(OBD2Reader(connection=None))
    reader._manage_connection = True
    reader._connection = None
    reader._pids = ["RPM", "SPEED"]
    status = reader.get_status()
    assert status["connected"] is False
    assert status["port"] == reader_module.SETTINGS.obd_port
    assert status["pids"] == ["RPM", "SPEED"]


def test_disconnected_sample_does_not_query_or_emit_csv_readings():
    fake_conn = FakeConnection(connected=False)
    captured = []
    reader = _patch_reader(
        OBD2Reader(connection=fake_conn, on_readings=captured.append)
    )
    reader._pids = ["RPM", "SPEED"]
    reader._latest_data = {"dtcs": []}

    sample = reader._read_sample_locked()

    assert sample == {"connected": False, "dtcs": []}
    assert captured == []


def test_read_sample_calls_on_readings_callback():
    fake_conn = FakeConnection(connected=True)
    captured = []

    reader = _patch_reader(
        OBD2Reader(connection=fake_conn, on_readings=captured.append)
    )
    reader._pids = ["RPM", "SPEED"]
    reader._dtc_interval = 1000.0
    reader._last_dtc_read = time.time()

    sample = reader._read_sample_locked()

    assert sample["connected"] is True
    assert sample["RPM"] == 42
    assert sample["SPEED"] == 42
    assert len(captured) == 1
    assert {r.pid for r in captured[0]} == {"RPM", "SPEED"}


# ---------------------------------------------------------------------------

# Almacenamiento común a CSV y SQLite, con el panel en vivo independiente.


@pytest.mark.parametrize("rpm", [None, -1, float("nan"), float("inf"), False, "0"])
def test_invalid_rpm_pauses_without_reporting_stop(rpm):
    csv_rows, samples = [], []
    reader = OBD2Reader(FakeConnection(rpm=rpm), samples.append, csv_rows.append)
    reader._pids = ["RPM", "SPEED", "CONTROL_MODULE_VOLTAGE"]
    live = reader._read_sample_locked()
    assert live["_engine_state"] == "unknown"
    assert live["SPEED"] == 42
    assert csv_rows == []
    assert not set(reader._pids).intersection(samples[0])


def test_invalid_status_even_if_adapter_returns_zero():
    conn = FakeConnection()
    conn.query_pid = lambda pid: PIDReading(pid, 0, None, "COMMUNICATION_ERROR", None, None)
    reader = OBD2Reader(conn)
    reader._pids = ["RPM"]
    assert reader._read_sample_locked()["_engine_state"] == "unknown"


def test_start_stop_persisted_files(tmp_path):
    db = tmp_path / "test.db"
    history = HistoryStore(str(db), flush_interval=1000)
    conn = FakeConnection()
    conn.get_dtcs = lambda: [("P0123", "Test")]
    logger = CSVLogger(tmp_path)
    reader = OBD2Reader(conn, history.record, logger.write)
    voltage = "CONTROL_MODULE_VOLTAGE"
    reader._pids = ["RPM", "SPEED", "COOLANT_TEMP", voltage]
    reader._dtc_interval = 0
    history.start()
    try:
        # Contacto, arranque, señal perdida, recuperación, Start-Stop y rearranque.
        for second, rpm in [(0, 0), (1, 0), (2, 850), (3, None), (4, 900),
                            (5, 0), (59, 0), (60, 0), (61, 0), (62, 800)]:
            conn._rpm = rpm
            with patch.object(reader_module, "time", wraps=time) as clock:
                clock.monotonic.return_value = second
                sample = reader._read_sample_locked()
            assert sample["RPM"] == rpm
            assert sample["COOLANT_TEMP"] == 42
    finally:
        history.stop()
        logger.close()

    with sqlite3.connect(db) as sql:
        rows = sql.execute("SELECT pid, value FROM readings ORDER BY id").fetchall()
        events = sql.execute("SELECT code FROM events WHERE type='engine' ORDER BY id").fetchall()
        assert sql.execute("SELECT count(*) FROM events WHERE type='dtc'").fetchone() == (1,)
    sql.close()
    assert events == [("stopped",), ("running",), ("stopped",), ("running",)]
    csv_rows = []
    for path in sorted(tmp_path.glob("*.csv")):
        with path.open(encoding="utf-8-sig", newline="") as stream:
            csv_rows.extend((row["pid"], float(row["value"])) for row in csv.DictReader(stream))
    assert csv_rows == rows
    assert [value for pid, value in rows if pid == "RPM"] == [850, 900, 800]
    assert [pid for pid, _ in rows] == [voltage] + reader._pids * 2 + [voltage] + reader._pids


def test_stopped_without_voltage_keeps_only_events():
    csv_rows, samples = [], []
    reader = OBD2Reader(FakeConnection(rpm=0), samples.append, csv_rows.append)
    reader._pids = ["RPM", "SPEED"]
    reader._read_sample_locked()
    assert csv_rows == []
    assert samples == [{"connected": True, "dtcs": [], "_engine_state": "stopped"}]
