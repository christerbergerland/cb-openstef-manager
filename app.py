#!/usr/bin/env python3
"""OpenSTEF Manager - Flask backend for data management.
   Uppdaterad med Sverige-stöd (SE1-SE4 elprisområden).
"""

# ── SE-patch måste laddas INNAN openstef_dbc importeras ──────────────────────
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import openstef_se_patch
openstef_se_patch.apply()
# ─────────────────────────────────────────────────────────────────────────────

from flask import Flask, request, jsonify, send_from_directory, Response
import pymysql
import csv
import io
import json
import logging
from dotenv import load_dotenv
load_dotenv()
import requests
from datetime import datetime, timezone, timedelta
from influxdb_client import InfluxDBClient, WriteOptions
from influxdb_client.client.write_api import SYNCHRONOUS
import pandas as pd

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
logger = logging.getLogger("openstef-manager")

app = Flask(__name__, static_folder='.')

# ── Konfiguration ─────────────────────────────────────────────────────────────
MYSQL_HOST = os.getenv('sql_db_host', '172.18.0.5')
MYSQL_PORT = int(os.getenv('sql_db_port', '3306'))
MYSQL_USER = os.getenv('sql_db_username', 'root')
MYSQL_PASS = os.getenv('sql_db_password', 'root')
MYSQL_DB   = os.getenv('sql_db_database_name', 'tst_icarus')

INFLUX_URL   = os.getenv('influxdb_host', 'http://localhost') + ':' + os.getenv('influxdb_port', '8086')
INFLUX_TOKEN = os.getenv('influxdb_token', 'mytoken')
INFLUX_ORG   = os.getenv('influx_organization', 'myorg')
INFLUX_BUCKET = 'mybucket'
HA_URL = os.getenv('ha_url', '')
HA_TOKEN = os.getenv('ha_token', '')
HA_ENTITY = os.getenv('ha_entity', 'sensor.nordpool_kwh_se3_sek_2_00_0')

DEFAULT_LAT = 59.4150
DEFAULT_LON = 13.4750
DEFAULT_ZONE = os.environ.get("DEFAULT_BIDDING_ZONE", "SE3")

VALID_BIDDING_ZONES = ["SE1", "SE2", "SE3", "SE4"]


# ── MySQL ─────────────────────────────────────────────────────────────────────

def get_mysql():
    return pymysql.connect(
        host=MYSQL_HOST, port=MYSQL_PORT,
        user=MYSQL_USER, password=MYSQL_PASS,
        database=MYSQL_DB, cursorclass=pymysql.cursors.DictCursor
    )


def get_influx_write():
    client = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG)
    return client, client.write_api(write_options=SYNCHRONOUS)


def ensure_bidding_zone_column(conn):
    """Säkerställ att electricity_bidding_zone-kolumnen finns i predictions."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT COUNT(*) as cnt
            FROM information_schema.columns
            WHERE table_schema = DATABASE()
              AND table_name = 'predictions'
              AND column_name = 'electricity_bidding_zone'
        """)
        row = cur.fetchone()
        if row['cnt'] == 0:
            logger.info("Lägger till kolumn electricity_bidding_zone i predictions")
            cur.execute("""
                ALTER TABLE predictions
                ADD COLUMN electricity_bidding_zone VARCHAR(10) NOT NULL DEFAULT 'SE3'
            """)
            conn.commit()


# Kör vid uppstart
try:
    _conn = get_mysql()
    ensure_bidding_zone_column(_conn)
    _conn.close()
    logger.info("MySQL uppkopplad och schema verifierat (bidding_zone-kolumn OK)")
except Exception as e:
    logger.warning(f"MySQL ej tillgänglig vid uppstart: {e}")


# ── Statiska filer ────────────────────────────────────────────────────────────

@app.route('/')
def index():
    return send_from_directory('.', 'index.html')


# ── API: Jobs ─────────────────────────────────────────────────────────────────

