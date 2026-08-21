#!/usr/bin/env python3
"""Patch: Lägg till CSV-export-kort i index.html (efter backfill-kortet)
   Kör: python3 patch_csv_export_index.py
   Skapar backup: index.html.bak.csv_export
"""
import shutil, datetime

SRC = "index.html"
BAK = f"{SRC}.bak.csv_export.{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"

# Ankare: slutet av backfill-kortet, precis före "Automatisk hämtning"-kortet
ANCHOR = """      </div>

<div class="card">
        <div class="card-title">⏱ Automatisk hämtning</div>"""

CSV_CARD = """      </div>

      <!-- CSV EXPORT SPOTPRISER -->
      <div class="card">
        <div class="card-title">📥 Exportera spotpriser (CSV)</div>
        <p style="color:var(--muted);margin-bottom:1rem;font-size:0.85rem">
          Ladda ned historiska spotpriser från InfluxDB som CSV-fil (semikolon-separerad).
        </p>
        <div class="grid-2">
          <div class="form-group">
            <label>Elprisområde</label>
            <select id="csv-export-area">
              <option value="SE1">SE1</option>
              <option value="SE2">SE2</option>
              <option value="SE3" selected>SE3</option>
              <option value="SE4">SE4</option>
            </select>
          </div>
          <div class="form-group">
            <label>InfluxDB Bucket</label>
            <input type="text" id="csv-export-bucket" value="mybucket">
          </div>
          <div class="form-group">
            <label>Startdatum</label>
            <input type="date" id="csv-export-start" value="2022-01-01">
          </div>
          <div class="form-group">
            <label>Slutdatum</label>
            <input type="date" id="csv-export-end" value="2026-08-17">
          </div>
        </div>
        <button class="btn btn-primary" onclick="exportSpotCSV()" id="csv-export-btn">📥 Ladda ned CSV</button>
        <div id="csv-export-alert" style="margin-top:1rem"></div>
      </div>

<div class="card">
        <div class="card-title">⏱ Automatisk hämtning</div>"""

# JS-funktion — läggs till precis före </script> i slutet
JS_ANCHOR = "// ── Backfill ────────────────────────────────────────────────────────────────"

JS_BLOCK = """// ── CSV Export Spotpriser ─────────────────────────────────────────────────────
  function exportSpotCSV() {
    const area = document.getElementById('csv-export-area').value;
    const start = document.getElementById('csv-export-start').value;
    const end = document.getElementById('csv-export-end').value;
    const bucket = document.getElementById('csv-export-bucket').value;
    if (!start || !end) {
      showAlert('csv-export-alert', '✗ Ange start- och slutdatum', 'error');
      return;
    }
    const url = `/api/prices/export?area=${area}&start_date=${start}&end_date=${end}&bucket=${bucket}`;
    // Testa först att data finns
    const btn = document.getElementById('csv-export-btn');
    btn.textContent = '⏳ Hämtar...';
    btn.disabled = true;
    fetch(url)
      .then(res => {
        btn.textContent = '📥 Ladda ned CSV';
        btn.disabled = false;
        if (!res.ok) {
          return res.json().then(d => { throw new Error(d.error || 'Okänt fel'); });
        }
        // Trigga nedladdning
        return res.blob().then(blob => {
          const a = document.createElement('a');
          a.href = URL.createObjectURL(blob);
          a.download = `spotpriser_${area}_${start}_${end}.csv`;
          a.click();
          URL.revokeObjectURL(a.href);
          showAlert('csv-export-alert', `✓ ${area} ${start} → ${end} nedladdad`, 'success');
        });
      })
      .catch(e => {
        btn.textContent = '📥 Ladda ned CSV';
        btn.disabled = false;
        showAlert('csv-export-alert', '✗ ' + e.message, 'error');
      });
  }

// ── Backfill ────────────────────────────────────────────────────────────────"""

shutil.copy2(SRC, BAK)
print(f"Backup: {BAK}")

with open(SRC, 'r') as f:
    content = f.read()

if 'csv-export-area' in content:
    print("SKIP: CSV-export-kort finns redan i index.html")
else:
    ok = True
    if ANCHOR not in content:
        print("FEL: Kunde inte hitta HTML-ankare (backfill-kort → automatisk hämtning)")
        ok = False
    if JS_ANCHOR not in content:
        print("FEL: Kunde inte hitta JS-ankare ('// ── Backfill ──')")
        ok = False

    if ok:
        content = content.replace(ANCHOR, CSV_CARD, 1)
        content = content.replace(JS_ANCHOR, JS_BLOCK, 1)
        with open(SRC, 'w') as f:
            f.write(content)
        print("OK: CSV-export-kort och JS tillagt i index.html")
