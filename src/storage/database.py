"""Conexión y esquema de la base de datos SQLite de Jarvis On Road."""

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    pid TEXT NOT NULL,
    value REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_readings_ts ON readings(ts);
CREATE INDEX IF NOT EXISTS idx_readings_pid_ts ON readings(pid, ts);

CREATE TABLE IF NOT EXISTS hourly_stats (
    pid TEXT NOT NULL,
    hour_ts INTEGER NOT NULL,
    min_value REAL NOT NULL,
    max_value REAL NOT NULL,
    avg_value REAL NOT NULL,
    sample_count INTEGER NOT NULL,
    PRIMARY KEY (pid, hour_ts)
);

CREATE INDEX IF NOT EXISTS idx_stats_hour ON hourly_stats(hour_ts);

CREATE TABLE IF NOT EXISTS mileage (
    block INTEGER PRIMARY KEY,
    km REAL NOT NULL,
    metrics TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS monthly_stats (
    month TEXT NOT NULL,
    pid TEXT NOT NULL,
    low REAL, high REAL, total REAL, samples INTEGER,
    PRIMARY KEY(month,pid)
);
CREATE TABLE IF NOT EXISTS event_counts (
    month TEXT, type TEXT, pid TEXT, level TEXT, code TEXT, occurrences INTEGER,
    PRIMARY KEY(month,type,pid,level,code)
);

CREATE TABLE IF NOT EXISTS trips (
    id INTEGER PRIMARY KEY,
    boot TEXT NOT NULL UNIQUE,
    started INTEGER NOT NULL,
    start_tick REAL NOT NULL,
    duration REAL NOT NULL,
    distance REAL NOT NULL,
    measured REAL NOT NULL,
    idle REAL NOT NULL,
    max_speed REAL,
    max_rpm REAL,
    max_coolant REAL,
    status TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    type TEXT NOT NULL,
    pid TEXT,
    level TEXT,
    code TEXT,
    message TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
"""


def connect(db_path: str) -> sqlite3.Connection:
    """Abre una conexión a la base de datos, creando el directorio si falta.

    Usa WAL para permitir lecturas concurrentes mientras se escribe (la web
    consulta historial/stats mientras el hilo lector sigue insertando), y
    reduce el número de fsync en la tarjeta SD.
    """
    path = Path(db_path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(db_path, timeout=5.0, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(trips)")}
    if "engine_health" not in columns:
        conn.execute("ALTER TABLE trips ADD COLUMN engine_health TEXT")
    for name in ("ecu_start_km", "ecu_end_km", "ecu_start_l", "ecu_end_l", "ecu_tick"):
        if name not in columns:
            conn.execute(f"ALTER TABLE trips ADD COLUMN {name} REAL")
    conn.commit()
