"""Registro histórico de lecturas OBD-II para estadísticas y análisis preventivo.

La retención limita las lecturas por edad y volumen. Los resúmenes horarios,
eventos y trayectos se conservan de forma compacta. Ver README.

Las escrituras se bufferizan en memoria y se vuelcan a SQLite en lotes desde
un hilo de fondo, para no bloquear el hilo lector de OBD-II con I/O de disco
y para reducir el desgaste de escritura de la tarjeta SD.
"""

import json
import logging
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional

from src.obd2.alerts import evaluate

from .database import connect, init_schema
from .trips import TripTracker, save_trip
from .mileage import Mileage, trends
from .engine import report

logger = logging.getLogger(__name__)

IGNORED_KEYS = {"connected", "_last_update", "alerts"}

HOUR_SECONDS = 3600


def _to_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class HistoryStore:
    """Guarda muestras OBD-II en SQLite y expone consultas para la API."""

    def __init__(
        self,
        db_path: str,
        retention_days: int = 30,
        flush_interval: float = 5.0,
    ):
        self._db_path = db_path
        self._retention_days = retention_days
        self._flush_interval = flush_interval

        self._trips = None
        self._pending_trip = None
        self._buffer: List[tuple] = []
        self._buffer_lock = threading.Lock()
        self._writer = threading.RLock()

        self._last_alert_level: Dict[str, str] = {}
        self._last_dtc_codes: set = set()
        self._last_engine_state: Optional[str] = None

        self._last_rollup_hour: Optional[int] = None

        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

        # Conexión propia del hilo de escritura; las consultas de lectura
        # abren conexiones cortas propias (ver _connect_readonly).
        self._write_conn: Optional[sqlite3.Connection] = None

    # -- ciclo de vida -----------------------------------------------------

    def start(self) -> None:
        if self._running:
            return
        self._write_conn = connect(self._db_path)
        init_schema(self._write_conn)
        self._trips = TripTracker(self._write_conn)
        self._mileage = Mileage(self._write_conn)
        self._maybe_rollup()
        self._running = True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        logger.info("HistoryStore iniciado (db=%s, retención=%sd).", self._db_path, self._retention_days)

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join()
        if self._trips and self._trips.trip:
            self._pending_trip = dict(self._trips.trip.snapshot(), status="finished")
        self._flush()
        if self._write_conn is not None:
            self._write_conn.close()
            self._write_conn = None
        logger.info("HistoryStore detenido.")

    def _loop(self) -> None:
        while self._running:
            # Espera interrumpible: permite que stop() no bloquee hasta el
            # próximo flush_interval completo.
            if self._stop_event.wait(timeout=self._flush_interval):
                break
            try:
                with self._writer:
                    self._flush()
                    self._maybe_rollup()
            except Exception:
                logger.exception("Error en el ciclo de persistencia de historial")

    # -- ingesta -------------------------------------------------------------

    def record(self, sample: Dict[str, Any]) -> None:
        """Encola una muestra leída por el `OBD2Reader`. Seguro de llamar
        desde el hilo lector: no bloquea en I/O de disco.
        """
        try:
            ts = int(time.time())
            rows = []
            for pid, raw_value in sample.items():
                if pid.startswith("_") or pid in IGNORED_KEYS or pid == "dtcs":
                    continue
                value = _to_float(raw_value)
                if value is not None:
                    rows.append((ts, pid, value))
            with self._buffer_lock:
                self._buffer.extend(rows)
                if self._trips:
                    live = sample.get("_live", sample)
                    trip = self._trips.trip
                    distance, idle = (trip.distance, trip.idle) if trip else (0, 0)
                    snapshot = self._trips.record(ts, live)
                    if snapshot:
                        self._mileage.record(live, snapshot["distance"] - distance,
                                             snapshot["idle"] - idle)
                        self._pending_trip = snapshot

            self._record_events(ts, sample.get("_live", sample))
        except Exception:
            logger.exception("Error registrando muestra en el historial")

    def _record_events(self, ts: int, sample: Dict[str, Any]) -> None:
        state = sample.get("_engine_state")
        if state in ("running", "stopped") and state != self._last_engine_state:
            message = "Motor en marcha" if state == "running" else "Motor parado"
            self._queue_event(ts, "engine", code=state, message=message)
            self._last_engine_state = state

        alerts = evaluate(sample)
        for pid, status in alerts["pids"].items():
            level = status["level"]
            previous = self._last_alert_level.get(pid, "ok")
            if level != previous and level in ("warning", "critical"):
                self._queue_event(
                    ts, "alert", pid=pid, level=level, message=status.get("message")
                )
            self._last_alert_level[pid] = level

        dtcs = sample.get("dtcs") or []
        codes = {d.get("code") for d in dtcs if isinstance(d, dict) and d.get("code")}
        for code in codes - self._last_dtc_codes:
            description = next(
                (d.get("description") for d in dtcs if d.get("code") == code), None
            )
            self._queue_event(ts, "dtc", code=code, message=description)
        self._last_dtc_codes = codes

    def _queue_event(
        self,
        ts: int,
        event_type: str,
        pid: Optional[str] = None,
        level: Optional[str] = None,
        code: Optional[str] = None,
        message: Optional[str] = None,
    ) -> None:
        with self._buffer_lock:
            self._buffer.append(("__event__", ts, event_type, pid, level, code, message))

    # -- persistencia ---------------------------------------------------------

    def _flush(self) -> None:
        if self._write_conn is None:
            return
        with self._buffer_lock:
            if not self._buffer and not self._pending_trip:
                return
            mileage = self._mileage.drain()
            trip, self._pending_trip = self._pending_trip, None
            batch = self._buffer
            self._buffer = []

        readings = [row for row in batch if row[0] != "__event__"]
        events = [row[1:] for row in batch if row[0] == "__event__"]

        try:
            if mileage:
                self._write_conn.executemany("INSERT OR REPLACE INTO mileage VALUES (?,?,?)",
                    [(block, km, raw) for block, (km, raw) in mileage.items()])
            if trip:
                save_trip(self._write_conn, trip)
            if readings:
                self._write_conn.executemany(
                    "INSERT INTO readings (ts, pid, value) VALUES (?, ?, ?)", readings
                )
            if events:
                self._write_conn.executemany(
                    "INSERT INTO events (ts, type, pid, level, code, message) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    events,
                )
            self._write_conn.commit()
        except Exception:
            logger.exception("Error volcando historial a SQLite")
            self._write_conn.rollback()
            with self._buffer_lock:
                for block, (km, raw) in mileage.items():
                    self._mileage.dirty.setdefault(block, (km, json.loads(raw)))
                self._pending_trip = self._pending_trip or trip
                self._buffer = (batch + self._buffer)[-10000:]

    def clear(self):
        """El lector serializa el borrado con la ingesta y el CSV."""
        with self._writer, self._buffer_lock:
            conn = self._write_conn
            if conn is None:
                raise RuntimeError("Historial cerrado")
            with conn:
                for table in ("readings", "hourly_stats", "events", "trips", "mileage", "monthly_stats", "event_counts"):
                    conn.execute(f"DELETE FROM {table}")
            self._buffer.clear()
            self._pending_trip = None
            self._last_alert_level.clear()
            self._last_dtc_codes.clear()
            self._last_engine_state = None
            self._trips = TripTracker(conn)
            self._mileage = Mileage(conn)
            self._last_rollup_hour = None
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")

    def _maybe_rollup(self) -> None:
        current_hour = int(time.time()) // HOUR_SECONDS
        if current_hour == self._last_rollup_hour:
            return
        conn = self._write_conn
        # Recuperar horas completas incluso si todos los viajes duran menos de una hora.
        last = conn.execute("SELECT MAX(hour_ts) FROM hourly_stats").fetchone()[0]
        start = 0 if last is None else last + HOUR_SECONDS
        hours = conn.execute(
            "SELECT DISTINCT ts / ? FROM readings WHERE ts >= ? AND ts < ? ORDER BY 1",
            (HOUR_SECONDS, start, current_hour * HOUR_SECONDS)
        ).fetchall()
        for (hour,) in hours:
            if not self._rollup_hour(hour):
                return
        self._purge_old_readings()
        self._last_rollup_hour = current_hour

    def _rollup_hour(self, hour: int) -> bool:
        hour_ts = hour * HOUR_SECONDS
        start, end = hour_ts, hour_ts + HOUR_SECONDS
        try:
            self._write_conn.execute(
                """
                INSERT INTO hourly_stats (pid, hour_ts, min_value, max_value, avg_value, sample_count)
                SELECT pid, ?, MIN(value), MAX(value), AVG(value), COUNT(*)
                FROM readings
                WHERE ts >= ? AND ts < ?
                GROUP BY pid
                ON CONFLICT(pid, hour_ts) DO UPDATE SET
                    min_value = excluded.min_value,
                    max_value = excluded.max_value,
                    avg_value = excluded.avg_value,
                    sample_count = excluded.sample_count
                """,
                (hour_ts, start, end),
            )
            self._write_conn.commit()
            return True
        except Exception:
            logger.exception("Error agregando estadísticas horarias")
            self._write_conn.rollback()
            return False

    def _purge_old_readings(self) -> None:
        now = int(time.time())
        conn = self._write_conn
        try:
            # Compactar horas completas. El umbral de volumen nunca corta una hora.
            boundary = conn.execute(
                "SELECT ts FROM readings WHERE id <= (SELECT MAX(id) FROM readings)-4000000 "
                "ORDER BY id DESC LIMIT 1").fetchone()
            cutoff = max(now - self._retention_days * 86400, boundary[0] if boundary else 0)
            cutoff = min(now, cutoff) // HOUR_SECONDS * HOUR_SECONDS
            with conn:
                # Reconstruir también horas antiguas sin resumen tras una migración.
                conn.execute("""
                    INSERT INTO hourly_stats(pid,hour_ts,min_value,max_value,avg_value,sample_count)
                    SELECT pid,(ts/3600)*3600,MIN(value),MAX(value),AVG(value),COUNT(*)
                    FROM readings WHERE ts < ? GROUP BY pid,ts/3600
                    ON CONFLICT(pid,hour_ts) DO UPDATE SET
                    min_value=excluded.min_value,max_value=excluded.max_value,
                    avg_value=excluded.avg_value,sample_count=excluded.sample_count
                    WHERE excluded.sample_count >= hourly_stats.sample_count
                """, (cutoff,))
                conn.execute("DELETE FROM readings WHERE ts < ?", (cutoff,))
                # Sumar valores ponderados, nunca promediar medias sin sus recuentos.
                archive = min(cutoff, now - 90 * 86400)
                conn.execute("""
                    INSERT INTO monthly_stats
                    SELECT strftime('%Y-%m',hour_ts,'unixepoch'),pid,MIN(min_value),
                           MAX(max_value),SUM(avg_value*sample_count),SUM(sample_count)
                    FROM hourly_stats WHERE hour_ts < ? GROUP BY 1,pid
                    ON CONFLICT(month,pid) DO UPDATE SET
                        low=MIN(low,excluded.low),high=MAX(high,excluded.high),
                        total=total+excluded.total,samples=samples+excluded.samples
                """, (archive,))
                conn.execute("DELETE FROM hourly_stats WHERE hour_ts < ?", (archive,))
                limit = conn.execute("SELECT MAX(id)-250000 FROM events").fetchone()[0]
                if limit and limit > 0:
                    conn.execute("""
                        INSERT INTO event_counts
                        SELECT strftime('%Y-%m',ts,'unixepoch'),type,COALESCE(pid,''),
                               COALESCE(level,''),COALESCE(code,''),COUNT(*)
                        FROM events WHERE id <= ? GROUP BY 1,2,3,4,5
                        ON CONFLICT DO UPDATE SET occurrences=occurrences+excluded.occurrences
                    """, (limit,))
                    conn.execute("DELETE FROM events WHERE id <= ?", (limit,))
        except Exception:
            logger.exception("Compactación cancelada. Se conserva el detalle original.")

    # -- consultas (usadas por la API) -----------------------------------------

    def _connect_readonly(self) -> sqlite3.Connection:
        conn = connect(self._db_path)
        init_schema(conn)
        return conn

    def archived_events(self):
        conn = connect(self._db_path)
        try:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(
                "SELECT * FROM event_counts ORDER BY month DESC,type,pid")]
        finally:
            conn.close()

    def engine_report(self, band):
        conn = connect(self._db_path)
        try:
            return report(conn, band)
        finally:
            conn.close()

    def get_trends(self, pid):
        conn = connect(self._db_path)
        try:
            return trends(conn, pid)
        finally:
            conn.close()

    def get_trips(self, limit=20, before=None):
        conn = connect(self._db_path)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("""
                SELECT id, started, duration, status, idle, measured,
                       CASE WHEN measured > 0 THEN distance END AS distance,
                       distance * 3600 / NULLIF(measured, 0) AS avg_speed,
                       max_speed, max_rpm, max_coolant,
                       CASE WHEN ecu_tick > start_tick AND duration + start_tick - ecu_tick <= 20
                            AND (ecu_end_km > ecu_start_km OR ecu_end_l > ecu_start_l)
                            THEN ROUND(ecu_end_km - ecu_start_km, 1) END AS ecu_km,
                       CASE WHEN ecu_tick > start_tick AND duration + start_tick - ecu_tick <= 20
                            AND (ecu_end_km > ecu_start_km OR ecu_end_l > ecu_start_l)
                            THEN ROUND(ecu_end_l - ecu_start_l, 2) END AS fuel_l
                FROM trips WHERE id < ? ORDER BY id DESC LIMIT ?
            """, (before or 2**63 - 1, limit))
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def get_readings(self, pid: str, since_ts: float, limit: int = 5000) -> List[Dict[str, Any]]:
        conn = self._connect_readonly()
        try:
            cur = conn.execute(
                "SELECT ts, value FROM readings WHERE pid = ? AND ts >= ? "
                "ORDER BY ts ASC LIMIT ?",
                (pid, int(since_ts), limit),
            )
            return [{"ts": ts, "value": value} for ts, value in cur.fetchall()]
        finally:
            conn.close()

    def get_hourly_stats(self, pid: str, since_ts: float) -> List[Dict[str, Any]]:
        conn = self._connect_readonly()
        try:
            cur = conn.execute(
                "SELECT hour_ts, min_value, max_value, avg_value, sample_count "
                "FROM hourly_stats WHERE pid = ? AND hour_ts >= ? ORDER BY hour_ts ASC",
                (pid, int(since_ts)),
            )
            return [
                {
                    "ts": hour_ts,
                    "min": min_value,
                    "max": max_value,
                    "avg": avg_value,
                    "count": count,
                }
                for hour_ts, min_value, max_value, avg_value, count in cur.fetchall()
            ]
        finally:
            conn.close()

    def get_events(
        self, since_ts: float, event_type: Optional[str] = None, limit: int = 500
    ) -> List[Dict[str, Any]]:
        conn = self._connect_readonly()
        try:
            if event_type:
                cur = conn.execute(
                    "SELECT ts, type, pid, level, code, message FROM events "
                    "WHERE ts >= ? AND type = ? ORDER BY ts DESC LIMIT ?",
                    (int(since_ts), event_type, limit),
                )
            else:
                cur = conn.execute(
                    "SELECT ts, type, pid, level, code, message FROM events "
                    "WHERE ts >= ? ORDER BY ts DESC LIMIT ?",
                    (int(since_ts), limit),
                )
            return [
                {
                    "ts": ts,
                    "type": type_,
                    "pid": pid,
                    "level": level,
                    "code": code,
                    "message": message,
                }
                for ts, type_, pid, level, code, message in cur.fetchall()
            ]
        finally:
            conn.close()
