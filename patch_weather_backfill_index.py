#!/usr/bin/env python3
"""Patch: Lägg till väder-backfill-kort i index.html
   Kör: python3 patch_weather_backfill_index.py
   Skapar backup automatiskt.
"""
import shutil, datetime

SRC = "index.html"
BAK = f"{SRC}.bak.weather_backfill.{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"

# Ankare: slutet av automatisk hämtning-kortet, precis före REALTIME UPDATE
ANCHOR = """      </div>
    </div>

    <!-- REALTIME UPDATE -->"""

WEATHER_CARD = """      </div>

      <!-- VÄDER-BACKFILL -->
      <div class="card">
        <div class="card-title">🌡 Backfill — Historisk väderdata</div>
        <p style="color:var(--muted);margin-bottom:1rem;font-size:0.85rem">
          Hämta historisk väderdata från Open-Meteo Archive API.
          Parametrar: temperatur, vindhastighet, solinstrålning, molnighet.
        </p>
        <div class="grid-2">
          <div class="form-group">
            <label>Elprisområde / Ort</label>
            <select id="weather-bf-area">
              <option value="SE1">SE1 — Luleå (65.58, 22.15)</option>
              <option value="SE2">SE2 — Sundsvall (62.39, 17.31)</option>
              <option value="SE3" selected>SE3 — Karlstad (59.41, 13.48)</option>
              <option value="SE4">SE4 — Malmö (55.60, 13.00)</option>
            </select>
          </div>
          <div class="form-group">
            <label>InfluxDB Bucket</label>
            <input type="text" id="weather-bf-bucket" value="mybucket">
          </div>
          <div class="form-group">
            <label>Startdatum</label>
            <input type="date" id="weather-bf-start" value="2022-01-01">
          </div>
          <div class="form-group">
            <label>Slutdatum</label>
            <input type="date" id="weather-bf-end" value="2026-08-21">
          </div>
        </div>
        <button class="btn btn-primary" onclick="runWeatherBackfill()" id="weather-bf-btn">🌡 Starta väder-backfill</button>
        <div id="weather-bf-alert" style="margin-top:1rem"></div>
        <div id="weather-bf-progress" style="margin-top:0.5rem;color:var(--muted);font-size:0.85rem"></div>
      </div>
    </div>

    <!-- REALTIME UPDATE -->"""

# JS-funktion — läggs till precis före CSV Export-funktionen
JS_ANCHOR = "// ── CSV Export Spotpriser"

JS_BLOCK = """// ── Väder-backfill ────────────────────────────────────────────────────────────
async function runWeatherBackfill() {
  const btn = document.getElementById('weather-bf-btn');
  const area = document.getElementById('weather-bf-area').value;
  const startDate = document.getElementById('weather-bf-start').value;
  const endDate = document.getElementById('weather-bf-end').value;
  const bucket = document.getElementById('weather-bf-bucket').value;

  if (!startDate || !endDate) {
    showAlert('weather-bf-alert', '✗ Ange start- och slutdatum', 'error');
    return;
  }

  const days = Math.ceil((new Date(endDate) - new Date(startDate)) / 86400000);
  const est = Math.ceil(days / 365 * 2);  // ~2 sek per chunk (365 dagar)
  document.getElementById('weather-bf-progress').textContent =
    `Hämtar väderdata ${area} ${startDate} → ${endDate} (~${days} dagar, ~${est} sek)...`;
  btn.textContent = '⏳ Hämtar...';
  btn.disabled = true;

  try {
    const res = await fetch('/api/weather/backfill', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({area, start_date: startDate, end_date: endDate, bucket})
    });
    const data = await res.json();
    btn.textContent = '🌡 Starta väder-backfill';
    btn.disabled = false;

    if (!res.ok) {
      showAlert('weather-bf-alert', '✗ ' + data.error, 'error');
      document.getElementById('weather-bf-progress').textContent = '';
    } else {
      showAlert('weather-bf-alert',
        `✓ ${data.area}/${data.location}: ${data.total_points} datapunkter skrivna`, 'success');
      document.getElementById('weather-bf-progress').textContent =
        `Klart: ${data.area} (${data.location}) ${startDate} → ${endDate}, ${data.total_points} punkter, ${data.chunks_ok} chunks OK, ${data.chunks_failed} misslyckade`;
    }
  } catch(e) {
    btn.textContent = '🌡 Starta väder-backfill';
    btn.disabled = false;
    showAlert('weather-bf-alert', '✗ ' + e.message, 'error');
    document.getElementById('weather-bf-progress').textContent = '';
  }
}

  // ── CSV Export Spotpriser"""

shutil.copy2(SRC, BAK)
print(f"Backup: {BAK}")

with open(SRC, 'r') as f:
    content = f.read()

if 'weather-bf-area' in content:
    print("SKIP: Väder-backfill-kort finns redan i index.html")
else:
    ok = True
    if ANCHOR not in content:
        print("FEL: Kunde inte hitta HTML-ankare (automatisk hämtning → REALTIME UPDATE)")
        ok = False
    if JS_ANCHOR not in content:
        print("FEL: Kunde inte hitta JS-ankare ('// ── CSV Export Spotpriser')")
        ok = False
    if ok:
        content = content.replace(ANCHOR, WEATHER_CARD, 1)
        content = content.replace(JS_ANCHOR, JS_BLOCK, 1)
        with open(SRC, 'w') as f:
            f.write(content)
        print("OK: Väder-backfill-kort och JS tillagt i index.html")
