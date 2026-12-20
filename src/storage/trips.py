"""Resumen acumulado por arranque, sin guardar muestras OBD adicionales."""
import math
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional


def boot_id():
    try:
        return str(uuid.UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip()))
    except (OSError, ValueError):
        return str(uuid.uuid4())


def number(value):
    if type(value) in (float, int) and math.isfinite(value):
        return value
    return None


@dataclass
class Trip:
    boot: str
    started: int
    start_tick: float
    duration: float = 0
    distance: float = 0
    measured: float = 0
    idle: float = 0
    max_speed: Optional[float] = None
    max_rpm: Optional[float] = None
    max_coolant: Optional[float] = None
    status: str = "active"

    def update(self, sample, tick, previous):
        self.duration = max(self.duration, tick - self.start_tick)
        self.status = "active" if sample["_engine_state"] == "running" else "paused"
        if self.status == "paused":
            return None
        for pid, field in (("RPM", "max_rpm"), ("SPEED", "max_speed"),
                           ("COOLANT_TEMP", "max_coolant")):
            value = number(sample.get(pid))
            if value is None or (value < 0 and pid != "COOLANT_TEMP"):
                continue
            peak = getattr(self, field)
            if peak is None or value > peak:
                setattr(self, field, value)
        speed = number(sample.get("SPEED"))
        if speed is None or speed < 0:
            return None
        if previous is not None:
            last_tick, last_speed = previous
            dt = tick - last_tick
            if 0 < dt <= 10:
                self.distance += (last_speed + speed) * dt / 7200
                self.measured += dt
                if last_speed == speed == 0:
                    self.idle += dt
        return tick, speed

    def snapshot(self):
        return asdict(self)


class TripTracker:
    def __init__(self, conn):
        self.boot = boot_id()
        self.previous = None
        conn.execute("""UPDATE trips SET status='recovered'
                        WHERE boot != ? AND status IN ('active','paused','unknown')""", (self.boot,))
        conn.commit()
        self.trip = None
        cursor = conn.execute("SELECT * FROM trips WHERE boot=?", (self.boot,))
        row = cursor.fetchone()
        if row:
            fields = dict(zip((column[0] for column in cursor.description), row))
            del fields["id"]
            self.trip = Trip(**fields)

    def record(self, ts, sample):
        state = sample.get("_engine_state")
        if state not in ("running", "stopped"):
            self.previous = None
            if self.trip and self.trip.status in ("active", "paused"):
                self.trip.status = "unknown"
                return self.trip.snapshot()
            return None
        tick = time.monotonic()
        if state == "running" and self.trip is None:
            self.trip = Trip(self.boot, ts, tick)
        if not self.trip or (state == "stopped" and self.trip.status not in ("active", "unknown")):
            return None
        self.previous = self.trip.update(sample, tick, self.previous)
        return self.trip.snapshot()


def save_trip(conn, row):
    conn.execute("""
        INSERT INTO trips (boot,started,start_tick,duration,distance,measured,idle,
                           max_speed,max_rpm,max_coolant,status)
        VALUES (:boot,:started,:start_tick,:duration,:distance,:measured,:idle,
                :max_speed,:max_rpm,:max_coolant,:status)
        ON CONFLICT(boot) DO UPDATE SET
          duration=excluded.duration, distance=excluded.distance,
          measured=excluded.measured, idle=excluded.idle,
          max_speed=excluded.max_speed, max_rpm=excluded.max_rpm,
          max_coolant=excluded.max_coolant, status=excluded.status
    """, row)
