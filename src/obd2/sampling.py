"""Intervalos mínimos de persistencia en segundos. No limitan el panel."""
from .alerts import evaluate

INTERVALS = {
    5: ("CONTROL_MODULE_VOLTAGE", "COOLANT_TEMP", "SHORT_FUEL_TRIM_1"),
    10: ("RPM", "SPEED", "ENGINE_LOAD", "MAF", "INTAKE_PRESSURE",
         "FUEL_RAIL_PRESSURE_DIRECT", "O2_S1_WR_CURRENT", "COMMANDED_EQUIV_RATIO"),
    15: ("LONG_FUEL_TRIM_1", "INTAKE_TEMP", "CATALYST_TEMP_B1S1", "O2_B1S2",
         "TIMING_ADVANCE", "EGR_ERROR"),
    30: ("THROTTLE_POS", "RELATIVE_THROTTLE_POS", "ACCELERATOR_POS_D",
         "ACCELERATOR_POS_E", "THROTTLE_ACTUATOR", "ABSOLUTE_LOAD", "EVAPORATIVE_PURGE"),
    60: ("RUN_TIME", "STATUS"),
    300: ("BAROMETRIC_PRESSURE", "AMBIANT_AIR_TEMP"),
}
SECONDS = {pid: interval for interval, group in INTERVALS.items() for pid in group}


class Sampler:
    def __init__(self):
        self.last = {}
        self.levels = {}

    def select(self, readings, sample, now):
        levels = evaluate(sample)["pids"]
        selected = []
        for reading in readings:
            if not reading.is_valid() or reading.value is None:
                continue
            pid = reading.pid
            level = levels.get(pid, {}).get("level")
            changed = pid in self.levels and level != self.levels[pid]
            self.levels[pid] = level
            if changed or pid not in self.last or now - self.last[pid] >= SECONDS.get(pid, 60):
                selected.append(reading)
                self.last[pid] = now
        return selected
