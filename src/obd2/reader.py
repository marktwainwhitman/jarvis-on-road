"""Lector periódico de datos OBD-II."""

import logging
import math
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from src.config import SETTINGS
from src.obd2.alerts import evaluate
from src.obd2.sampling import Sampler
from src.obd2.connector import OBDConnection, PIDReading, create_obd_connection

logger = logging.getLogger(__name__)


class OBD2Reader:
    """Lee PIDs de forma periódica y guarda la última muestra."""

    def __init__(
        self,
        connection: OBDConnection = None,
        on_sample: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_readings: Optional[Callable[[List[PIDReading]], None]] = None,
    ):
        # Si se inyecta una conexión (p. ej. en tests) se usa tal cual y no se
        # gestiona su reconexión automática. Si no, la conexión se crea de
        # forma perezosa dentro del hilo del lector para no bloquear el
        # arranque de la aplicación si el adaptador OBD-II no responde.
        self._connection = connection
        self._manage_connection = connection is None
        # Callbacks opcionales invocados con cada muestra leída. Nunca deben
        # bloquear ni propagar excepciones al hilo lector.
        self._on_sample = on_sample
        self._on_readings = on_readings
        self._interval = SETTINGS.read_interval
        self._dtc_interval = SETTINGS.dtc_interval
        self._reconnect_interval = SETTINGS.obd_reconnect_interval
        self._max_reconnect_interval = SETTINGS.obd_max_reconnect_interval
        self._pids = SETTINGS.pids
        self._latest_data: Dict[str, Any] = {"dtcs": [], "connected": False}
        self._last_update: str = ""
        self._last_dtc_read: float = 0.0
        self._sampler = Sampler()
        self._next_obfcm = 0.0
        self._obfcm = None
        self._last_connect_attempt: float = 0.0
        self._consecutive_failures = 0
        self._last_stopped_voltage: Optional[float] = None
        self._running = False
        self._thread: threading.Thread | None = None
        # Protege el cache de muestras leidas por el hilo lector y consultado
        # por el event loop de FastAPI.
        self._lock = threading.Lock()
        # Protege el acceso a self._connection (cierre, reconexion y lecturas).
        self._conn_lock = threading.Lock()

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        logger.info("Lector OBD-II iniciado (intervalo=%ss).", self._interval)

    def stop(self) -> None:
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5.0)
            if self._thread.is_alive():
                logger.warning(
                    "El hilo lector OBD-II no finalizó limpiamente tras 5s."
                )
        with self._conn_lock:
            if self._connection is not None:
                try:
                    self._connection.close()
                except Exception:
                    logger.exception("Error cerrando conexión OBD-II al detener")
                self._connection = None
        logger.info("Lector OBD-II detenido.")

    def _loop(self) -> None:
        while self._running:
            self._try_connect()

            with self._conn_lock:
                if self._connection is not None:
                    sample = self._read_sample_locked()
                else:
                    sample = {"connected": False, "dtcs": self._latest_data.get("dtcs", [])}
                with self._lock:
                    self._latest_data = sample
                    self._last_update = datetime.now(timezone.utc).isoformat()

            if not sample["connected"] and self._on_sample is not None:
                try:
                    self._on_sample({**sample, "_engine_state": "disconnected"})
                except Exception:
                    logger.exception("Error notificando desconexión OBD")
            time.sleep(self._interval)

    def _try_connect(self) -> None:
        if not self._manage_connection:
            return
        with self._conn_lock:
            if self._connection is not None and self._connection.is_connected():
                return
        now = time.time()
        # Backoff exponencial: empieza en reconnect_interval y duplica en cada
        # fallo consecutivo hasta max_reconnect_interval.
        backoff = min(
            self._reconnect_interval * (2 ** max(0, self._consecutive_failures - 1)),
            self._max_reconnect_interval,
        )
        if now - self._last_connect_attempt < backoff:
            return
        self._last_connect_attempt = now
        with self._conn_lock:
            try:
                if self._connection is not None:
                    try:
                        self._connection.close()
                    except Exception:
                        logger.exception("Error cerrando conexión OBD-II previa")
                self._connection = create_obd_connection(
                    port=SETTINGS.obd_port,
                    pids=self._pids,
                    mock=SETTINGS.obd_mock,
                    protocol=SETTINGS.obd_protocol or None,
                    timeout=SETTINGS.obd_timeout,
                    fast=SETTINGS.obd_fast,
                )
                if not self._connection.is_connected():
                    self._connection.close()
                    self._connection = None
                    raise ConnectionError("El adaptador OBD-II no estableció conexión")
                self._consecutive_failures = 0
                logger.info("Conexión OBD-II establecida.")
            except Exception:
                self._consecutive_failures += 1
                logger.exception(
                    "No se pudo conectar a OBD-II; reintentando en %.0fs",
                    min(
                        self._reconnect_interval
                        * (2 ** max(0, self._consecutive_failures - 1)),
                        self._max_reconnect_interval,
                    ),
                )
                self._connection = None

    def _read_sample_locked(self) -> Dict[str, Any]:
        # Debe llamarse con self._conn_lock adquirido.
        connected = self._connection.is_connected()
        sample: Dict[str, Any] = {"connected": connected}
        if not connected:
            sample["dtcs"] = self._latest_data.get("dtcs", [])
            return sample

        readings: List[PIDReading] = []
        # Medir tensión y RPM antes del resto de consultas al comenzar.
        order = self._pids
        if self._latest_data.get("_engine_state") != "running":
            priority = {"CONTROL_MODULE_VOLTAGE": 0, "RPM": 1, "RUN_TIME": 2}
            order = sorted(order, key=lambda pid: priority.get(pid, 3))
        for pid in order:
            try:
                reading = self._connection.query_pid(pid)
                readings.append(reading)
                sample[pid] = _serialize_value(reading.value) if reading.is_valid() else None
            except Exception:
                logger.exception("Error leyendo PID %s", pid)
                sample[pid] = None

        if order is not self._pids:
            readings.sort(key=lambda r: self._pids.index(r.pid))
        rpm = sample.get("RPM")
        valid = (isinstance(rpm, (int, float)) and not isinstance(rpm, bool)
                 and math.isfinite(rpm) and rpm >= 0
                 and any(r.pid == "RPM" and r.is_valid() for r in readings))
        if not valid:
            sample["RPM"] = None
            sample["_engine_state"] = "unknown"
        else:
            sample["_engine_state"] = "running" if rpm > 0 else "stopped"

        now = time.time()
        if now - self._last_dtc_read >= self._dtc_interval:
            try:
                dtcs = self._connection.get_dtcs()
                sample["dtcs"] = [
                    {"code": code, "description": desc or "Descripción no disponible"}
                    for code, desc in dtcs
                ]
                self._last_dtc_read = now
            except Exception:
                logger.exception("Error leyendo códigos DTC")
                sample["dtcs"] = self._latest_data.get("dtcs", [])
        else:
            sample["dtcs"] = self._latest_data.get("dtcs", [])

        query = getattr(self._connection, "read_obfcm", None)
        tick = time.monotonic()
        just_stopped = (sample["_engine_state"] == "stopped"
                        and self._latest_data.get("_engine_state") == "running")
        if query and ((sample["_engine_state"] == "running" and tick >= self._next_obfcm)
                      or (just_stopped and self._obfcm)):
            try:
                self._obfcm = query()
            except Exception:
                logger.warning("Sin respuesta OBFCM 09 17", exc_info=True)
                self._obfcm = None
            self._next_obfcm = tick + (15 if self._obfcm else 300)
            if self._obfcm:
                self._obfcm = dict(self._obfcm, ts=int(now))
                sample["_counter_update"] = True
        if self._obfcm:
            sample["_obfcm"] = self._obfcm
        self._persist(sample, readings)
        return sample

    def _persist(self, sample: Dict[str, Any], readings: List[PIDReading]) -> None:
        """Una selección común para CSV y SQLite, independiente del panel en vivo."""
        state = sample["_engine_state"]
        selected = []
        if state == "running":
            selected = self._sampler.select(readings, sample, time.monotonic())
        elif state == "stopped":
            now = time.monotonic()
            if self._last_stopped_voltage is None or now - self._last_stopped_voltage >= 60:
                selected = [r for r in readings if r.pid == "CONTROL_MODULE_VOLTAGE"
                            and r.is_valid() and r.value is not None]
                if selected:
                    self._last_stopped_voltage = now

        if selected and self._on_readings is not None:
            try:
                self._on_readings(selected)
            except Exception:
                logger.exception("Error en callback on_readings")

        if self._on_sample is not None:
            # Los DTC y las transiciones siguen disponibles sin guardar el resto.
            stored = {r.pid: sample[r.pid] for r in selected}
            if state == "running":
                # La caché del panel no es una nueva lectura de los contadores.
                stored["_live"] = sample.copy()
                if not sample.get("_counter_update"):
                    stored["_live"].pop("_obfcm", None)
            if state == "stopped" and sample.get("CONTROL_MODULE_VOLTAGE") is not None:
                stored["_before_start"] = sample["CONTROL_MODULE_VOLTAGE"]
            if sample.get("_counter_update"):
                stored["_obfcm"] = self._obfcm
            stored.update(connected=True, dtcs=sample["dtcs"], _engine_state=state)
            try:
                self._on_sample(stored)
            except Exception:
                logger.exception("Error en callback on_sample")

    def clear_history(self, history, csv_logger):
        # Excluir lecturas en curso hasta que ambos destinos se hayan vaciado.
        with self._conn_lock:
            history.clear()
            self._sampler = Sampler()
            self._next_obfcm = 0
            self._last_stopped_voltage = None
            if csv_logger:
                csv_logger.clear()

    def get_latest(self) -> Dict[str, Any]:
        with self._lock:
            snapshot = {
                **self._latest_data,
                "_last_update": self._last_update,
            }
        if not snapshot.get("connected"):
            snapshot["_engine_state"] = "disconnected"
        snapshot["alerts"] = evaluate(snapshot)
        return snapshot

    def get_status(self) -> Dict[str, Any]:
        with self._conn_lock:
            if self._connection is None:
                return {
                    "connected": False,
                    "port": SETTINGS.obd_port,
                    "pids": self._pids,
                }
            return self._connection.status()


def _serialize_value(value: Any) -> Any:
    if value is None:
        return None
    if hasattr(value, "magnitude"):
        return value.magnitude
    if hasattr(value, "value"):
        return value.value
    return value
