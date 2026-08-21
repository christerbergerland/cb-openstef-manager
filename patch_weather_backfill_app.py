#!/usr/bin/env python3
"""Patch: Lägg till /api/weather/backfill endpoint i app.py
   Kör: python3 patch_weather_backfill_app.py
   Skapar backup automatiskt.
"""
import shutil, datetime

SRC = "app.py"
BAK = f"{SRC}.bak.weather_backfill.{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"

# Ankare: precis före "# ── API: Home Assistant Nordpool prices"
ANCHOR = """# ── API: Home Assistant Nordpool prices ───────────────────────────────────────"""

NEW_BLOCK = """# ── API: Väder-backfill (Open-Meteo Archive) ─────────────────────────────────

WEATHER_ZONES = {
    'SE1': {'name': 'Luleå',     'lat': 65.58, 'lon': 22.15},
    'SE2': {'name': 'Sundsvall', 'lat': 62.39, 'lon': 17.31},
    'SE3': {'name': 'Karlstad',  'lat': 59.41, 'lon': 13.48},
    'SE4': {'name': 'Malmö',     'lat': 55.60, 'lon': 13.00},
}

@app.route('/api/weather/backfill', methods=['POST'])
def backfill_weather():
    \"\"\"Backfill historisk väderdata från Open-Meteo Archive API.\"\"\"
    import time as _time
    data = request.json or {}
    area = data.get('area', 'SE3')
    start_date = data.get('start_date', '2022-01-01')
    end_date = data.get('end_date', '2026-08-21')
    bucket = data.get('bucket', INFLUX_BUCKET)

    if area not in WEATHER_ZONES:
        return jsonify({'error': f'Ogiltig zon: {area}'}), 400

    zone = WEATHER_ZONES[area]
    lat, lon = zone['lat'], zone['lon']

    # Open-Meteo archive API klarar max ~1 år per request
    # Dela upp i chunk om 365 dagar
    from datetime import date as _date
    d_start = _date.fromisoformat(start_date)
    d_end = _date.fromisoformat(end_date)

    if d_start >= d_end:
        return jsonify({'error': 'start_date måste vara före end_date'}), 400

    total_points = 0
    chunks_ok = 0
    chunks_fail = 0
    errors = []

    try:
        chunk_start = d_start
        while chunk_start < d_end:
            chunk_end = min(chunk_start + timedelta(days=364), d_end)

            url = (
                f"https://archive-api.open-meteo.com/v1/archive"
                f"?latitude={lat}&longitude={lon}"
                f"&start_date={chunk_start.isoformat()}&end_date={chunk_end.isoformat()}"
                f"&hourly=temperature_2m,wind_speed_10m,shortwave_radiation,cloud_cover"
                f"&timezone=UTC"
            )

            logger.info(f"Weather backfill {area}/{zone['name']}: {chunk_start} → {chunk_end}")

            try:
                resp = requests.get(url, timeout=60)
                resp.raise_for_status()
                om = resp.json()

                records = []
                for i, t_str in enumerate(om['hourly']['time']):
                    t = datetime.fromisoformat(t_str).replace(tzinfo=timezone.utc)
                    records.append({
                        'time': t,
                        'temp': om['hourly']['temperature_2m'][i],
                        'wind_speed': om['hourly']['wind_speed_10m'][i],
                        'radiation': om['hourly']['shortwave_radiation'][i],
                        'cloud_cover': om['hourly']['cloud_cover'][i],
                    })

                df = pd.DataFrame(records).set_index('time').dropna(how='all')

                if len(df) > 0:
                    client, write_api = get_influx_write()
                    write_api.write(
                        bucket=bucket, org=INFLUX_ORG,
                        record=df,
                        data_frame_measurement_name='weather_history',
                        data_frame_tag_columns=[],
                    )
                    # Lägg till tags manuellt via point-write
                    from influxdb_client import Point
                    points = []
                    for idx, row in df.iterrows():
                        p = Point('weather_history') \\
                            .tag('area', area) \\
                            .tag('location', zone['name']) \\
                            .field('temp', float(row['temp']) if pd.notna(row['temp']) else None) \\
                            .field('wind_speed', float(row['wind_speed']) if pd.notna(row['wind_speed']) else None) \\
                            .field('radiation', float(row['radiation']) if pd.notna(row['radiation']) else None) \\
                            .field('cloud_cover', float(row['cloud_cover']) if pd.notna(row['cloud_cover']) else None) \\
                            .time(idx)
                        points.append(p)
                    write_api.write(bucket=bucket, org=INFLUX_ORG, record=points)
                    client.close()
                    total_points += len(points)

                chunks_ok += 1
                _time.sleep(1)  # Rate limit

            except Exception as chunk_err:
                logger.error(f"Weather backfill chunk {chunk_start}→{chunk_end}: {chunk_err}")
                errors.append(f"{chunk_start}: {chunk_err}")
                chunks_fail += 1

            chunk_start = chunk_end + timedelta(days=1)

        return jsonify({
            'status': 'ok',
            'area': area,
            'location': zone['name'],
            'lat': lat, 'lon': lon,
            'start_date': start_date,
            'end_date': end_date,
            'total_points': total_points,
            'chunks_ok': chunks_ok,
            'chunks_failed': chunks_fail,
            'errors': errors[:5],
        })

    except Exception as e:
        logger.error(f"Weather backfill {area}: {e}")
        return jsonify({'error': str(e)}), 500


# ── API: Home Assistant Nordpool prices ───────────────────────────────────────"""

shutil.copy2(SRC, BAK)
print(f"Backup: {BAK}")

with open(SRC, 'r') as f:
    content = f.read()

if '/api/weather/backfill' in content:
    print("SKIP: /api/weather/backfill finns redan i app.py")
elif ANCHOR not in content:
    print("FEL: Kunde inte hitta ankarpunkten i app.py")
    print("Sök efter: '# ── API: Home Assistant Nordpool prices'")
else:
    content = content.replace(ANCHOR, NEW_BLOCK, 1)
    with open(SRC, 'w') as f:
        f.write(content)
    print("OK: /api/weather/backfill tillagt i app.py")
