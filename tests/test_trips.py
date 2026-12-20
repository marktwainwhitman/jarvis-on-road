from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from unittest.mock import MagicMock

from src.storage.history import HistoryStore
from src.web.server import create_app


def open_store(path, boot):
    with patch("src.storage.trips.boot_id", return_value=boot):
        store = HistoryStore(str(path), flush_interval=3600)
        store.start()
        return store


def record(store, tick, speed=36, state="running"):
    with patch("src.storage.trips.time") as clock:
        clock.monotonic.return_value = tick
        data = {"_engine_state": state}
        if state == "running":
            data.update(SPEED=speed, RPM=900, COOLANT_TEMP=85)
        store.record(data)


def test_trip_start_stop_and_api(tmp_path):
    store = open_store(tmp_path / "test.db", "one")
    try:
        record(store, 0, state="stopped")
        store._flush()
        assert store.get_trips() == []
        record(store, 1)
        record(store, 6)
        record(store, 7, state="stopped")
        record(store, 40, state="stopped")
        store._flush()
        assert store.get_trips()[0]["status"] == "paused"
        record(store, 50, 0)
        record(store, 55, 0)
        store._flush()
        with TestClient(create_app(MagicMock(), history_store=store)) as client:
            response = client.get("/api/obd/trips")
            assert response.status_code == 200
            trip, = response.json()
            assert client.get("/api/obd/trips?limit=101").status_code == 422
        assert trip["duration"] == 54
        assert trip["distance"] == pytest.approx(0.05)
        assert trip["avg_speed"] == 18
        assert trip["idle"] == 5
        assert trip["max_rpm"] == 900
        assert trip["max_speed"] == 36
        assert trip["max_coolant"] == 85
    finally:
        store.stop()
    assert store.get_trips()[0]["status"] == "finished"


def test_recover_last_commit_and_page_by_id(tmp_path):
    path = tmp_path / "test.db"
    first = open_store(path, "one")
    record(first, 1)
    record(first, 6)
    first._flush()
    record(first, 10)
    # Simula un corte sin ejecutar el cierre normal del historial.
    first._stop_event.set()
    first._thread.join()
    first._write_conn.close()
    second = open_store(path, "two")
    try:
        record(second, 1)
        second._flush()
        current, = second.get_trips(limit=1)
        old, = second.get_trips(before=current["id"])
        assert old["status"] == "recovered"
        assert old["duration"] == 5
        assert current["distance"] is None
    finally:
        second.stop()


def test_same_boot_no_distance_across_gaps(tmp_path):
    path = tmp_path / "test.db"
    store = open_store(path, "same")
    record(store, 0)
    record(store, 5)
    store.stop()
    store = open_store(path, "same")
    try:
        record(store, 8)
        record(store, 9, state="disconnected")
        record(store, 10)
        record(store, 30)
        record(store, 31, None)
        record(store, 32)
        record(store, 34, 72)
        store._flush()
        trip, = store.get_trips()
        assert trip["distance"] == pytest.approx(0.08)
        assert trip["measured"] == 7
        assert trip["duration"] == 34
    finally:
        store.stop()
