#!/usr/bin/env python3
"""
openstef_to_vtn.py
Hämtar senaste prognos från InfluxDB (forecast_latest) och skapar ett OpenADR-event i VTN.
Filtrerar på pid=465 (Skoghall_uttag_System_1)

Steg 3 — inkluderar targets från Manager-konfigurationen så att events
bara syns för de VEN:ar som är kopplade till programmet.
"""
import os
import json
import requests
from datetime import datetime, timezone
from influxdb_client import InfluxDBClient

INFLUX_URL    = os.getenv("INFLUX_URL",   "http://openstef-reference-influxdb-1:8086")
INFLUX_TOKEN  = os.getenv("INFLUX_TOKEN", "mytoken")
INFLUX_ORG    = os.getenv("INFLUX_ORG",   "myorg")
INFLUX_BUCKET = "forecast_latest/autogen"
INFLUX_PID    = os.getenv("INFLUX_PID",   "465")

VTN_URL  = os.getenv("VTN_URL",  "http://openleadr-rs-vtn-1:3000")
VTN_USER = os.getenv("VTN_USER", "admin")
VTN_PASS = os.getenv("VTN_PASS", "admin")

PROGRAM_ID = os.getenv("PROGRAM_ID", "92cebfc9-e5d0-4c20-8909-96975c7db601")

# Sökväg till Manager-inställningar (finns i containern via volume mount)
SETTINGS_FILE = os.getenv("SETTINGS_FILE", "/app/data/settings.json")


def get_vtn_token():
    r = requests.post(
        VTN_URL + "/auth/token",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={"grant_type": "client_credentials",
              "client_id": VTN_USER, "client_secret": VTN_PASS}
    )
    r.raise_for_status()
    return r.json()["access_token"]


def get_forecast():
    client = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG)
    query_api = client.query_api()
    flux = f'''
from(bucket: "{INFLUX_BUCKET}")
  |> range(start: now(), stop: 49h)
  |> filter(fn: (r) => r._measurement == "prediction" and r._field == "forecast" and r.pid == "{INFLUX_PID}")
  |> sort(columns: ["_time"], desc: false)
'''
    tables = query_api.query(flux)
    client.close()
    points = []
    for table in tables:
        for record in table.records:
            points.append({
                "time": record.get_time(),
                "value": float(record.get_value())
            })
    return points


def get_targets_for_program(program_id):
    """Läser program_targets från settings.json och returnerar OpenADR-targets
    för det angivna programmet. Returnerar None om inga targets är konfigurerade
    (= alla VEN:ar ska se eventet)."""
    try:
        with open(SETTINGS_FILE, "r") as f:
            settings = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError) as e:
        print(f"  Varning: Kunde inte läsa {SETTINGS_FILE}: {e}")
        return None

    program_targets = settings.get("program_targets", {})
    ven_names = program_targets.get(program_id, [])

    if not ven_names:
        return None

    # OpenADR 3.0 targets-format som VTN:n accepterar
    return [{"type": "VEN_NAME", "values": ven_names}]


def delete_old_forecast_events(token):
    hdrs = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    r = requests.get(VTN_URL + f"/events?programID={PROGRAM_ID}", headers=hdrs)
    if r.status_code != 200:
        return
    for ev in r.json():
        name = ev.get("eventName", "")
        if name.startswith("forecast_"):
            requests.delete(VTN_URL + f"/events/{ev['id']}", headers=hdrs)
            print(f"  Raderade gammalt event: {name}")


def create_forecast_event(token, points, targets=None):
    now = datetime.now(timezone.utc)
    event_name = f"forecast_{now.strftime('%Y%m%d_%H%M')}"
    hdrs = {"Authorization": f"Bearer {token}",
            "Content-Type": "application/json", "Accept": "application/json"}
    intervals = []
    for i, p in enumerate(points):
        intervals.append({
            "id": i,
            "intervalPeriod": {
                "start": p["time"].strftime("%Y-%m-%dT%H:%M:%SZ"),
                "duration": "PT15M"
            },
            "payloads": [
                {"type": "SIMPLE", "values": [round(p["value"], 4)]}
            ]
        })
    body = {
        "programID": PROGRAM_ID,
        "eventName": event_name,
        "priority": 1,
        "intervals": intervals
    }

    # Lägg till targets om de finns konfigurerade
    if targets:
        body["targets"] = targets

    r = requests.post(VTN_URL + "/events", headers=hdrs, json=body)
    r.raise_for_status()

    target_info = ""
    if targets:
        ven_list = ", ".join(targets[0]["values"])
        target_info = f" → targets: [{ven_list}]"
    else:
        target_info = " → inga targets (alla VEN:ar)"

    print(f"  Skapade event: {event_name} med {len(intervals)} intervall{target_info}")
    return r.json()


if __name__ == "__main__":
    print(f"[{datetime.now().strftime('%H:%M:%S')}] Hämtar prognos från InfluxDB (pid={INFLUX_PID})...")
    points = get_forecast()
    if not points:
        print("  Inga prognosvärden hittades!")
        exit(1)
    print(f"  Hittade {len(points)} prognosvärden")

    print("  Hämtar VTN-token...")
    token = get_vtn_token()

    print(f"  Läser targets för program {PROGRAM_ID}...")
    targets = get_targets_for_program(PROGRAM_ID)
    if targets:
        print(f"  Targets konfigurerade: {targets[0]['values']}")
    else:
        print("  Inga targets — eventet syns för alla VEN:ar")

    print("  Raderar gamla forecast-events...")
    delete_old_forecast_events(token)

    print("  Skapar nytt event i VTN...")
    create_forecast_event(token, points, targets=targets)
    print("  Klart!")
