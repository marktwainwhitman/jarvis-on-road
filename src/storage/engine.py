"""Indicadores personales por viaje. Los umbrales son heurísticos, no de taller."""
import json
import math
from bisect import bisect_right
from statistics import median

from src.config import SETTINGS

BANDS = (30, 50, 80, 100, 120)
SENSORS = {
    "short": "SHORT_FUEL_TRIM_1", "long": "LONG_FUEL_TRIM_1",
    "catalyst": "CATALYST_TEMP_B1S1", "front": "O2_S1_WR_CURRENT", "rear": "O2_B1S2",
}
# Cambio mínimo para destacar, además del criterio de dispersión robusta.
FLOORS = {"voltage": .5, "warmup": 90, "idle": 25, "short": 4, "long": 4,
          "fuel": 1, "catalyst": 80, "front": .3, "rear": .15}


def valid(value):
    return type(value) in (float, int) and math.isfinite(value)


def add(stats, key, value):
    if valid(value):
        row = stats.setdefault(key, [0, 0., 0.])
        row[0] += 1
        delta = value - row[1]
        row[1] += delta / row[0]
        row[2] += delta * (value - row[1])


class Engine:
    def __init__(self, raw=None):
        self.data = json.loads(raw) if raw else {"mock": SETTINGS.obd_mock, "bands": {}}
        self.idle_since = self.last_idle = None

    def observe(self, sample, elapsed, before=None):
        d = self.data
        temp = sample.get("COOLANT_TEMP")
        if "initial" not in d:
            runtime = sample.get("RUN_TIME")
            early = valid(runtime) and 0 <= runtime <= 15
            d["initial"] = temp if valid(temp) else None
            d["offset"] = runtime if early else 0
            d["observed"] = before is not None or early
            if before is not None and valid(before) and before > 0:
                d["before"] = before
                d["voltage"] = before
        seconds = elapsed + d["offset"]
        if d["observed"] and seconds <= 15:
            volts = sample.get("CONTROL_MODULE_VOLTAGE")
            if valid(volts) and volts > 0:
                d["voltage"] = min(d.get("voltage", volts), volts)
        if not valid(temp):
            self.idle_since = None
            return
        if d["observed"] and valid(d["initial"]) and d["initial"] < 60 and "warmup" not in d:
            if elapsed - d.get("last_temp", 0) > 30:
                d["gap"] = True
            d["last_temp"] = elapsed
            if temp >= 80 and not d.get("gap"):
                d["warmup"] = seconds
        speed = sample.get("SPEED")
        if temp < 80 or not valid(speed) or not 0 <= speed <= 300:
            self.idle_since = None
            return
        if speed == 0:
            if self.idle_since is None or elapsed - self.last_idle > 10:
                self.idle_since = elapsed
            self.last_idle = elapsed
            if elapsed - self.idle_since < 5:
                return
            add(d, "idle", sample.get("RPM"))
            band = "idle"
        else:
            self.idle_since = None
            band = str(bisect_right(BANDS, speed))
        stats = d["bands"].setdefault(band, {})
        for key, pid in SENSORS.items():
            add(stats, key, sample.get(pid))

    def dump(self):
        return json.dumps(self.data, separators=(",", ":"), allow_nan=False)


def deviation(points, key):
    # Tres viajes recientes frente a una referencia independiente de hasta 30.
    values = [p["value"] for p in points]
    base = values[3:33]
    result = {"points": points[:12], "count": len(values), "flag": False}
    if len(base) < 8:
        return result
    ref = median(base)
    mad = median(abs(x - ref) for x in base)
    delta = median(values[:3]) - ref
    threshold = max(FLOORS[key], 3 * 1.4826 * mad)
    if key == "voltage":
        flag = delta <= -threshold
    elif key in ("idle", "warmup", "fuel"):
        flag = delta >= threshold
    else:
        flag = abs(delta) >= threshold
    result.update(reference=ref, recent=median(values[:3]), delta=delta,
                  flag=flag, threshold=threshold, baseline_count=len(base))
    return result


def report(conn, band):
    rows = conn.execute("""SELECT started,engine_health,ecu_end_km-ecu_start_km,
        ecu_end_l-ecu_start_l, duration+start_tick-ecu_tick, distance, measured,
        status FROM trips ORDER BY id DESC LIMIT 500""")
    series = {key: [] for key in FLOORS}
    by_band = {b: {key: [] for key in SENSORS} for b in ("idle", "0", "1", "2", "3", "4", "5")}
    contexts = {}
    for ts, raw, km, litres, lag, distance, measured, status in rows:
        d = json.loads(raw) if raw else {}
        if d.get("mock", False) != SETTINGS.obd_mock:
            continue
        def point(key, value, context=None, n=None):
            if not valid(value) or contexts.setdefault(key, context) != context:
                return
            series[key].append(dict(ts=ts, value=value, samples=n, status=status))

        point("voltage", d.get("voltage"), "before" in d)
        if "warmup" in d:
            point("warmup", d["warmup"], int(d["initial"] // 10) * 10)
        if "idle" in d:
            n, _, m2 = d["idle"]
            if n >= 20:
                point("idle", math.sqrt(max(0, m2 / n)), n=n)
        for group, metrics in d.get("bands", {}).items():
            for key, (n, mean, m2) in metrics.items():
                if n >= 20 and key in SENSORS and group in by_band and valid(mean):
                    by_band[group][key].append(dict(ts=ts, value=mean, samples=n,
                                                    spread=math.sqrt(max(0, m2 / n)), status=status))
        if (km is not None and km >= 5 and litres and litres > 0 and lag is not None
                and 0 <= lag <= 20 and measured > 0 and abs(distance - km) <= km * .2):
            avg = distance * 3600 / measured
            point("fuel", 100 * litres / km, int(avg // 20) * 20)

    series.update(by_band[band])
    alerts = {b: [k for k, points in metrics.items() if deviation(points, k)["flag"]]
              for b, metrics in by_band.items()}
    # Las medias de kilometraje anteriores no distinguen frío de caliente.
    # Se muestran como contexto y nunca se mezclan con la referencia en caliente.
    archive = {key: [] for key in SENSORS}
    mode = "idle" if band == "idle" else "speed_" + band
    for block, km, raw in conn.execute("SELECT block,km,metrics FROM mileage ORDER BY block DESC LIMIT 12"):
        metrics = json.loads(raw)
        for key, pid in SENSORS.items():
            entry = metrics.get(pid, {}).get(mode)
            if entry and entry["weight"] > 0:
                archive[key].append({"start": block * 1000, "end": block * 1000 + km,
                                     "avg": entry["sum"] / entry["weight"]})
    return {"mock": SETTINGS.obd_mock, "contexts": contexts, "archive": archive,
            "alerts": alerts,
            "metrics": {key: deviation(points, key) for key, points in series.items()}}
