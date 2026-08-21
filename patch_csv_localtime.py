#!/usr/bin/env python3
"""Patch: Ändra CSV-export till svensk lokaltid istället för UTC.
   Kör: python3 patch_csv_localtime.py
"""
import shutil, datetime

SRC = "app.py"
BAK = f"{SRC}.bak.csv_localtime.{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"

OLD = """                    record.get_time().strftime('%Y-%m-%d %H:%M'),"""

NEW = """                    record.get_time().astimezone(__import__('zoneinfo').ZoneInfo('Europe/Stockholm')).strftime('%Y-%m-%d %H:%M'),"""

shutil.copy2(SRC, BAK)
print(f"Backup: {BAK}")

with open(SRC, 'r') as f:
    content = f.read()

if "ZoneInfo('Europe/Stockholm')).strftime" in content:
    print("SKIP: Redan fixat till svensk lokaltid")
elif OLD not in content:
    print("FEL: Kunde inte hitta tidsstämpelraden i CSV-exporten")
else:
    content = content.replace(OLD, NEW, 1)
    with open(SRC, 'w') as f:
        f.write(content)
    print("OK: CSV-export ändrad till svensk lokaltid (Europe/Stockholm)")
