#!/usr/bin/env python3
"""Patch: Fixa weather_history typkonflikt — ta bort DataFrame-write,
   behåll bara Point-write med explicit float().
   Kör: python3 patch_weather_fix_types.py
"""
import shutil, datetime

SRC = "app.py"
BAK = f"{SRC}.bak.weather_fix.{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"

OLD = """                if len(df) > 0:
                    client, write_api = get_influx_write()
                    write_api.write(
                        bucket=bucket, org=INFLUX_ORG,
                        record=df,
                        data_frame_measurement_name='weather_history',
                        data_frame_tag_columns=[],
                    )
                    # Lägg till tags manuellt via point-write
                    from influxdb_client import Point"""

NEW = """                if len(df) > 0:
                    client, write_api = get_influx_write()
                    from influxdb_client import Point"""

shutil.copy2(SRC, BAK)
print(f"Backup: {BAK}")

with open(SRC, 'r') as f:
    content = f.read()

if OLD not in content:
    print("FEL: Kunde inte hitta DataFrame-write blocket. Redan fixat?")
else:
    content = content.replace(OLD, NEW, 1)
    with open(SRC, 'w') as f:
        f.write(content)
    print("OK: DataFrame-write borttagen, bara Point-write kvar")
