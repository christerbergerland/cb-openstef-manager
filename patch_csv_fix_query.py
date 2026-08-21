#!/usr/bin/env python3
"""Patch: Fixa CSV-export — tidszon-offset i Flux-query + influx_client-bugg.
   Kör: python3 patch_csv_fix_query.py
"""
import shutil, datetime

SRC = "app.py"
BAK = f"{SRC}.bak.csv_fix_query.{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"

# Fix 1: Query-range — starta 2h tidigare för att fånga svensk midnatt
OLD_RANGE = '|> range(start: {start_date}T00:00:00Z, stop: {end_date}T23:59:59Z)'
NEW_RANGE = '|> range(start: {start_date}T00:00:00+02:00, stop: {end_date}T23:59:59+01:00)'

# Fix 2: influx_client → skapa lokal klient
OLD_CLIENT = '        query_api = influx_client.query_api()'
NEW_CLIENT = '        client = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG)\n        query_api = client.query_api()'

shutil.copy2(SRC, BAK)
print(f"Backup: {BAK}")

with open(SRC, 'r') as f:
    content = f.read()

changes = 0

if OLD_RANGE in content:
    content = content.replace(OLD_RANGE, NEW_RANGE, 1)
    print("OK: Flux-query range fixad (kompenserar för CET/CEST)")
    changes += 1
else:
    print("SKIP: Range redan fixad eller ej hittad")

if OLD_CLIENT in content:
    content = content.replace(OLD_CLIENT, NEW_CLIENT, 1)
    print("OK: influx_client ersatt med lokal InfluxDBClient")
    changes += 1
else:
    print("SKIP: influx_client redan fixad")

if changes > 0:
    with open(SRC, 'w') as f:
        f.write(content)
    print(f"Sparat — {changes} fix(ar) applicerade")
else:
    print("Inget att ändra")
