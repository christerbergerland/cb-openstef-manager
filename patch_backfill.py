#!/usr/bin/env python3
"""patch_backfill.py — Lägg till backfill-sektion i Väder & Priser-panelen."""
import shutil
from datetime import datetime

FILE = "index.html"
backup = f"{FILE}.bak3.{datetime.now().strftime('%Y%m%d_%H%M%S')}"
shutil.copy2(FILE, backup)

with open(FILE, "r", encoding="utf-8") as f:
    html = f.read()

# 1. Hitta pris-sektionen i weather-panelen och lägg till backfill-kort
#    Lägg till efter HA Nordpool-knappen
backfill_card = '''
      <div class="card" style="margin-top:1.5rem">
        <div class="card-title">\U0001f4c5 Backfill — Historiska spotpriser</div>
        <p style="color:var(--muted);margin-bottom:1rem;font-size:0.85rem">
          Hämta historiska spotpriser från elprisetjustnu.se (data finns från 2022).
          Före okt 2025: timpriser, efter: 15-min priser.
        </p>
        <div class="grid-2">
          <div class="form-group">
            <label>Elprisområde</label>
            <select id="backfill-area">
              <option value="SE1">SE1 — Norra Sverige</option>
              <option value="SE2">SE2 — Norra mellansverige</option>
              <option value="SE3" selected>SE3 — Mellansverige</option>
              <option value="SE4">SE4 — Södra Sverige</option>
            </select>
          </div>
          <div class="form-group">
            <label>InfluxDB Bucket</label>
            <input type="text" id="backfill-bucket" value="mybucket">
          </div>
          <div class="form-group">
            <label>Startdatum</label>
            <input type="date" id="backfill-start" value="2022-01-01">
          </div>
          <div class="form-group">
            <label>Slutdatum</label>
            <input type="date" id="backfill-end" value="2026-08-17">
          </div>
        </div>
        <button class="btn btn-primary" onclick="runBackfill()" id="backfill-btn">\U0001f504 Starta backfill</button>
        <span class="spinner hidden" id="backfill-spinner"></span>
        <div id="backfill-alert" style="margin-top:1rem"></div>
        <div id="backfill-progress" style="margin-top:0.5rem;color:var(--muted);font-size:0.85rem"></div>
      </div>'''

# Hitta slutet av HA Nordpool-sektionen (efter fetchHAPrices-knappen)
# Lägg till före stängande </div> för panel-weather
# Sök efter crontab-sektionen som markerar slutet av weather-panelen
marker = '<div class="card-title">\u23f0 Automatisk hämtning</div>'
if marker in html and 'backfill-area' not in html:
    # Lägg till backfill-kort precis före crontab-kortet
    crontab_card_start = html.find(marker)
    # Backa till <div class="card"> före crontab
    card_start = html.rfind('<div class="card">', 0, crontab_card_start)
    html = html[:card_start] + backfill_card + '\n\n      ' + html[card_start:]
    print("✓ Backfill-kort tillagt i Väder & Priser")
else:
    # Alternativ: lägg till före </div> som stänger panel-weather
    if 'backfill-area' not in html:
        marker2 = 'id="panel-weather"'
        print("⚠ Kunde inte hitta crontab-markör, försöker alternativ infogning")
    else:
        print("⏭ Backfill redan tillagt")

# 2. Lägg till backfill JS-funktion
backfill_js = '''
// ── Backfill ────────────────────────────────────────────────────────────────
async function runBackfill() {
  const btn = document.getElementById('backfill-btn');
  const spinner = document.getElementById('backfill-spinner');
  const area = document.getElementById('backfill-area').value;
  const startDate = document.getElementById('backfill-start').value;
  const endDate = document.getElementById('backfill-end').value;
  const bucket = document.getElementById('backfill-bucket').value;

  if (!startDate || !endDate) {
    showAlert('backfill-alert', '\\u2717 Ange start- och slutdatum', 'error');
    return;
  }

  const days = Math.ceil((new Date(endDate) - new Date(startDate)) / 86400000) + 1;
  const est = Math.ceil(days * 0.5 / 60);
  if (!confirm(`Hämta ${days} dagar med priser för ${area}?\\nUppskattad tid: ~${est} min.\\nFortsätt?`)) return;

  btn.disabled = true;
  btn.textContent = '\\u23f3 Hämtar...';
  spinner.classList.remove('hidden');
  document.getElementById('backfill-progress').textContent = `Hämtar ${area} ${startDate} → ${endDate} (~${days} dagar, ~${est} min)...`;

  try {
    const res = await fetch('/api/prices/backfill', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ area, start_date: startDate, end_date: endDate, bucket })
    });
    const data = await res.json();
    spinner.classList.add('hidden');
    btn.disabled = false;
    btn.textContent = '\\U0001f504 Starta backfill';

    if (data.error) {
      showAlert('backfill-alert', '\\u2717 ' + data.error, 'error');
      document.getElementById('backfill-progress').textContent = '';
    } else {
      showAlert('backfill-alert',
        `\\u2713 Klart! ${data.total_points} prispunkter hämtade (${data.days_ok} dagar OK, ${data.days_failed} missade)`, 'success');
      document.getElementById('backfill-progress').textContent =
        `Senaste backfill: ${area} ${startDate} → ${endDate}, ${data.total_points} punkter`;
      log(`Backfill klart: ${area} ${data.total_points} punkter (${data.days_ok}d OK, ${data.days_failed}d miss)`, 'info');
    }
  } catch(e) {
    spinner.classList.add('hidden');
    btn.disabled = false;
    btn.textContent = '\\U0001f504 Starta backfill';
    showAlert('backfill-alert', '\\u2717 ' + e.message, 'error');
    document.getElementById('backfill-progress').textContent = '';
  }
}'''

# Infoga JS före "// ── Utils" eller "function showAlert"
js_marker = '// \u2500\u2500 Utils'
if js_marker in html and 'runBackfill' not in html:
    html = html.replace(js_marker, backfill_js + '\n' + js_marker)
    print("✓ Backfill JS-funktion tillagd")
elif 'runBackfill' not in html:
    js_marker2 = 'function showAlert'
    if js_marker2 in html:
        html = html.replace(js_marker2, backfill_js + '\n' + js_marker2)
        print("✓ Backfill JS-funktion tillagd (alt markör)")
else:
    print("⏭ Backfill JS redan tillagt")

with open(FILE, "w", encoding="utf-8") as f:
    f.write(html)

print(f"\nBackup: {backup}")
print("Klart!")
