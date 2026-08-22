#!/usr/bin/env python3
"""
Patch: Lägg till hela kedjan för ny station i openstef-manager.
Kör på TC: cd ~/openstef-manager-custom && python3 patch_station_chain.py

Baserat på nuvarande state (git tag: pre-station-chain):
  - app.py: /api/weather/backfill FINNS redan (rad 387)
  - app.py: /api/prices/backfill FINNS redan (rad 625)
  - app.py: /api/train FINNS redan (rad 916)
  - app.py: create_job hanterar bidding_zone redan (rad 142)
  - index.html: createJob() saknar bidding_zone + weather_variables
  - index.html: formuläret saknar elprisområde + vädervariabler
  - index.html: saknar station-setup-kedjan

Lägger till:
  app.py:  POST /api/station/setup (orkestrator)
           GET  /api/weather/variables
  index.html: Elprisområde SE1-SE4 knappar
               Vädervariabler-checklist
               Station Setup-panel med hela kedjan
               JS-funktioner
"""
import os, sys, shutil, re

BASE = os.path.expanduser("~/openstef-manager-custom")
APP = os.path.join(BASE, "app.py")
HTML = os.path.join(BASE, "index.html")


def patch_app():
    with open(APP, 'r', encoding='utf-8') as f:
        code = f.read()

    changes = []

    if '/api/station/setup' in code:
        print("  ⚠ /api/station/setup finns redan — hoppar över")
        return changes

    # Hitta "if __name__" eller slutet av filen
    insert_marker = "if __name__"
    if insert_marker in code:
        pos = code.index(insert_marker)
    else:
        pos = len(code)

    new_code = '''

# ── API: Station Setup Orchestrator ──────────────────────────────────────────

@app.route('/api/station/setup', methods=['POST'])
def station_setup():
    """Kör hela kedjan för en ny station:
    1. Verifiera att prediction job finns
    2. Hämta historisk väderdata (Open-Meteo Archive)
    3. Hämta historiska spotpriser (elprisetjustnu.se)
    4. Starta träning
    """
    data = request.json
    pid = data.get('pid')
    if not pid:
        return jsonify({'error': 'pid krävs'}), 400

    lat = float(data.get('lat', DEFAULT_LAT))
    lon = float(data.get('lon', DEFAULT_LON))
    bidding_zone = data.get('electricity_bidding_zone', 'SE3')
    weather_vars = data.get('weather_variables',
        'temperature_2m,windspeed_10m,cloudcover,precipitation,relativehumidity_2m,direct_radiation')
    start_date = data.get('start_date', '2022-01-01')
    end_date = data.get('end_date', datetime.now(timezone.utc).strftime('%Y-%m-%d'))
    run_training = data.get('run_training', True)
    bucket = data.get('bucket', INFLUX_BUCKET)

    steps = []

    # Steg 1: Verifiera prediction job
    try:
        conn = get_mysql()
        cur = conn.cursor(pymysql.cursors.DictCursor)
        cur.execute("SELECT id, name, forecast_type FROM prediction_jobs WHERE id = %s", (pid,))
        job = cur.fetchone()
        conn.close()
        if job:
            steps.append({'step': 'verify_job', 'status': 'ok',
                          'message': f"Job {pid}: {job.get('name', '')} ({job.get('forecast_type', '')})"})
        else:
            steps.append({'step': 'verify_job', 'status': 'error',
                          'message': f'Job {pid} finns inte — skapa det först'})
            return jsonify({'status': 'error', 'steps': steps}), 400
    except Exception as e:
        steps.append({'step': 'verify_job', 'status': 'error', 'message': str(e)})
        return jsonify({'status': 'error', 'steps': steps}), 500

    # Steg 2: Hämta historisk väderdata
    try:
        with app.test_client() as tc:
            resp = tc.post('/api/weather/backfill', json={
                'lat': lat, 'lon': lon,
                'start_date': start_date, 'end_date': end_date,
                'weather_variables': weather_vars,
                'pid': str(pid), 'bucket': bucket
            }, content_type='application/json')
            wr = resp.get_json()
            if wr and wr.get('status') == 'ok':
                steps.append({'step': 'weather_backfill', 'status': 'ok',
                              'message': f"{wr.get('rows', 0)} väderrader ({start_date} → {end_date})"})
            else:
                steps.append({'step': 'weather_backfill', 'status': 'error',
                              'message': (wr or {}).get('error', 'Okänt fel')})
    except Exception as e:
        steps.append({'step': 'weather_backfill', 'status': 'error', 'message': str(e)})

    # Steg 3: Hämta historiska spotpriser
    try:
        area = bidding_zone.replace('_', '').upper()
        if area not in ('SE1', 'SE2', 'SE3', 'SE4'):
            area = 'SE3'
        with app.test_client() as tc:
            resp = tc.post('/api/prices/backfill', json={
                'area': area,
                'start_date': start_date,
                'end_date': end_date,
                'bucket': bucket
            }, content_type='application/json')
            pr = resp.get_json()
            if pr and pr.get('status') == 'ok':
                steps.append({'step': 'price_backfill', 'status': 'ok',
                              'message': f"Spotpriser {area} ({start_date} → {end_date})"})
            else:
                msg = (pr or {}).get('error', 'Okänt fel')
                steps.append({'step': 'price_backfill', 'status': 'warning', 'message': msg})
    except Exception as e:
        steps.append({'step': 'price_backfill', 'status': 'warning', 'message': str(e)})

    # Steg 4: Träning
    if run_training:
        try:
            with app.test_client() as tc:
                resp = tc.post('/api/train', json={'pid': int(pid)},
                               content_type='application/json')
                tr = resp.get_json()
                if tr and tr.get('status') == 'ok':
                    steps.append({'step': 'training', 'status': 'ok',
                                  'message': f"Träning startad för pid {pid}"})
                else:
                    steps.append({'step': 'training', 'status': 'error',
                                  'message': (tr or {}).get('error', 'Träningsfel')})
        except Exception as e:
            steps.append({'step': 'training', 'status': 'error', 'message': str(e)})

    all_ok = all(s['status'] == 'ok' for s in steps)
    return jsonify({'status': 'ok' if all_ok else 'partial', 'pid': pid, 'steps': steps})


@app.route('/api/weather/variables', methods=['GET'])
def weather_variables_list():
    """Tillgängliga vädervariabler med metadata."""
    return jsonify([
        {'id': 'temperature_2m', 'name': 'Temperatur', 'unit': '°C', 'default': True},
        {'id': 'windspeed_10m', 'name': 'Vindhastighet', 'unit': 'km/h', 'default': True},
        {'id': 'cloudcover', 'name': 'Molnighet', 'unit': '%', 'default': True},
        {'id': 'precipitation', 'name': 'Nederbörd', 'unit': 'mm', 'default': True},
        {'id': 'relativehumidity_2m', 'name': 'Luftfuktighet', 'unit': '%', 'default': True},
        {'id': 'direct_radiation', 'name': 'Direkt solinstrålning', 'unit': 'W/m²', 'default': True},
        {'id': 'diffuse_radiation', 'name': 'Diffus solinstrålning', 'unit': 'W/m²', 'default': False},
        {'id': 'shortwave_radiation', 'name': 'Kortvågsstrålning (GHI)', 'unit': 'W/m²', 'default': False},
        {'id': 'snowfall', 'name': 'Snöfall', 'unit': 'cm', 'default': False},
        {'id': 'surface_pressure', 'name': 'Lufttryck', 'unit': 'hPa', 'default': False},
        {'id': 'winddirection_10m', 'name': 'Vindriktning', 'unit': '°', 'default': False},
        {'id': 'windgusts_10m', 'name': 'Vindbyar', 'unit': 'km/h', 'default': False},
    ])

'''
    code = code[:pos] + new_code + code[pos:]
    changes.append("/api/station/setup")
    changes.append("/api/weather/variables")

    with open(APP, 'w', encoding='utf-8') as f:
        f.write(code)
    return changes


