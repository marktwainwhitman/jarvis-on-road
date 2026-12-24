"""Extrae únicamente métricas y referencias de recambio de Car Scanner (ES)."""
import json
import re
import sys
from pathlib import Path

FIELDS = {
    "Tiempo total de actividad del sistema de propulsión": "propulsion_s",
    "Tiempo total activo del sistema de propulsión (vida": "propulsion_s",
    "Tiempo total activo del sistema de propulsión en ralentí": "propulsion_idle_s",
    "Tiempo activo total del City": "city_s",
    "Tiempo total de actividad del sistema de propulsión de la ciudad": "city_s",
    "Energía cinética positiva": "pke",
    "Energía de salida": "energy_kwh",
    "Distancia total recorrida": "km",
    "Total de combustible consumido": "litres",
    "Consumo total de combustible": "litres",
    "Contador de encendido (": "ignitions",
    "Contador de encendidos": "ignitions",
    "Contador de ciclos de encendido": "fuel_cycles",
    "Tiempo total de funcionamiento del motor en ralentí": "idle_s",
    "Tiempo total de funcionamiento del motor (": "engine_s",
}


def parse(text):
    engine, *sections = re.split(r"(?m)^-{10,}\s*", text)
    report = {"recent": {}, "lifetime": {}, "monitors": {}, "modules": {}}
    for line in engine.split("== Nombre de ECU")[0].splitlines():
        label, _, raw = line.partition(":")
        for prefix, field in sorted(FIELDS.items(), key=lambda item: -len(item[0])):
            if label.startswith(prefix):
                period = "recent" if "(reciente)" in label else "lifetime"
                if not re.fullmatch(r"\s*\d+(?:[.,]\d+)?\s*", raw):
                    raise ValueError(field)
                report[period][field] = round(float(raw.replace(",", ".")), 2)
                break
    for period in ("recent", "lifetime"):
        values = report[period]
        if not {"km", "litres"} <= values.keys():
            raise ValueError("Faltan contadores de distancia o combustible")
    engine = engine.replace("[Conteos de OBDCOND]", "[OBDCOND]").replace(
        "[Aire acondicionado]", "[AIRCOND]")
    for code, count in re.findall(r"\[([A-Z0-9]{3,16})\]:\s*(\d+)", engine):
        report["monitors"][code] = int(count)
    for section in sections:
        part = re.search(r"(?m)^Manufacturer spare part number: ([A-Z0-9-]+)$", section)
        if part:
            report["modules"][section.splitlines()[0][:64]] = part[1]
    return report


if __name__ == "__main__":
    report = parse(Path(sys.argv[1]).read_text(encoding="utf-8-sig"))
    target = Path(__file__).resolve().parents[1] / "src/web/static/scanner.json"
    target.write_bytes(json.dumps(report, ensure_ascii=False, indent=2).encode())
