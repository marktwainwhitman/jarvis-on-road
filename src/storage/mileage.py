"""Acumuladores por distancia recorrida y por segundos de ralentí."""
import json
from bisect import bisect_right
from math import sqrt

from .trips import number

BLOCK_KM = 1000
SPEED_LIMITS = (30, 50, 80, 100, 120)


def segments(start, end, lower, upper):
    """Fracciones de distancia y tiempos relativos, con aceleración constante."""
    if start is None or end is None or start + end <= 0:
        yield "moving", lower, upper, lower, upper
        return
    delta = end * end - start * start
    cuts = [lower, upper]
    if delta:
        for speed in SPEED_LIMITS:
            fraction = (speed * speed - start * start) / delta
            if lower < fraction < upper:
                cuts.append(fraction)
    cuts.sort()
    for left, right in zip(cuts, cuts[1:]):
        v0 = sqrt(max(0, start * start + delta * left))
        v1 = sqrt(max(0, start * start + delta * right))
        band = bisect_right(SPEED_LIMITS, (v0 + v1) / 2)
        t0 = (v0 - start) / (end - start) if delta else left
        t1 = (v1 - start) / (end - start) if delta else right
        yield f"speed_{band}", left, right, t0, t1


def accumulate(metrics, mode, a, b, weight, mean):
    stats = metrics.setdefault(mode, {"sum": 0, "weight": 0, "min": a, "max": a})
    stats["sum"] += mean * weight
    stats["weight"] += weight
    stats["min"] = min(stats["min"], a, b)
    stats["max"] = max(stats["max"], a, b)



class Mileage:
    def __init__(self, conn):
        row = conn.execute("SELECT block,km,metrics FROM mileage ORDER BY block DESC LIMIT 1").fetchone()
        self.block, self.km, self.metrics = (row[0], row[1], json.loads(row[2])) if row else (0, 0, {})
        self.previous = {}
        self.dirty = {}

    def record(self, sample, distance, idle):
        current = {pid: value for pid, value in sample.items()
                   if not pid.startswith("_") and number(value) is not None}
        previous, self.previous = self.previous, current
        if not (distance > 0 or idle > 0):
            return
        total = distance
        start, end = previous.get("SPEED"), current.get("SPEED")
        while distance > 0 or idle > 0:
            if self.km >= BLOCK_KM:
                self.block += 1
                self.km, self.metrics = 0, {}
            part = min(distance, BLOCK_KM - self.km)
            lower = 1 - distance / total if total else 0
            upper = 1 - (distance - part) / total if total else 1
            pieces = list(segments(start, end, lower, upper)) if part else []
            for pid in previous.keys() & current.keys():
                a, b = previous[pid], current[pid]
                metrics = self.metrics.setdefault(pid, {})
                if idle:
                    accumulate(metrics, "idle", a, b, idle, (a + b) / 2)
                for mode, left, right, t0, t1 in pieces:
                    x, y = a + (b - a) * t0, a + (b - a) * t1
                    mean = (x + y) / 2
                    if mode != "moving":
                        # Integral del sensor por velocidad sobre este subintervalo.
                        u = start + (end - start) * t0
                        v = start + (end - start) * t1
                        if u + v > 0:
                            mean += (y - x) * (v - u) / (6 * (u + v))
                        accumulate(metrics, mode, x, y, total * (right - left), mean)
                    accumulate(metrics, "moving", x, y, total * (right - left), mean)
            self.km += part
            self.dirty[self.block] = (self.km, self.metrics)
            distance -= part
            idle = 0

    def drain(self):
        rows = {block: (km, json.dumps(metrics, separators=(",", ":"), allow_nan=False))
                for block, (km, metrics) in self.dirty.items()}
        self.dirty.clear()
        return rows


def summary(stats):
    return {**stats, "avg": stats["sum"] / stats["weight"]}


def trends(conn, pid):
    blocks, totals = [], {}
    for block, km, raw in conn.execute("SELECT block,km,metrics FROM mileage ORDER BY block DESC"):
        metrics = json.loads(raw).get(pid)
        if not metrics:
            continue
        row = {"start": block * BLOCK_KM, "end": block * BLOCK_KM + km}
        for mode, value in metrics.items():
            row[mode] = summary(value)
            acc = totals.setdefault(mode, dict(value, sum=0, weight=0))
            acc["sum"] += value["sum"]
            acc["weight"] += value["weight"]
            acc["min"] = min(acc["min"], value["min"])
            acc["max"] = max(acc["max"], value["max"])
        blocks.append(row)
    monthly = [dict(month=m, min=lo, max=hi, avg=total/count, count=count)
               for m, lo, hi, total, count in conn.execute(
                   "SELECT month,low,high,total,samples FROM monthly_stats WHERE pid=? ORDER BY month DESC",
                   (pid,))]
    return {"speed_limits": SPEED_LIMITS, "blocks": blocks, "totals": {k: summary(v) for k, v in totals.items()}, "monthly": monthly}