def patch_html():
    with open(HTML, 'r', encoding='utf-8') as f:
        html = f.read()

    changes = []

    # ═══════════════════════════════════════════════════════════════
    # A. Lägg till elprisområde + vädervariabler före "Skapa"-knappen
    # ═══════════════════════════════════════════════════════════════
    CREATE_BTN = '<button class="btn btn-primary" onclick="createJob()">➕ Skapa prediction job</button>'

    if 'zone-selector' not in html and CREATE_BTN in html:
        new_fields = '''
              <!-- Elprisområde -->
              <div class="form-group">
                <label>Elprisområde</label>
                <div id="zone-selector" style="display:flex;gap:6px;margin-top:4px">
                  <button type="button" class="zone-btn" data-zone="SE1" onclick="selectZone(this)" style="flex:1;padding:8px 4px;border:1px solid var(--border,#2d3748);border-radius:6px;background:transparent;color:var(--text,#e2e8f0);cursor:pointer;font-size:0.8rem;transition:all 0.15s">SE1</button>
                  <button type="button" class="zone-btn" data-zone="SE2" onclick="selectZone(this)" style="flex:1;padding:8px 4px;border:1px solid var(--border,#2d3748);border-radius:6px;background:transparent;color:var(--text,#e2e8f0);cursor:pointer;font-size:0.8rem;transition:all 0.15s">SE2</button>
                  <button type="button" class="zone-btn selected" data-zone="SE3" onclick="selectZone(this)" style="flex:1;padding:8px 4px;border:1px solid var(--accent,#00e5ff);border-radius:6px;background:rgba(0,229,255,0.1);color:var(--accent,#00e5ff);cursor:pointer;font-size:0.8rem;font-weight:600;transition:all 0.15s">SE3</button>
                  <button type="button" class="zone-btn" data-zone="SE4" onclick="selectZone(this)" style="flex:1;padding:8px 4px;border:1px solid var(--border,#2d3748);border-radius:6px;background:transparent;color:var(--text,#e2e8f0);cursor:pointer;font-size:0.8rem;transition:all 0.15s">SE4</button>
                </div>
                <input type="hidden" id="new-bidding-zone" value="SE3">
              </div>

              <!-- Vädervariabler -->
              <div class="form-group" style="margin-top:0.5rem">
                <label>Vädervariabler (Open-Meteo)</label>
                <div id="weather-vars-grid" style="display:grid;grid-template-columns:1fr 1fr;gap:2px;margin-top:4px;font-size:0.78rem">
                  <label style="display:flex;align-items:center;gap:5px;padding:4px;cursor:pointer"><input type="checkbox" class="weather-var" value="temperature_2m" checked> 🌡 Temperatur</label>
                  <label style="display:flex;align-items:center;gap:5px;padding:4px;cursor:pointer"><input type="checkbox" class="weather-var" value="windspeed_10m" checked> 💨 Vindhastighet</label>
                  <label style="display:flex;align-items:center;gap:5px;padding:4px;cursor:pointer"><input type="checkbox" class="weather-var" value="cloudcover" checked> ☁ Molnighet</label>
                  <label style="display:flex;align-items:center;gap:5px;padding:4px;cursor:pointer"><input type="checkbox" class="weather-var" value="precipitation" checked> 🌧 Nederbörd</label>
                  <label style="display:flex;align-items:center;gap:5px;padding:4px;cursor:pointer"><input type="checkbox" class="weather-var" value="relativehumidity_2m" checked> 💧 Luftfuktighet</label>
                  <label style="display:flex;align-items:center;gap:5px;padding:4px;cursor:pointer"><input type="checkbox" class="weather-var" value="direct_radiation" checked> ☀ Direkt solstrålning</label>
                  <label style="display:flex;align-items:center;gap:5px;padding:4px;cursor:pointer"><input type="checkbox" class="weather-var" value="diffuse_radiation"> 🌤 Diffus solstrålning</label>
                  <label style="display:flex;align-items:center;gap:5px;padding:4px;cursor:pointer"><input type="checkbox" class="weather-var" value="shortwave_radiation"> 📡 GHI</label>
                  <label style="display:flex;align-items:center;gap:5px;padding:4px;cursor:pointer"><input type="checkbox" class="weather-var" value="snowfall"> ❄ Snöfall</label>
                  <label style="display:flex;align-items:center;gap:5px;padding:4px;cursor:pointer"><input type="checkbox" class="weather-var" value="surface_pressure"> 🔽 Lufttryck</label>
                  <label style="display:flex;align-items:center;gap:5px;padding:4px;cursor:pointer"><input type="checkbox" class="weather-var" value="winddirection_10m"> 🧭 Vindriktning</label>
                  <label style="display:flex;align-items:center;gap:5px;padding:4px;cursor:pointer"><input type="checkbox" class="weather-var" value="windgusts_10m"> 🌬 Vindbyar</label>
                </div>
              </div>

'''
        html = html.replace(CREATE_BTN, new_fields + '        ' + CREATE_BTN)
        changes.append("Elprisområde SE1-SE4")
        changes.append("Vädervariabler-checklist")

    # ═══════════════════════════════════════════════════════════════
    # B. Uppdatera createJob() — lägg till bidding_zone + weather_variables
    # ═══════════════════════════════════════════════════════════════
    OLD_CREATE = """    model: document.getElementById('new-model').value,
  };"""

    NEW_CREATE = """    model: document.getElementById('new-model').value,
    electricity_bidding_zone: (document.getElementById('new-bidding-zone') || {}).value || 'SE3',
    weather_variables: getSelectedWeatherVars(),
  };"""

    if 'electricity_bidding_zone' not in html.split('createJob')[1].split('}')[0] if 'createJob' in html else True:
        if OLD_CREATE in html:
            html = html.replace(OLD_CREATE, NEW_CREATE)
            changes.append("createJob: bidding_zone + weather_variables")

    # ═══════════════════════════════════════════════════════════════
    # C. Lägg till Station Setup-panel efter "Befintliga prediction jobs"
    # ═══════════════════════════════════════════════════════════════
    if 'station-setup-chain' not in html:
        JOBS_TITLE = '📋 Befintliga prediction jobs'
        if JOBS_TITLE in html:
            # Hitta slutet av jobs-card (nästa </div>\n      </div> efter tabellen)
            jobs_pos = html.index(JOBS_TITLE)
            # Sök efter </table> efter den positionen
            table_end = html.find('</table>', jobs_pos)
            if table_end > 0:
                # Hitta stängande </div> för card
                card_end = table_end
                for _ in range(3):
                    card_end = html.find('</div>', card_end + 1)
                if card_end > 0:
                    insert_at = card_end + 6

                    setup_panel = '''

      <!-- ═══ STATION SETUP — HELA KEDJAN ═══ -->
      <div id="station-setup-chain" class="card" style="margin-top:1.5rem;border:1px solid var(--accent,#00e5ff)">
        <div class="card-title" style="color:var(--accent,#00e5ff)">🚀 Sätt upp station — hela kedjan</div>
        <p style="font-size:0.78rem;color:var(--muted,#8892b0);margin-bottom:1rem;line-height:1.5">
          Kör automatiskt: verifiera job → hämta väderhistorik → hämta spotpriser → starta träning.<br>
          <strong style="color:var(--text,#e2e8f0)">Kräver: skapat prediction job + uppladdad förbrukningsdata.</strong>
        </p>

        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.8rem;margin-bottom:1rem">
          <div class="form-group">
            <label>Prediction job</label>
            <select id="setup-pid" style="width:100%">
              <option value="">- Välj job -</option>
            </select>
          </div>
          <div class="form-group">
            <label>Historik från</label>
            <input type="date" id="setup-start-date" value="2022-01-01" style="width:100%">
          </div>
        </div>

        <label style="display:flex;align-items:center;gap:6px;font-size:0.78rem;color:var(--text,#e2e8f0);cursor:pointer;margin-bottom:1rem">
          <input type="checkbox" id="setup-run-training" checked> Kör träning direkt efter datahämtning
        </label>

        <button onclick="runStationSetup()" id="setup-btn" class="btn btn-primary" style="background:linear-gradient(135deg,#00e5ff,#7b2fff);border:none;font-weight:700;letter-spacing:0.05em">
          ▶ KÖR HELA KEDJAN
        </button>

        <div id="setup-progress" style="margin-top:1rem;display:none">
          <div style="font-size:0.7rem;text-transform:uppercase;color:var(--muted,#8892b0);margin-bottom:0.5rem">STATUS</div>
          <div id="setup-steps" style="font-family:monospace;font-size:0.8rem;line-height:1.8"></div>
        </div>
      </div>
'''
                    html = html[:insert_at] + setup_panel + html[insert_at:]
                    changes.append("Station Setup-panel (hela kedjan)")

    # ═══════════════════════════════════════════════════════════════
    # D. Lägg till JavaScript-funktioner
    # ═══════════════════════════════════════════════════════════════
    if 'runStationSetup' not in html:
        last_script = html.rfind('</script>')
        if last_script > 0:
            js = '''

    // ═══ ELPRISOMRÅDE ═══
    function selectZone(btn) {
      document.querySelectorAll('.zone-btn').forEach(b => {
        b.style.border = '1px solid var(--border,#2d3748)';
        b.style.background = 'transparent';
        b.style.color = 'var(--text,#e2e8f0)';
        b.style.fontWeight = '400';
        b.classList.remove('selected');
      });
      btn.style.border = '1px solid var(--accent,#00e5ff)';
      btn.style.background = 'rgba(0,229,255,0.1)';
      btn.style.color = 'var(--accent,#00e5ff)';
      btn.style.fontWeight = '600';
      btn.classList.add('selected');
      const h = document.getElementById('new-bidding-zone');
      if (h) h.value = btn.dataset.zone;
    }

    // ═══ VÄDERVARIABLER ═══
    function getSelectedWeatherVars() {
      const vars = [];
      document.querySelectorAll('.weather-var:checked').forEach(cb => vars.push(cb.value));
      return vars.length > 0 ? vars.join(',') : 'temperature_2m,windspeed_10m,cloudcover,precipitation,relativehumidity_2m,direct_radiation';
    }

    // Auto-uppdatera vädervariabler vid byte av forecast-typ
    const ftSel = document.getElementById('new-type');
    if (ftSel) {
      ftSel.addEventListener('change', function() {
        const isSolar = this.value.toLowerCase().includes('solar');
        document.querySelectorAll('.weather-var').forEach(cb => {
          if (['diffuse_radiation', 'shortwave_radiation'].includes(cb.value)) {
            cb.checked = isSolar;
          }
        });
      });
    }

    // ═══ STATION SETUP — POPULERA DROPDOWN ═══
    function populateSetupJobs() {
      fetch('/api/jobs')
        .then(r => r.json())
        .then(jobs => {
          const sel = document.getElementById('setup-pid');
          if (!sel) return;
          sel.innerHTML = '<option value="">- Välj job -</option>';
          (jobs || []).forEach(j => {
            const opt = document.createElement('option');
            opt.value = j.id;
            opt.textContent = j.id + ' — ' + j.name + ' (' + (j.forecast_type || 'demand') + ')';
            opt.dataset.lat = j.lat || '';
            opt.dataset.lon = j.lon || '';
            opt.dataset.zone = j.electricity_bidding_zone || 'SE3';
            sel.appendChild(opt);
          });
        }).catch(() => {});
    }
    populateSetupJobs();

    // Uppdatera dropdown efter att nytt job skapats
    const _origLoadJobs = window.loadJobs;
    if (typeof _origLoadJobs === 'function') {
      window.loadJobs = function() {
        _origLoadJobs.apply(this, arguments);
        setTimeout(populateSetupJobs, 1500);
      };
    }

    // ═══ STATION SETUP — KÖR KEDJAN ═══
    async function runStationSetup() {
      const sel = document.getElementById('setup-pid');
      const pid = sel.value;
      if (!pid) { alert('Välj ett prediction job först'); return; }

      const opt = sel.options[sel.selectedIndex];
      const lat = opt.dataset.lat;
      const lon = opt.dataset.lon;
      const zone = opt.dataset.zone || 'SE3';
      const startDate = document.getElementById('setup-start-date').value || '2022-01-01';
      const runTraining = document.getElementById('setup-run-training').checked;

      const btn = document.getElementById('setup-btn');
      btn.disabled = true;
      btn.textContent = '⏳ Kör kedjan...';
      btn.style.opacity = '0.6';

      const progress = document.getElementById('setup-progress');
      const stepsDiv = document.getElementById('setup-steps');
      progress.style.display = 'block';
      stepsDiv.innerHTML = '<div style="color:var(--accent,#00e5ff)">⏳ Startar...</div>';

      try {
        const resp = await fetch('/api/station/setup', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({
            pid: pid,
            lat: parseFloat(lat),
            lon: parseFloat(lon),
            electricity_bidding_zone: zone,
            weather_variables: getSelectedWeatherVars(),
            start_date: startDate,
            run_training: runTraining
          })
        });

        const result = await resp.json();
        stepsDiv.innerHTML = '';

        const icons = { ok: '✅', error: '❌', warning: '⚠️' };
        const colors = { ok: '#10b981', error: '#ef4444', warning: '#f59e0b' };
        const names = {
          verify_job: 'Verifiera prediction job',
          weather_backfill: 'Hämta väderhistorik (Open-Meteo)',
          price_backfill: 'Hämta spotpriser (elprisetjustnu.se)',
          training: 'Starta träning'
        };

        (result.steps || []).forEach(s => {
          const div = document.createElement('div');
          div.style.cssText = 'padding:6px 0;border-bottom:1px solid rgba(255,255,255,0.05);color:' + (colors[s.status] || '#e2e8f0');
          div.innerHTML = (icons[s.status] || '❓') + ' <strong>' + (names[s.step] || s.step) + '</strong> — ' + s.message;
          stepsDiv.appendChild(div);
        });

        const summary = document.createElement('div');
        summary.style.cssText = 'margin-top:0.8rem;padding:8px 12px;border-radius:6px;font-weight:600;';
        if (result.status === 'ok') {
          summary.style.background = 'rgba(16,185,129,0.1)';
          summary.style.color = '#10b981';
          summary.textContent = '✅ Alla steg klara! Stationen är redo.';
        } else {
          summary.style.background = 'rgba(245,158,11,0.1)';
          summary.style.color = '#f59e0b';
          summary.textContent = '⚠️ Vissa steg hade problem — se ovan.';
        }
        stepsDiv.appendChild(summary);

      } catch (err) {
        stepsDiv.innerHTML = '<div style="color:#ef4444">❌ Nätverksfel: ' + err.message + '</div>';
      }

      btn.disabled = false;
      btn.textContent = '▶ KÖR HELA KEDJAN';
      btn.style.opacity = '1';
    }
'''
            html = html[:last_script] + js + html[last_script:]
            changes.append("JavaScript: selectZone, getSelectedWeatherVars, runStationSetup, populateSetupJobs")

    with open(HTML, 'w', encoding='utf-8') as f:
        f.write(html)
    return changes


if __name__ == '__main__':
    print("═" * 55)
    print("  OPENSTEF STATION CHAIN PATCH")
    print("═" * 55)

    for f in [APP, HTML]:
        if not os.path.exists(f):
            print(f"❌ Hittar inte {f}")
            sys.exit(1)

    # Backup
    from datetime import datetime as dt
    ts = dt.now().strftime('%Y%m%d_%H%M%S')
    shutil.copy2(APP, f"{APP}.bak.{ts}")
    shutil.copy2(HTML, f"{HTML}.bak.{ts}")
    print(f"📦 Backup: app.py.bak.{ts}")
    print(f"📦 Backup: index.html.bak.{ts}")

    print(f"\n── app.py ──")
    for c in patch_app():
        print(f"  ✅ {c}")

    print(f"\n── index.html ──")
    for c in patch_html():
        print(f"  ✅ {c}")

    print(f"\n{'═' * 55}")
    print("Starta om: docker restart openstef-manager")
    print()
    print("Flöde:")
    print("  1. Skapa job (med elprisområde + vädervariabler)")
    print("  2. Ladda upp förbruknings-CSV")
    print("  3. Klicka KÖR HELA KEDJAN")
    print("═" * 55)
