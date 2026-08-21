#!/usr/bin/env python3
"""Patch: Fixa /api/weather/fetch — lägg till area/location-tags, skriv till weather_history.
   Kör: python3 patch_weather_fetch_tags.py
"""
import shutil, datetime

SRC = "app.py"
BAK = f"{SRC}.bak.weather_fetch_tags.{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"

OLD = """def fetch_weather():
    data = request.json
    lat = float(data.get('lat', DEFAULT_LAT))
    lon = float(data.get('lon', DEFAULT_LON))
    bucket = data.get('bucket', INFLUX_BUCKET)

    try:
        url = (
            f"https://api.open-meteo.com/v1/forecast"
            f"?latitude={lat}&longitude={lon}"
            f"&hourly=temperature_2m,windspeed_10m,cloudcover,precipitation,relativehumidity_2m,direct_radiation"
            f"&forecast_days=10&timezone=UTC"
        )
        resp = requests.get(url, timeout=15)
        resp.raise_for_status()
        om = resp.json()

        records = []
        for i, t_str in enumerate(om['hourly']['time']):
            t = datetime.fromisoformat(t_str).replace(tzinfo=timezone.utc)
            records.append({
                'time': t,
                'temp': om['hourly']['temperature_2m'][i],
                'wind_speed': om['hourly']['windspeed_10m'][i],
                'cloud_cover': om['hourly']['cloudcover'][i],
                'precipitation': om['hourly']['precipitation'][i],
                'humidity': om['hourly']['relativehumidity_2m'][i],
                'radiation': om['hourly']['direct_radiation'][i],
            })

        df = pd.DataFrame(records).set_index('time').dropna(how='all')
        client, write_api = get_influx_write()
        write_api.write(bucket=bucket, org=INFLUX_ORG, record=df, data_frame_measurement_name='weather_forecast')
        client.close()
        return jsonify({'status': 'ok', 'rows': len(df), 'lat': lat, 'lon': lon, 'source': 'Open-Meteo'})
    except Exception as e:
        return jsonify({'error': str(e)}), 500"""

NEW = """def fetch_weather():
    data = request.json
    lat = float(data.get('lat', DEFAULT_LAT))
    lon = float(data.get('lon', DEFAULT_LON))
    area = data.get('area', '')
    location = data.get('location', '')
    bucket = data.get('bucket', INFLUX_BUCKET)

    # Auto-detect area/location från koordinater om ej angivna
    if not area:
        for z, info in WEATHER_ZONES.items():
            if abs(info['lat'] - lat) < 0.5 and abs(info['lon'] - lon) < 0.5:
                area = z
                location = info['name']
                break

    try:
        url = (
            f"https://api.open-meteo.com/v1/forecast"
            f"?latitude={lat}&longitude={lon}"
            f"&hourly=temperature_2m,windspeed_10m,cloudcover,precipitation,relativehumidity_2m,direct_radiation"
            f"&forecast_days=10&timezone=UTC"
        )
        resp = requests.get(url, timeout=15)
        resp.raise_for_status()
        om = resp.json()

        from influxdb_client import Point
        client, write_api = get_influx_write()

        points = []
        for i, t_str in enumerate(om['hourly']['time']):
            t = datetime.fromisoformat(t_str).replace(tzinfo=timezone.utc)
            p = Point('weather_history') \\
                .tag('area', area) \\
                .tag('location', location) \\
                .field('temp', float(om['hourly']['temperature_2m'][i]) if om['hourly']['temperature_2m'][i] is not None else None) \\
                .field('wind_speed', float(om['hourly']['windspeed_10m'][i]) if om['hourly']['windspeed_10m'][i] is not None else None) \\
                .field('cloud_cover', float(om['hourly']['cloudcover'][i]) if om['hourly']['cloudcover'][i] is not None else None) \\
                .field('precipitation', float(om['hourly']['precipitation'][i]) if om['hourly']['precipitation'][i] is not None else None) \\
                .field('humidity', float(om['hourly']['relativehumidity_2m'][i]) if om['hourly']['relativehumidity_2m'][i] is not None else None) \\
                .field('radiation', float(om['hourly']['direct_radiation'][i]) if om['hourly']['direct_radiation'][i] is not None else None) \\
                .time(t)
            points.append(p)

        write_api.write(bucket=bucket, org=INFLUX_ORG, record=points)
        client.close()
        return jsonify({'status': 'ok', 'rows': len(points), 'lat': lat, 'lon': lon, 'area': area, 'location': location, 'source': 'Open-Meteo'})
    except Exception as e:
        return jsonify({'error': str(e)}), 500"""

shutil.copy2(SRC, BAK)
print(f"Backup: {BAK}")

with open(SRC, 'r') as f:
    content = f.read()

if "area = data.get('area', '')" in content and "def fetch_weather" in content:
    print("SKIP: fetch_weather redan patchad med area-tags")
elif OLD not in content:
    print("FEL: Kunde inte hitta fetch_weather-funktionen i förväntat format")
else:
    content = content.replace(OLD, NEW, 1)
    with open(SRC, 'w') as f:
        f.write(content)
    print("OK: fetch_weather patchad — skriver till weather_history med area/location-tags")
