#!/usr/bin/env python3
"""
patch_index.py — Lägg till SE1-SE4 elprisområde-stöd i index.html
Kör: cd ~/openstef-manager-custom && python3 patch_index.py
"""
import shutil
from datetime import datetime

FILE = "index.html"

# Backup
backup = f"{FILE}.bak.{datetime.now().strftime('%Y%m%d_%H%M%S')}"
shutil.copy2(FILE, backup)
print(f"Backup: {backup}")

with open(FILE, "r", encoding="utf-8") as f:
    html = f.read()

changes = 0

# ── 1. Översiktstabell: lägg till Zon-header ────────────────────────────────
old = '<th>ID</th><th>Namn</th><th>Typ</th><th>Modell</th><th>Horisont</th><th>Upplösning</th><th>Lat</th><th>Lon</th>'
new = '<th>ID</th><th>Namn</th><th>Typ</th><th>Modell</th><th>Zon</th><th>Horisont</th><th>Upplösning</th><th>Lat</th><th>Lon</th>'
if old in html:
    html = html.replace(old, new)
    changes += html.count(new)
    print("✓ Zon-kolumn tillagd i tabellheaders")

# ── 2. Stationstabell: lägg till Zon-header (den med Åtgärd) ────────────────
old2 = """<th>Horisont</th><th>Upplösning</th><th>Lat</th><th>Lon</th><th>Åtgärd</th>"""
new2 = """<th>Zon</th><th>Horisont</th><th>Upplösning</th><th>Lat</th><th>Lon</th><th>Åtgärd</th>"""
if old2 in html:
    html = html.replace(old2, new2)
    changes += 1
    print("✓ Zon-kolumn tillagd i stationstabellen")

# ── 3. Elprisområde-väljare i skapa-formuläret ──────────────────────────────
# Lägg till efter modell-select-blocket
zone_field = """              <div class="form-group">
                <label>Elprisområde</label>
                <select id="new-zone">
                  <option value="SE1">SE1 — Norra Sverige</option>
                  <option value="SE2">SE2 — Norra mellansverige</option>
                  <option value="SE3" selected>SE3 — Mellansverige</option>
                  <option value="SE4">SE4 — Södra Sverige</option>
                </select>
              </div>"""

# Hitta sista </select> i modell-blocket och lägg till efter dess </div>
marker = """                  <option value="arima">arima</option>
                </select>
              </div>"""
if marker in html and 'new-zone' not in html:
    html = html.replace(marker, marker + "\n" + zone_field)
    changes += 1
    print("✓ Elprisområde-väljare tillagd i formuläret")

# ── 4. createJob() — skicka bidding_zone ─────────────────────────────────────
old_create = "model: document.getElementById('new-model').value,"
new_create = """model: document.getElementById('new-model').value,
    bidding_zone: document.getElementById('new-zone') ? document.getElementById('new-zone').value : 'SE3',"""
if old_create in html and 'bidding_zone' not in html.split('createJob')[1].split('deleteJob')[0]:
    html = html.replace(old_create, new_create, 1)
    changes += 1
    print("✓ bidding_zone tillagd i createJob()")

# ── 5. loadOverviewJobs() — visa zon i tabellrader ──────────────────────────
# Hitta mönstret i loadOverviewJobs: efter model-badge, lägg till zon-badge
old_overview = '''<td><span class="badge badge-green">${j.model || "xgb"}</span></td>
        <td>${j.horizon_minutes} min</td>'''
new_overview = '''<td><span class="badge badge-green">${j.model || "xgb"}</span></td>
        <td><span class="badge badge-blue">${j.electricity_bidding_zone || "SE3"}</span></td>
        <td>${j.horizon_minutes} min</td>'''
count = html.count(old_overview)
if count > 0 and 'electricity_bidding_zone' not in html:
    html = html.replace(old_overview, new_overview)
    changes += count
    print(f"✓ Zon-badge tillagd i {count} tabellrad-template(s)")

# ── 6. Uppdatera colspan ────────────────────────────────────────────────────
html = html.replace('colspan="7"', 'colspan="8"')
html = html.replace('colspan="9"', 'colspan="10"')

# ── 7. Lägg till SE-patch statusdot i headern ───────────────────────────────
old_dots = '<div class="status-dot"><div class="dot" id="dot-smhi"></div>Open-Meteo</div>'
new_dots = old_dots + '\n      <div class="status-dot"><div class="dot" id="dot-sepatch"></div>SE-patch</div>'
if 'dot-sepatch' not in html and old_dots in html:
    html = html.replace(old_dots, new_dots)
    changes += 1
    print("✓ SE-patch statusdot tillagd i headern")

# ── 8. Uppdatera loadStatus() — sätt SE-patch dot ──────────────────────────
old_status = "setDot('dot-smhi', data.smhi?.ok);"
new_status = """setDot('dot-smhi', data.smhi?.ok);
    if (document.getElementById('dot-sepatch')) setDot('dot-sepatch', data.se_patch?.ok);"""
if old_status in html and 'dot-sepatch' not in html.split('loadStatus')[1].split('}')[5]:
    html = html.replace(old_status, new_status)
    changes += 1
    print("✓ SE-patch status i loadStatus()")

with open(FILE, "w", encoding="utf-8") as f:
    f.write(html)

print(f"\n{'='*50}")
print(f"Klart! {changes} ändringar applicerade.")
print(f"Backup sparad: {backup}")
print(f"Starta om containern för att testa.")