@app.route('/api/jobs', methods=['GET'])
def list_jobs():
    try:
        conn = get_mysql()
        with conn.cursor() as cur:
            cur.execute("""
                SELECT p.id, p.name, p.forecast_type, p.model,
                       p.horizon_minutes, p.resolution_minutes, p.created,
                       COALESCE(p.electricity_bidding_zone, 'SE3') as electricity_bidding_zone,
                       s.lat, s.lon, ps.system_id as sid
                FROM predictions p
                LEFT JOIN predictions_systems ps ON ps.prediction_id = p.id
                LEFT JOIN systems s ON s.sid = ps.system_id
                ORDER BY p.id
            """)
            rows = cur.fetchall()
        conn.close()
        for r in rows:
            if r.get('created'):
                r['created'] = str(r['created'])
        return jsonify(rows)
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/jobs', methods=['POST'])
def create_job():
    data = request.json
    try:
        # Validera bidding zone
        bidding_zone = data.get('bidding_zone', data.get('electricity_bidding_zone', DEFAULT_ZONE)).upper()
        if bidding_zone not in VALID_BIDDING_ZONES:
            return jsonify({'error': f'Ogiltigt elprisområde: {bidding_zone}. Välj: {VALID_BIDDING_ZONES}'}), 400

        name = data['name']
        forecast_type = data.get('forecast_type', 'demand')
        horizon_minutes = int(data.get('horizon_minutes', 2880))
        resolution_minutes = int(data.get('resolution_minutes', 15))
        model = data.get('model', 'xgb')
        lat = float(data.get('lat', DEFAULT_LAT))
        lon = float(data.get('lon', DEFAULT_LON))
        system_tag = data.get('sid', data.get('system_tag', '')).strip()
        train_horizons = json.dumps([60, horizon_minutes] if horizon_minutes > 60 else [horizon_minutes])

        conn = get_mysql()
        with conn.cursor() as cur:
            # 1. Skapa prediction job med bidding_zone
            cur.execute(
                """INSERT INTO predictions
                   (name, forecast_type, horizon_minutes, resolution_minutes,
                    model, train_components, train_horizons_minutes,
                    electricity_bidding_zone)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (name, forecast_type, horizon_minutes, resolution_minutes,
                 model, 1, train_horizons, bidding_zone)
            )
            new_id = cur.lastrowid

            # 2. Skapa system i systems-tabellen om det inte finns
            if system_tag:
                cur.execute("SELECT sid FROM systems WHERE sid = %s", (system_tag,))
                if not cur.fetchone():
                    cur.execute(
                        "INSERT INTO systems (sid, origin, lat, lon, timezone, freq, polarity, autoupdate, measurements_customer_api_key_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                        (system_tag, 'p1meter', lat, lon, 'Europe/Stockholm', resolution_minutes, 1, 1, 199)
                    )
                else:
                    cur.execute("UPDATE systems SET lat=%s, lon=%s WHERE sid=%s", (lat, lon, system_tag))

                # 3. Koppla system till prediction job
                cur.execute(
                    "INSERT INTO predictions_systems (prediction_id, system_id, factor) VALUES (%s, %s, %s) ON DUPLICATE KEY UPDATE factor=1",
                    (new_id, system_tag, 1.0)
                )

            # 4. Koppla default kvantiler
            cur.execute("SELECT id FROM quantile_sets LIMIT 1")
            qs = cur.fetchone()
            if qs:
                cur.execute(
                    "INSERT INTO predictions_quantile_sets (prediction_id, quantile_set_id) VALUES (%s, %s)",
                    (new_id, qs['id'])
                )

            # 5. Lägg till ort i weatherforecastlocations
            if lat and lon and name:
                cur.execute('SELECT input_city FROM weatherforecastlocations WHERE ABS(lat-%s)<0.1 AND ABS(lon-%s)<0.1', (lat, lon))
                if not cur.fetchone():
                    cur.execute('INSERT INTO weatherforecastlocations (input_city, lat, lon, country, active) VALUES (%s, %s, %s, %s, 1)', (name, lat, lon, 'NL'))
        conn.commit()
        conn.close()
        logger.info(f"Skapat prediction job id={new_id} '{name}' zone={bidding_zone} ({lat},{lon})")
        return jsonify({'id': new_id, 'status': 'created', 'system_tag': system_tag, 'bidding_zone': bidding_zone, 'lat': lat, 'lon': lon})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/jobs/<int:jid>', methods=['DELETE'])
def delete_job(jid):
    try:
        conn = get_mysql()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM customers_predictions WHERE prediction_id = %s", (jid,))
            cur.execute("DELETE FROM energy_split_coefs WHERE pid = %s", (jid,))
            cur.execute("DELETE FROM hyper_param_values WHERE prediction_id = %s", (jid,))
            cur.execute("DELETE FROM predictions_quantile_sets WHERE prediction_id = %s", (jid,))
            cur.execute("DELETE FROM solarspecs WHERE pid = %s", (jid,))
            cur.execute("DELETE FROM windspecs WHERE pid = %s", (jid,))
            cur.execute("DELETE FROM predictions_systems WHERE prediction_id = %s", (jid,))
            cur.execute("DELETE FROM customers_predictions WHERE prediction_id = %s", (jid,))
            cur.execute("DELETE FROM predictions WHERE id = %s", (jid,))
        conn.commit()
        conn.close()
        logger.info(f"Borttaget prediction job pid={jid}")
        return jsonify({'status': 'deleted'})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route("/api/jobs/<int:jid>", methods=["PUT"])
def update_job(jid):
    data = request.json
    try:
        name = data.get("name")
        forecast_type = data.get("forecast_type", "demand")
        horizon_minutes = int(data.get("horizon_minutes", 2880))
        resolution_minutes = int(data.get("resolution_minutes", 15))
        model = data.get("model", "xgb")
        lat = float(data.get("lat", 0))
        lon = float(data.get("lon", 0))
        sid = data.get("sid", "").strip()
        train_horizons = json.dumps([60, horizon_minutes] if horizon_minutes > 60 else [horizon_minutes])

        # Hantera bidding_zone
        new_zone = data.get('bidding_zone', data.get('electricity_bidding_zone', '')).upper()
        zone_update = ""
        zone_val = []
        if new_zone:
            if new_zone not in VALID_BIDDING_ZONES:
                return jsonify({'error': f'Ogiltigt elprisområde: {new_zone}'}), 400
            zone_update = ", electricity_bidding_zone=%s"
            zone_val = [new_zone]

        conn = get_mysql()
        with conn.cursor() as cur:
            cur.execute(
                f"UPDATE predictions SET name=%s, forecast_type=%s, horizon_minutes=%s, resolution_minutes=%s, model=%s, train_horizons_minutes=%s{zone_update} WHERE id=%s",
                (name, forecast_type, horizon_minutes, resolution_minutes, model, train_horizons, *zone_val, jid)
            )
            if sid:
                cur.execute("SELECT sid FROM systems WHERE sid=%s", (sid,))
                if cur.fetchone():
                    cur.execute("UPDATE systems SET lat=%s, lon=%s WHERE sid=%s", (lat, lon, sid))
                else:
                    cur.execute("INSERT INTO systems (sid, origin, lat, lon, timezone, freq, polarity, autoupdate, measurements_customer_api_key_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)", (sid, "p1meter", lat, lon, "Europe/Stockholm", resolution_minutes, 1, 1, 199))
                cur.execute("INSERT INTO predictions_systems (prediction_id, system_id, factor) VALUES (%s, %s, %s) ON DUPLICATE KEY UPDATE factor=1", (jid, sid, 1.0))
        conn.commit()
        conn.close()
        logger.info(f"Uppdaterade pid={jid}: {list(data.keys())}")
        return jsonify({"status": "updated", "id": jid})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ── API: CSV Upload ──────────────────────────────────────────────────────────

@app.route('/api/upload/preview', methods=['POST'])
def preview_csv():
    try:
        f = request.files['file']
        content = f.read().decode('utf-8-sig')
        sep = ';' if ';' in content.split('\n')[0] else ','
        df = pd.read_csv(io.StringIO(content), sep=sep, decimal=',', nrows=5)
        return jsonify({'columns': list(df.columns), 'preview': df.astype(str).to_dict('records'), 'separator': sep})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/upload/ingest', methods=['POST'])
def ingest_csv():
    try:
        f = request.files['file']
        bucket = request.form.get('bucket', INFLUX_BUCKET)
        measurement = request.form.get('measurement', 'load')
        time_col = request.form.get('time_col')
        value_col = request.form.get('value_col')
        system_tag = request.form.get('system_tag', '').strip()

        content = f.read().decode('utf-8-sig')
        sep = ';' if ';' in content.split('\n')[0] else ','
        df = pd.read_csv(io.StringIO(content), sep=sep, decimal=',')
        df[time_col] = pd.to_datetime(df[time_col], format='mixed')
        df = df.set_index(time_col)
        df.index = df.index.tz_localize('Europe/Stockholm', ambiguous='NaT', nonexistent='NaT').tz_convert('UTC')
        df = df[df.index.notna()]
        df[value_col] = pd.to_numeric(df[value_col].astype(str).str.replace(',', '.'), errors='coerce')
        df = df[[value_col]].dropna()
        df.columns = ['output']
        tag_columns = []
        if system_tag:
            df['system'] = system_tag
            tag_columns = ['system']

        client, write_api = get_influx_write()
        write_api.write(bucket=bucket, org=INFLUX_ORG, record=df, data_frame_measurement_name=measurement, data_frame_tag_columns=tag_columns)
        client.close()
        return jsonify({'status': 'ok', 'rows': len(df)})
    except Exception as e:
        return jsonify({'error': str(e)}), 500



# ── API: Ellevio CSV-import ──────────────────────────────────────────────────

@app.route('/api/upload/ellevio', methods=['POST'])
def ingest_ellevio():
    """Importera Ellevio-formaterade CSV-filer direkt.
    Ellevio-format: semikolon-separerat, decimalt komma,
    header-rad börjar med 'date', första raden kan vara #Created-kommentar.
    """
    try:
        files = request.files.getlist('files')
        if not files:
            files = [request.files['file']]

        bucket = request.form.get('bucket', 'realised/autogen')
        measurement = request.form.get('measurement', 'power')
        system_tag = request.form.get('system_tag', 'Skoghall_uttag_System_1')

        from zoneinfo import ZoneInfo
        TZ_SE = ZoneInfo('Europe/Stockholm')
        total_rows = 0
        total_files = 0
        errors = []

        for f in files:
            fname = f.filename or 'unknown'
            try:
                content = f.read().decode('utf-8-sig')
                rows = []
                for line in content.splitlines():
                    line = line.strip()
                    if not line or line.startswith('#') or line.lower().startswith('date'):
                        continue
                    parts = line.rstrip(';').split(';')
                    if len(parts) < 2:
                        continue
                    date_str = parts[0].strip()
                    val_str = parts[1].strip().replace(',', '.')
                    try:
                        val = float(val_str)
                    except ValueError:
                        continue
                    try:
                        local_dt = datetime.strptime(date_str, '%Y-%m-%d %H:%M')
                        local_dt = local_dt.replace(tzinfo=TZ_SE)
                        utc_dt = local_dt.astimezone(timezone.utc)
                    except ValueError:
                        continue
                    rows.append({'time': utc_dt, 'output': val})

                if not rows:
                    errors.append(f'{fname}: inga rader')
                    continue

                df = pd.DataFrame(rows).set_index('time')
                tag_columns = []
                if system_tag:
                    df['system'] = system_tag
                    tag_columns = ['system']

                client, write_api = get_influx_write()
                write_api.write(
                    bucket=bucket, org=INFLUX_ORG, record=df,
                    data_frame_measurement_name=measurement,
                    data_frame_tag_columns=tag_columns
                )
                client.close()
                total_rows += len(df)
                total_files += 1
                logger.info(f'Ellevio import: {fname} -> {len(df)} rader')
            except Exception as fe:
                errors.append(f'{fname}: {str(fe)}')

        result = {
            'status': 'ok' if total_files > 0 else 'error',
            'files_processed': total_files,
            'total_rows': total_rows,
        }
        if errors:
            result['errors'] = errors
        return jsonify(result)

    except Exception as e:
        logger.error(f'Ellevio import error: {e}')
        return jsonify({'error': str(e)}), 500


# ── API: Open-Meteo Weather ──────────────────────────────────────────────────

@app.route('/api/weather/fetch', methods=['POST'])
def fetch_weather():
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
            p = Point('weather') \
                .tag('source', 'open_meteo') \
                .tag('location', location) \
                .field('temp', float(om['hourly']['temperature_2m'][i]) if om['hourly']['temperature_2m'][i] is not None else None) \
                .field('windspeed', float(om['hourly']['windspeed_10m'][i]) if om['hourly']['windspeed_10m'][i] is not None else None) \
                .field('cloud_cover', float(om['hourly']['cloudcover'][i]) if om['hourly']['cloudcover'][i] is not None else None) \
                .field('precipitation', float(om['hourly']['precipitation'][i]) if om['hourly']['precipitation'][i] is not None else None) \
                .field('humidity', float(om['hourly']['relativehumidity_2m'][i]) if om['hourly']['relativehumidity_2m'][i] is not None else None) \
                .field('radiation', float(om['hourly']['direct_radiation'][i]) if om['hourly']['direct_radiation'][i] is not None else None) \
                .time(t)
            points.append(p)

        write_api.write(bucket=bucket, org=INFLUX_ORG, record=points)
        client.close()
        return jsonify({'status': 'ok', 'rows': len(points), 'lat': lat, 'lon': lon, 'area': area, 'location': location, 'source': 'Open-Meteo'})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ── API: Väder-backfill (Open-Meteo Archive) ─────────────────────────────────

WEATHER_ZONES = {
    'SE1': {'name': 'Luleå',     'lat': 65.58, 'lon': 22.15},
    'SE2': {'name': 'Sundsvall', 'lat': 62.39, 'lon': 17.31},
    'SE3': {'name': 'Karlstad',  'lat': 59.41, 'lon': 13.48},
    'SE4': {'name': 'Malmö',     'lat': 55.60, 'lon': 13.00},
}

@app.route('/api/weather/backfill', methods=['POST'])
def backfill_weather():
    """Backfill historisk väderdata från Open-Meteo Archive API."""
    import time as _time
    data = request.json or {}
    # Slå upp stationsnamn från pid
    pid = data.get("pid")
    name = data.get("name", "")
    if pid and not name:
        try:
            conn = get_mysql()
            with conn.cursor() as cur:
                cur.execute("SELECT name FROM predictions WHERE id=%s", (pid,))
                row = cur.fetchone()
                if row: name = row["name"]
            conn.close()
        except: pass
    if not name: name = "unknown"
    area = data.get('area', 'SE3')
    start_date = data.get('start_date', '2022-01-01')
    end_date = data.get('end_date', '2026-08-21')
    bucket = data.get('bucket', 'forecast_latest/autogen')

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
                f"&hourly=temperature_2m,wind_speed_10m,shortwave_radiation,cloud_cover,precipitation"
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
                        'precipitation': om['hourly']['precipitation'][i],
                    })

                df = pd.DataFrame(records).set_index('time').dropna(how='all')

                if len(df) > 0:
                    client, write_api = get_influx_write()
                    from influxdb_client import Point
                    points = []
                    for idx, row in df.iterrows():
                        p = Point('weather') \
                            .tag('source', 'open_meteo') \
                            .tag('input_city', name) \
                            .field('temp', float(row['temp']) if pd.notna(row['temp']) else None) \
                            .field('windspeed', float(row['wind_speed']) if pd.notna(row['wind_speed']) else None) \
                            .field('radiation', float(row['radiation']) if pd.notna(row['radiation']) else None) \
                            .field('cloud_cover', int(row['cloud_cover']) if pd.notna(row['cloud_cover']) else None) \
                            .field('precipitation', float(row['precipitation']) if pd.notna(row['precipitation']) else None) \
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


# ── API: Home Assistant Nordpool prices ───────────────────────────────────────

@app.route('/api/prices/fetch_ha', methods=['POST'])
def fetch_prices_ha():
    data = request.json
    ha_url = data.get('ha_url', '') or HA_URL
    ha_token = data.get('ha_token', '') or HA_TOKEN
    entity = data.get('entity', '') or HA_ENTITY
    bucket = data.get('bucket', INFLUX_BUCKET)

    try:
        headers = {'Authorization': f'Bearer {ha_token}'}
        r = requests.get(f"{ha_url}/api/states/{entity}", headers=headers, timeout=15, verify=False)
        r.raise_for_status()
        state = r.json()
        attrs = state.get('attributes', {})

        records = []
        for key in ['raw_today', 'raw_tomorrow']:
            for item in attrs.get(key, []):
                if not item.get('start') or item.get('value') is None:
                    continue
                t = datetime.fromisoformat(item['start']).astimezone(timezone.utc).replace(tzinfo=timezone.utc)
                price_kwh = float(item['value'])
                records.append({
                    'time': t,
                    'price_sek_kwh': price_kwh,
                })

        if not records:
            return jsonify({'error': 'Inga prisdata i HA-entiteten'}), 404

        df = pd.DataFrame(records).set_index('time')
        client, write_api = get_influx_write()
        write_api.write(bucket=bucket, org=INFLUX_ORG, record=df, data_frame_measurement_name='spot_price')
        client.close()
        return jsonify({'status': 'ok', 'rows': len(df), 'entity': entity})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ── API: Spotpriser via elprisetjustnu.se (NYTT — SE-patch) ──────────────────

@app.route('/api/prices/fetch', methods=['POST'])
def fetch_prices():
    """
    Hämta spotpriser från elprisetjustnu.se för ett givet elprisområde.
    Stödjer SE1, SE2, SE3, SE4.
    Skriver till InfluxDB.
    """
    data = request.json or {}
    area = data.get('area', DEFAULT_ZONE).upper()
    bucket = data.get('bucket', INFLUX_BUCKET)

    if area not in VALID_BIDDING_ZONES:
        return jsonify({'error': f'Ogiltigt elprisområde: {area}. Välj: {VALID_BIDDING_ZONES}'}), 400

    try:
        elpris_url = f"https://www.elprisetjustnu.se/api/v1/prices/{datetime.now().year}/{datetime.now().strftime('%m-%d')}_{area}.json"
        r = requests.get(elpris_url, timeout=15)

        if r.status_code != 200:
            logger.warning(f"fetch_prices: elprisetjustnu returnerade {r.status_code} för {area}")
            return jsonify({
                'area': area,
                'points_written': 0,
                'status': 'no_data',
                'message': f'Prisdata ej tillgänglig för {area} idag'
            })

        prices = r.json()

        client = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG)
        write_api = client.write_api(write_options=SYNCHRONOUS)
        from influxdb_client import Point
        from influxdb_client.domain.write_precision import WritePrecision

        points = []
        for entry in prices:
            try:
                ts_str = entry.get('time_start', '')
                ts = datetime.fromisoformat(ts_str).astimezone(timezone.utc)
                price_eur = float(entry.get('EUR_per_kWh', 0))
                price_sek = float(entry.get('SEK_per_kWh', 0))
                p = Point("spot_price") \
                    .tag("bidding_zone", area) \
                    .tag("area", area) \
                    .field("price_EUR_per_kWh", price_eur) \
                    .field("price_sek_kwh", price_sek) \
                    .time(ts, WritePrecision.S)
                points.append(p)
            except Exception as ex:
                logger.warning(f"Hoppar prispost: {ex}")

        if points:
            write_api.write(bucket=bucket, record=points)
        client.close()

        logger.info(f"Spotpriser: {len(points)} punkter för {area}")
        return jsonify({
            'area': area,
            'points_written': len(points),
            'rows': len(points),
            'status': 'ok'
        })

    except Exception as e:
        logger.error(f"fetch_prices {area}: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/prices/zones', methods=['GET'])
def list_zones():
    """Lista tillgängliga elprisområden."""
    zones = [
        {'id': 'SE1', 'name': 'SE1 — Norra Sverige (Luleå)',      'lat_hint': 67.0},
        {'id': 'SE2', 'name': 'SE2 — Norra mellansverige (Sundsvall)', 'lat_hint': 62.5},
        {'id': 'SE3', 'name': 'SE3 — Mellansverige (Stockholm)',   'lat_hint': 59.3},
        {'id': 'SE4', 'name': 'SE4 — Södra Sverige (Malmö)',       'lat_hint': 55.6},
    ]
    return jsonify(zones)


@app.route('/api/bidding-zones', methods=['GET'])
def bidding_zones():
    """Returnera lista med svenska elprisområden."""
    return jsonify(VALID_BIDDING_ZONES)


@app.route('/api/prices/backfill', methods=['POST'])
def backfill_prices():
    """
    Hämta historiska spotpriser från elprisetjustnu.se för ett datumintervall.
    API:t har data från 2022 och framåt.
    Före 2025-10-01: 24 timpriser/dag, efter: 96 kvartspriser/dag.
    """
    data = request.json or {}
    area = data.get('area', DEFAULT_ZONE).upper()
    bucket = data.get('bucket', INFLUX_BUCKET)
    start_date = data.get('start_date', '')
    end_date = data.get('end_date', '')

    if area not in VALID_BIDDING_ZONES:
        return jsonify({'error': f'Ogiltigt elprisområde: {area}'}), 400
    if not start_date or not end_date:
        return jsonify({'error': 'Ange start_date och end_date (YYYY-MM-DD)'}), 400

    try:
        d_start = datetime.strptime(start_date, '%Y-%m-%d').date()
        d_end = datetime.strptime(end_date, '%Y-%m-%d').date()
    except ValueError:
        return jsonify({'error': 'Ogiltigt datumformat. Använd YYYY-MM-DD'}), 400

    if d_start > d_end:
        return jsonify({'error': 'start_date måste vara före end_date'}), 400

    max_days = (d_end - d_start).days + 1
    if max_days > 1500:
        return jsonify({'error': f'Max ~4 år (1500 dagar) åt gången, begärde {max_days} dagar'}), 400

    try:
        from influxdb_client import Point
        from influxdb_client.domain.write_precision import WritePrecision
        import time as _time

        client = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG)
        write_api = client.write_api(write_options=SYNCHRONOUS)

        total_points = 0
        days_ok = 0

        # Kolla vilka dagar som redan finns i InfluxDB
        existing_days = set()
        try:
            flux_q = f'from(bucket: "{bucket}") |> range(start: {d_start.isoformat()}T00:00:00Z, stop: {(d_end + timedelta(days=1)).isoformat()}T00:00:00Z) |> filter(fn: (r) => r._measurement == "spot_price" and r.area == "{area}" and r._field == "price_sek_kwh") |> aggregateWindow(every: 1d, fn: count) |> filter(fn: (r) => r._value > 0)'
            tables = client.query_api().query(flux_q)
            for table in tables:
                for record in table.records:
                    existing_days.add(record.get_time().strftime("%Y-%m-%d"))
            logger.info(f"InfluxDB har redan {len(existing_days)} dagar med priser för {area}")
        except Exception as eq:
            logger.warning(f"Kunde inte kolla InfluxDB: {eq}")
        days_fail = 0
        current = d_start
        while current <= d_end:
            # Hoppa över dagar som redan finns i InfluxDB
            if current.strftime("%Y-%m-%d") in existing_days:
                days_ok += 1
                current += timedelta(days=1)
                continue
            url = f"https://www.elprisetjustnu.se/api/v1/prices/{current.year}/{current.strftime('%m-%d')}_{area}.json"
            try:
                r = requests.get(url, timeout=15)
                if r.status_code != 200:
                    days_fail += 1
                    current += timedelta(days=1)
                    continue

                prices = r.json()
                points = []
                for entry in prices:
                    try:
                        ts = datetime.fromisoformat(entry['time_start']).astimezone(timezone.utc)
                        p = Point("spot_price") \
                            .tag("bidding_zone", area) \
                            .tag("area", area) \
                            .field("price_EUR_per_kWh", float(entry.get('EUR_per_kWh', 0))) \
                            .field("price_sek_kwh", float(entry.get('SEK_per_kWh', 0))) \
                            .time(ts, WritePrecision.S)
                        points.append(p)
                    except Exception:
                        pass

                if points:
                    write_api.write(bucket=bucket, record=points)
                    total_points += len(points)
                days_ok += 1

            except Exception as ex:
                logger.warning(f"Backfill {current} {area}: {ex}")
                days_fail += 1

            current += timedelta(days=1)
            # Rate limit — max ~2 req/s för att vara snäll mot API:t
            _time.sleep(0.5)

        client.close()
        logger.info(f"Backfill klart: {area} {start_date}→{end_date}, {total_points} punkter, {days_ok} dagar OK, {days_fail} missade")
        return jsonify({
            'status': 'ok',
            'area': area,
            'start_date': start_date,
            'end_date': end_date,
            'total_points': total_points,
            'days_ok': days_ok,
            'days_failed': days_fail,
        })

    except Exception as e:
        logger.error(f"Backfill {area}: {e}")
        return jsonify({'error': str(e)}), 500


# ── API: Spotpris CSV-export ─────────────────────────────────────────────────

@app.route('/api/prices/export', methods=['GET'])
def export_prices_csv():
    """Exportera historiska spotpriser från InfluxDB som CSV."""
    area = request.args.get('area', 'SE3')
    start_date = request.args.get('start_date', '2022-01-01')
    end_date = request.args.get('end_date', '2026-08-17')
    bucket = request.args.get('bucket', 'mybucket')

    if area not in ('SE1', 'SE2', 'SE3', 'SE4'):
        return jsonify({"error": "Ogiltig zon"}), 400

    flux_query = f'''
    from(bucket: "{bucket}")
      |> range(start: {start_date}T00:00:00+02:00, stop: {end_date}T23:59:59+01:00)
      |> filter(fn: (r) => r._measurement == "spot_price")
      |> filter(fn: (r) => r.area == "{area}")
      |> filter(fn: (r) => r._field == "price_EUR_per_kWh" or r._field == "price_sek_kwh")
      |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
      |> sort(columns: ["_time"])
    '''

    try:
        client = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG)
        query_api = client.query_api()
        result = query_api.query(flux_query)

        output = io.StringIO()
        writer = csv.writer(output, delimiter=';')
        writer.writerow(['timestamp', 'area', 'price_EUR_per_kWh', 'price_sek_kwh'])

        row_count = 0
        for table in result:
            for record in table.records:
                writer.writerow([
                    record.get_time().astimezone(__import__('zoneinfo').ZoneInfo('Europe/Stockholm')).strftime('%Y-%m-%d %H:%M'),
                    area,
                    record.values.get('price_EUR_per_kWh', ''),
                    record.values.get('price_sek_kwh', '')
                ])
                row_count += 1

        if row_count == 0:
            return jsonify({"error": f"Ingen data hittades för {area} {start_date} → {end_date}"}), 404

        logger.info(f"CSV export: {area} {start_date}→{end_date}, {row_count} rader")

        csv_data = output.getvalue()
        filename = f'spotpriser_{area}_{start_date}_{end_date}.csv'
        return Response(
            csv_data,
            mimetype='text/csv',
            headers={'Content-Disposition': f'attachment; filename={filename}'}
        )
    except Exception as e:
        logger.error(f"CSV export error: {e}")
        return jsonify({"error": str(e)}), 500


# ── API: Export ──────────────────────────────────────────────────────────────

@app.route('/api/export/forecast', methods=['GET'])
def export_forecast():
    pid = request.args.get('pid', '')
    bucket = request.args.get('bucket', 'forecast_latest/autogen')
    hours = int(request.args.get('hours', 48))
    measurement = request.args.get('measurement', 'prediction')

    try:
        client = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG)
        query_api = client.query_api()
        pid_filter = f'|> filter(fn: (r) => r["pid"] == "{pid}")' if pid else ''
        flux = f'''
from(bucket: "{bucket}")
  |> range(start: -{hours}h, stop: 2099-01-01T00:00:00Z)
  |> filter(fn: (r) => r["_measurement"] == "{measurement}")
  {pid_filter}
  |> filter(fn: (r) => r["_field"] == "forecast" or r["_field"] == "stdev" or
            r["_field"] == "quantile_P05" or r["_field"] == "quantile_P50" or
            r["_field"] == "quantile_P95" or r["_field"] == "tAhead")
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  |> sort(columns: ["_time"])
'''
        tables = query_api.query(flux)
        client.close()

        rows = []
        for table in tables:
            for record in table.records:
                rows.append({
                    'timestamp': record.get_time().strftime('%Y-%m-%d %H:%M:%S'),
                    'pid': record.values.get('pid', ''),
                    'customer': record.values.get('customer', ''),
                    'forecast': record.values.get('forecast', ''),
                    'stdev': record.values.get('stdev', ''),
                    'tAhead': record.values.get('tAhead', ''),
                    'quantile_P05': record.values.get('quantile_P05', ''),
                    'quantile_P50': record.values.get('quantile_P50', ''),
                    'quantile_P95': record.values.get('quantile_P95', ''),
                })

        if not rows:
            return jsonify({'error': 'Ingen prognosdata hittades'}), 404

        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=rows[0].keys(), delimiter=';')
        writer.writeheader()
        for row in rows:
            for key in ['forecast','stdev','quantile_P05','quantile_P50','quantile_P95','tAhead']:
                if row[key] != '':
                    row[key] = str(row[key]).replace('.', ',')
        writer.writerows(rows)
        filename = f"prognos_{pid or 'alla'}_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
        return Response(output.getvalue(), mimetype='text/csv',
                        headers={'Content-Disposition': f'attachment; filename={filename}'})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/export/jobs', methods=['GET'])
def export_jobs():
    try:
        conn = get_mysql()
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM predictions ORDER BY id")
            pids = [str(r['id']) for r in cur.fetchall()]
        conn.close()
        return jsonify(pids)
    except Exception as e:
        return jsonify([])


# ── API: Delete InfluxDB data ────────────────────────────────────────────────

@app.route('/api/influx/delete', methods=['POST'])
def delete_influx_data():
    data = request.json
    system = data.get('system', '')
    bucket = data.get('bucket', 'realised/autogen')
    if not system:
        return jsonify({'ok': False, 'error': 'system saknas'})
    try:
        client, _ = get_influx_write()
        delete_api = client.delete_api()
        start = datetime(2020, 1, 1, tzinfo=timezone.utc)
        stop = datetime(2099, 1, 1, tzinfo=timezone.utc)
        delete_api.delete(start, stop,
            predicate=f'_measurement="power" AND system="{system}"',
            bucket=bucket, org=INFLUX_ORG)
        client.close()
        return jsonify({'ok': True})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)})


# ── API: Status ──────────────────────────────────────────────────────────────

@app.route('/api/status', methods=['GET'])
def get_status():
    status = {}
    try:
        conn = get_mysql()
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) as n FROM predictions")
            status['mysql'] = {'ok': True, 'jobs': cur.fetchone()['n']}
        conn.close()
    except Exception as e:
        status['mysql'] = {'ok': False, 'error': str(e)}

    try:
        client = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG)
        health = client.health()
        status['influxdb'] = {'ok': health.status == 'pass'}
        client.close()
    except Exception as e:
        status['influxdb'] = {'ok': False, 'error': str(e)}

    try:
        r = requests.get('https://api.open-meteo.com/v1/forecast?latitude=59.38&longitude=13.51&hourly=temperature_2m&forecast_days=1', timeout=5)
        status['smhi'] = {'ok': r.status_code == 200, 'source': 'Open-Meteo'}
    except Exception:
        status['smhi'] = {'ok': False}

    # SE-patch status
    status['se_patch'] = {'ok': True, 'country_fix': 'active', 'bidding_zones': VALID_BIDDING_ZONES}

    return jsonify(status)


# ── API: Kör pipelines ──────────────────────────────────────────────────────

@app.route('/api/run/train', methods=['POST'])
def run_train():
    import subprocess
    pid = request.json.get('pid') if request.is_json else None
    if pid:
        cmd = ['python', '-c', f"""
from datetime import UTC, datetime
from openstef.tasks.utils.predictionjobloop import PredictionJobLoop
from openstef.tasks.utils.taskcontext import TaskContext
from openstef.tasks.train_model import train_model_task
from openstef.enums import ModelType
from openstef_dbc.database import DataBase
from openstef_dbc.log import logging
from app_settings import AppSettings
Settings = AppSettings()
logging.configure_logging(loglevel=Settings.loglevel, runtime_env=Settings.env)
database = DataBase(Settings)
model_type = [ml.value for ml in ModelType]
datetime_now = datetime.now(tz=UTC)
with TaskContext('train_model', Settings, database) as context:
    PredictionJobLoop(context, model_type=model_type, debug_pid={pid}).map(
        train_model_task, context, datetime_end=datetime_now
    )
"""]
    else:
        cmd = ['python', 'train_model.py']
    result = subprocess.run(
        cmd,
        capture_output=True, text=True, cwd=os.path.dirname(__file__),
        env={**os.environ, 'sql_db_host': 'openstef-mysql', 'sql_db_port': '3306', 'influxdb_host': 'http://openstef-reference-influxdb-1', 'api_url': 'http://openstef-nginx:80', 'teams_alert_url': 'http://127.0.0.1:1', 'teams_monitoring_url': 'http://127.0.0.1:1', 'PYTHONIOENCODING': 'utf-8'}
    )
    if result.returncode == 0:
        # Kopiera figures från MLflow till nginx för Grafana-visning
        if pid:
            try:
                import glob, shutil
                mlruns_base = '/nginx/volumes/data/icarus/visuals/trained_models'
                nginx_base = '/app/nginx/volumes/data/trained_models'
                nginx_icarus = '/app/nginx/volumes/data/icarus/visuals/trained_models'
                import requests as req
                mlflow_url = os.getenv('paths_mlflow_tracking_uri', 'http://mlflow:8099')
                exp_resp = req.get(f'{mlflow_url}/api/2.0/mlflow/experiments/get-by-name?experiment_name={pid}', timeout=5)
                exp_id = exp_resp.json().get('experiment', {}).get('experiment_id', str(pid)) if exp_resp.ok else str(pid)
                pattern = f'{mlruns_base}/mlruns/{exp_id}/*/artifacts/figures/*.html'
                files = sorted(glob.glob(pattern))
                if files:
                    os.makedirs(f'{nginx_base}/{pid}', exist_ok=True)
                    os.makedirs(f'{nginx_icarus}/{pid}', exist_ok=True)
                    for f_path in files:
                        shutil.copy2(f_path, f'{nginx_base}/{pid}/')
                        shutil.copy2(f_path, f'{nginx_icarus}/{pid}/')
            except Exception as e:
                pass
        return jsonify({'message': 'Traning klar!'})
    else:
        return jsonify({'error': 'Traning misslyckades: ' + result.stderr[-500:]})


@app.route('/api/run/forecast', methods=['POST'])
def run_forecast():
    import subprocess
    result = subprocess.run(
        ['python', 'make_prediction.py'],
        capture_output=True, text=True, cwd=os.path.dirname(__file__),
        env={**os.environ, 'sql_db_host': 'openstef-mysql', 'sql_db_port': '3306', 'influxdb_host': 'http://openstef-reference-influxdb-1', 'api_url': 'http://openstef-nginx:80', 'teams_alert_url': 'http://127.0.0.1:1', 'teams_monitoring_url': 'http://127.0.0.1:1', 'PYTHONIOENCODING': 'utf-8'}
    )
    if result.returncode == 0:
        return jsonify({'message': 'Prognos klar!'})
    else:
        return jsonify({'error': 'Prognos misslyckades: ' + result.stderr[-500:]})


# ── Start ─────────────────────────────────────────────────────────────────────


# -- Logg- och statusendpoint --------------------------------------------------
LOG_FILES = {
    "forecast": "/app/logs/forecast_465.log",
    "train": "/app/logs/train_465.log",
    "openstef_to_vtn": "/app/logs/openstef_to_vtn.log",
    "weather": "/app/logs/weather.log",
    "alarm": "/app/logs/alarm.log",
}

@app.route('/api/logs/status')
def logs_status():
    result = {}
    for name, path in LOG_FILES.items():
        try:
            with open(path, 'rb') as f:
                lines = f.readlines()[-50:]
                lines = [l.decode('utf-8', errors='replace').rstrip() for l in lines]
            last_success = None
            last_error = None
            for line in reversed(lines):
                low = line.lower()
                if not last_success and ('klar' in low or 'skapade event' in low or 'successful' in low or 'prognos klar' in low):
                    last_success = line.strip()
                if not last_error and ('error' in low or 'fel ' in low or 'exception' in low or 'not found' in low):
                    last_error = line.strip()
            # Alarm-logg: inga alarm = OK
            if name == 'alarm':
                has_alarm = any('PROGNOS' in l or 'MISSLYCKADES' in l or 'EJ UPPDATERAD' in l for l in lines)
                result[name] = {
                    "ok": not has_alarm,
                    "last_success": "Inga aktiva alarm" if not has_alarm else None,
                    "last_error": last_error if has_alarm else None,
                    "last_line": lines[-1] if lines else None,
                }
            else:
                result[name] = {
                    "ok": last_success is not None and (last_error is None or (last_success in lines and last_error in lines and lines.index(last_success) > lines.index(last_error))),
                    "last_success": last_success,
                    "last_error": last_error,
                    "last_line": lines[-1] if lines else None,
                }
        except FileNotFoundError:
            result[name] = {"ok": False, "last_success": None, "last_error": "Loggfil saknas", "last_line": None}
        except Exception as e:
            result[name] = {"ok": False, "last_success": None, "last_error": str(e), "last_line": None}
    return jsonify(result)

@app.route('/api/logs/<name>')
def logs_tail(name):
    if name not in LOG_FILES:
        return jsonify({"error": "Okand logg", "valid": list(LOG_FILES.keys())}), 404
    n = request.args.get('lines', 30, type=int)
    n = min(n, 200)
    try:
        with open(LOG_FILES[name], 'rb') as f:
            lines = f.readlines()[-n:]
            lines = [l.decode('utf-8', errors='replace').rstrip() for l in lines]
        return jsonify({"name": name, "lines": lines, "count": len(lines)})
    except FileNotFoundError:
        return jsonify({"error": "Loggfil saknas"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500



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
        cur.execute("SELECT id, name, forecast_type FROM predictions WHERE id = %s", (pid,))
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
                resp = tc.post('/api/run/train', json={'pid': int(pid)},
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

if __name__ == '__main__':
    print('OpenSTEF Manager startar pa http://0.0.0.0:5000')
    app.run(host='0.0.0.0', port=5000, debug=False)
