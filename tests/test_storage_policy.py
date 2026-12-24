import sqlite3
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.config import SETTINGS
from src.obd2.connector import PIDReading
from src.obd2.csv_logger import CSVLogger
from src.obd2.reader import OBD2Reader
from src.obd2.sampling import Sampler, SECONDS
from src.storage.history import HistoryStore
from src.web.server import create_app


def reading(pid, value):
    return PIDReading(pid, value, None, "VALID", None, None)


def test_all_periods_and_alert_override():
    assert set(SETTINGS.pids) <= SECONDS.keys()
    for pid, period in SECONDS.items():
        sampler = Sampler()
        data = [reading(pid, 90)]
        assert sampler.select(data, {pid: 90}, 0)
        assert not sampler.select(data, {pid: 90}, period - 0.1)
        assert sampler.select(data, {pid: 90}, period)
    sampler = Sampler()
    for tick, temp in enumerate((90, 130, 90)):
        assert sampler.select([reading("COOLANT_TEMP", temp)], {"COOLANT_TEMP": temp}, tick)


def test_unsampled_speed_and_clear(tmp_path):
    store = HistoryStore(str(tmp_path / "test.db"), flush_interval=3600)
    store.start()
    csv = CSVLogger(tmp_path)
    reader = OBD2Reader(on_sample=store.record, on_readings=csv.write)
    def record(tick):
        with patch("time.monotonic", return_value=tick):
            reader._persist({"RPM": 900, "SPEED": 36, "_engine_state": "running", "dtcs": []},
                            [reading("RPM", 900), reading("SPEED", 36)])
    try:
        record(0)
        record(1)
        store._flush()
        assert len(store.get_readings("RPM", 0)) == 1
        assert store.get_trips()[0]["distance"] == 0.01
        record(11)
        store._rollup_hour(int(time.time()) // 3600)
        other = tmp_path / "2024-01-01.csv"
        other.write_text("unrelated")
        with TestClient(create_app(reader, history_store=store, csv_logger=csv)) as client:
            for origin, word, result in [("http://other", "BORRAR", "denied"),
                                         ("http://testserver", "no", "denied"),
                                         ("http://testserver", "BORRAR", "cleared")]:
                with client.websocket_connect("/ws", headers={"origin": origin}) as ws:
                    ws.receive_json()
                    ws.send_json({"action": "clear_history", "confirm": True, "confirmation": word})
                    assert ws.receive_json()["result"] == result
                    assert bool(store.get_trips()) == (result == "denied")
        store._flush()
        for table in ("readings", "events", "hourly_stats", "trips"):
            assert store._write_conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        assert list(tmp_path.glob("*.csv")) == [other]
        record(12)
        store._flush()
        assert len(store.get_readings("RPM", 0)) == 1
        assert store.get_trips()[0]["duration"] == 0
    finally:
        csv.close()
        store.stop()


def test_daily_rotation_and_short_drives(tmp_path):
    today = datetime.now(timezone.utc).date()
    with CSVLogger(tmp_path) as csv:
        csv.write([reading("RPM", 900)])
        path = csv._current_path
    old = path.rename(tmp_path / f"{today - timedelta(days=7)}.csv")
    CSVLogger(tmp_path).close()
    assert not old.exists()
    db = str(tmp_path / "history.db")
    store = HistoryStore(db)
    store.start()
    store.stop()
    hour = int(time.time()) // 3600 - 1
    conn = sqlite3.connect(db)
    conn.executemany("INSERT INTO readings(ts,pid,value) VALUES (?, ?, ?)",
                     [(hour * 3600, "RPM", 900), (hour * 3600 - 32 * 86400, "RPM", 850)])
    conn.commit()
    conn.close()
    store = HistoryStore(db)
    store.start()
    try:
        assert len(store.get_readings("RPM", 0)) == 1
        assert store.get_hourly_stats("RPM", hour * 3600)[0]["avg"] == 900
    finally:
        store.stop()
