import json
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from src.storage.engine import Engine, deviation
from src.storage.history import HistoryStore
from src.web.server import create_app


def test_cold_start_and_warm_idle(tmp_path):
    store = HistoryStore(str(tmp_path / "engine.db"), flush_interval=3600)
    store.start()

    def sample(t, state="running", temp=85, rpm=800, volts=14):
        with patch("src.storage.trips.time") as clock:
            clock.monotonic.return_value = t
            store.record(dict(_engine_state=state, RPM=rpm, SPEED=0, COOLANT_TEMP=temp,
                              CONTROL_MODULE_VOLTAGE=volts, SHORT_FUEL_TRIM_1=3,
                              CATALYST_TEMP_B1S1=450, O2_S1_WR_CURRENT=-0.2, O2_B1S2=.5))

    try:
        sample(0, "stopped", 21, 0, 12.2)
        sample(1, temp=21, volts=11.9)
        sample(20, temp=55, volts=10)
        sample(40, temp=70)
        for t in range(60, 85):
            sample(t, rpm=800 + 10 * (-1)**t)
        sample(85, "stopped", rpm=0)
        sample(86, volts=9)
        store._flush()
        with TestClient(create_app(MagicMock(), history_store=store)) as client:
            assert client.get("/api/obd/engine-health?band=7").status_code == 422
            d = client.get("/api/obd/engine-health?band=idle").json()
        metrics = d["metrics"]
        assert metrics["voltage"]["points"][0]["value"] == 11.9
        assert metrics["warmup"]["points"][0]["value"] == 59
        assert metrics["idle"]["points"][0]["value"] == pytest.approx(10)
        assert metrics["front"]["points"][0]["value"] == -.2
        assert metrics["rear"]["points"][0]["samples"] == 20
        assert metrics["catalyst"]["points"][0]["value"] == 450
        assert store.engine_report("1")["metrics"]["short"]["count"] == 0
        store.clear()
        assert store.engine_report("idle")["metrics"]["idle"]["count"] == 0
    finally:
        store.stop()


def test_no_false_start_or_temperature_after_gap():
    for runtime in (None, 450):
        e = Engine()
        e.observe(dict(RUN_TIME=runtime, COOLANT_TEMP=20, CONTROL_MODULE_VOLTAGE=14), 0)
        e.observe(dict(COOLANT_TEMP=80), 10)
        assert "voltage" not in e.data and "warmup" not in e.data
    e = Engine()
    e.observe(dict(RUN_TIME=2, COOLANT_TEMP=25), 0)
    resumed = Engine(e.dump())
    resumed.observe(dict(COOLANT_TEMP=85), 50)
    assert "warmup" not in resumed.data


def test_personal_baseline_resists_one_outlier():
    def result(values):
        return deviation([{"value": v} for v in values], "voltage")
    assert not result([10]*3 + [12]*7)["flag"]
    assert not result([9] + [12]*10)["flag"]
    assert result([11]*3 + [12]*8)["flag"]
    assert not result([13]*3 + [12]*8)["flag"]


def test_trips_compared_by_context(tmp_path):
    store = HistoryStore(str(tmp_path / "test.db"), flush_interval=3600)
    store.start()
    try:
        conn = store._write_conn
        for i in range(12):
            d = Engine().data
            d.update(initial=30 if i == 2 else 10, warmup=500 if i >= 9 else 300,
                     bands={"2": {"long": [20, 7 if i >= 9 else 1, 0]}})
            conn.execute("""INSERT INTO trips
              (boot,started,start_tick,duration,distance,measured,idle,status,
               engine_health,ecu_start_km,ecu_end_km,ecu_start_l,ecu_end_l,ecu_tick)
              VALUES (?,?,0,600,10,600,0,'finished',?,100,110,0,?,600)""",
                         (str(i), i, json.dumps(d), .8 if i >= 9 else .6))
        conn.commit()
        data = store.engine_report("1")
        assert data["alerts"]["2"] == ["long"]
        assert data["metrics"]["warmup"]["baseline_count"] == 8
        assert data["metrics"]["warmup"]["flag"]
        assert data["metrics"]["fuel"]["reference"] == pytest.approx(6)
        assert data["metrics"]["fuel"]["flag"]
    finally:
        store.stop()
