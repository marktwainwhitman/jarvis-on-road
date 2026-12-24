import time
from unittest.mock import patch

import pytest

from src.storage.history import HistoryStore
from src.storage.mileage import Mileage


@pytest.fixture
def store(tmp_path):
    history = HistoryStore(str(tmp_path / "test.db"), flush_interval=3600)
    history.start()
    yield history
    history.stop()


def test_weighted_across_stops_missing_and_restart(store):
    def sample(tick, speed, temp):
        with patch("src.storage.trips.time") as clock:
            clock.monotonic.return_value = tick
            store.record({"_engine_state": "running", "SPEED": speed, "COOLANT_TEMP": temp})

    sample(0, 36, 80)
    sample(10, 36, 80)
    sample(11, None, 130)
    sample(12, 108, 100)
    sample(22, 108, 100)
    sample(33, 0, 90)
    sample(40, 0, 90)
    store._flush()
    store._mileage = Mileage(store._write_conn)
    sample(100, 36, 70)
    sample(110, 36, 70)
    store._flush()
    totals = store.get_trends("COOLANT_TEMP")["totals"]
    assert totals["moving"]["avg"] == pytest.approx(90)
    assert totals["moving"]["weight"] == pytest.approx(0.5)
    assert totals["moving"]["max"] == 100
    assert totals["idle"]["avg"] == 90
    assert totals["idle"]["weight"] == 7
    store.clear()
    assert store.get_trends("COOLANT_TEMP")["blocks"] == []


def test_crossing_boundary(store):
    meter = store._mileage
    meter.km = 999.95
    meter.record({"RPM": 1000}, 0, 0)
    meter.record({"RPM": 1000}, .2, 0)
    store._buffer.append((1, "RPM", 1000))
    store._flush()
    result = store.get_trends("RPM")
    later, earlier = result["blocks"]
    assert earlier["end"] == later["start"] == 1000
    assert later["moving"]["weight"] == pytest.approx(.15)
    assert result["totals"]["moving"]["weight"] == pytest.approx(.2)


def test_archive_is_weighted_and_atomic(store):
    conn = store._write_conn
    old = (int(time.time()) // 86400 - 120) * 86400
    conn.executemany("INSERT INTO readings(ts,pid,value) VALUES (?, 'RPM', ?)",
                     [(old, 1000)] * 3 + [(old + 3600, 3000)])
    conn.execute("INSERT INTO events(id,ts,type,code) VALUES(1,?,'dtc','P1234')", (old,))
    conn.execute("INSERT INTO events(id,ts,type) VALUES(250001,?,'engine')", (old,))
    conn.commit()
    conn.execute("""CREATE TRIGGER reject BEFORE INSERT ON monthly_stats
                  BEGIN SELECT RAISE(ABORT,'test'); END""")
    store._purge_old_readings()
    assert len(store.get_readings("RPM", 0)) == 4
    conn.execute("DROP TRIGGER reject")
    store._purge_old_readings()
    store._purge_old_readings()
    assert store.get_readings("RPM", 0) == []
    summary, = store.get_trends("RPM")["monthly"]
    assert summary["count"] == 4 and summary["avg"] == 1500
    assert summary["min"] == 1000 and summary["max"] == 3000
    event, = store.archived_events()
    assert event["code"] == "P1234" and event["occurrences"] == 1


@pytest.mark.parametrize("start,end", [(40, 60), (60, 40)])
def test_split_speed_and_distance(store, start, end):
    meter = store._mileage
    meter.km = 999.95
    meter.record({"SPEED": start, "RPM": 1000}, 0, 0)
    meter.record({"SPEED": end, "RPM": 2000}, 0.1, 0)
    store._buffer.append((1, "RPM", 1000))
    store._flush()
    data = store.get_trends("RPM")
    assert len(data["blocks"]) == 2
    totals = data["totals"]
    assert totals["speed_1"]["weight"] == pytest.approx(.045)
    assert totals["speed_2"]["weight"] == pytest.approx(.055)
    assert totals["moving"]["sum"] == pytest.approx(
        totals["speed_1"]["sum"] + totals["speed_2"]["sum"])


def test_all_speed_boundaries_and_idle(store):
    meter = store._mileage
    for i, speed in enumerate([1, 30, 50, 80, 100, 120]):
        meter.record({"SPEED": speed}, 0, 0)
        meter.record({"SPEED": speed}, .1, 0)
        assert meter.metrics["SPEED"][f"speed_{i}"]["weight"] == pytest.approx(.1)
    meter.record({"SPEED": 0}, 0, 0)
    meter.record({"SPEED": 0}, 0, 10)
    assert meter.metrics["SPEED"]["idle"]["weight"] == 10
    assert meter.metrics["SPEED"]["moving"]["weight"] == pytest.approx(.6)
