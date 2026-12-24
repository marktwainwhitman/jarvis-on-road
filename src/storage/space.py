"""Espacio de la partición que contiene los datos de JARVIS."""
import shutil
import time
from pathlib import Path


class SpaceMonitor:
    def __init__(self, db_path):
        self.path = Path(db_path).resolve().parent
        self.next_check = 0
        self.last = None

    def status(self):
        now = time.monotonic()
        if self.last is None or now >= self.next_check:
            try:
                usage = shutil.disk_usage(self.path)
                if usage.total <= 0:
                    raise OSError("Capacidad desconocida")
                ratio = usage.free / usage.total
                level = "critical" if ratio <= 0.10 else "warning" if ratio <= 0.20 else "ok"
                self.last = dict(level=level, free=usage.free, total=usage.total)
            except OSError:
                self.last = {"level": "unknown"}
            self.next_check = now + 60
        return self.last
