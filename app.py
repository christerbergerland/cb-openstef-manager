#!/usr/bin/env python3
"""OpenSTEF Manager - Flask backend for data management."""

from flask import Flask, request, jsonify, send_from_directory, Response
import pymysql
import csv
import io
import json
import os
from dotenv import load_dotenv
load_dotenv()
import requests
from datetime import datetime, timezone
from influxdb_client import InfluxDBClient, WriteOptions
from influxdb_client.client.write_api import SYNCHRONOUS
import pandas as pd

app = Flask(__name__, static_folder='.')

# Config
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


def get_mysql():
    return pymysql.connect(
        host=MYSQL_HOST, port=MYSQL_PORT,
        user=MYSQL_USER, password=MYSQL_PASS,
        database=MYSQL_DB, cursorclass=pymysql.cursors.DictCursor
    )


def get_influx_write():
    client = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG)
    return client, client.write_api(write_options=SYNCHRONOUS)


@app.route('/')
def index():
    return send_from_directory('.', 'index.html')


# Prediction Jobs
@app.route('/api/jobs', methods=['GET'])
def list_jobs():
    try:
        conn = get_mysql()
        with conn.cursor() as cur:
            cur.execute("SELECT p.id, p.name, p.forecast_type, p.model, p.horizon_minutes, p.resolution_minutes, p.created, s.lat, s.lon, ps.system_id as sid FROM predictions p LEFT JOIN predictions_systems ps ON ps.prediction_id = p.id LEFT JOIN systems s ON s.sid = ps.system_id ORDER BY p.id")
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
            # 1. Skapa prediction job
            cur.execute(
                "INSERT INTO predictions (name, forecast_type, horizon_minutes, resolution_minutes, model, train_components, train_horizons_minutes) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (name, forecast_type, horizon_minutes, resolution_minutes, model, 1, train_horizons)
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
                    # Uppdatera koordinater om systemet redan finns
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

        conn.commit()
        conn.close()
        return jsonify({'id': new_id, 'status': 'created', 'system_tag': system_tag, 'lat': lat, 'lon': lon})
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
        return jsonify({'status': 'deleted'})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# CSV Upload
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


# Open-Meteo Weather
@app.route('/api/weather/fetch', methods=['POST'])
def fetch_weather():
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
        return jsonify({'error': str(e)}), 500


# Home Assistant Nordpool prices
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
        # Konvertera decimalpunkt till komma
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


# Delete InfluxDB data
@app.route('/api/influx/delete', methods=['POST'])
def delete_influx_data():
    data = request.json
    system = data.get('system', '')
    bucket = data.get('bucket', 'realised/autogen')
    if not system:
        return jsonify({'ok': False, 'error': 'system saknas'})
    try:
        from datetime import datetime, timezone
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


# Status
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

    return jsonify(status)



# -- Logg- och statusendpoint --------------------------------------------------
import glob
import subprocess

LOG_FILES = {
    "forecast": "/app/logs/forecast_465.log",
    "train": "/app/logs/train_465.log",
    "openstef_to_vtn": "/app/logs/openstef_to_vtn.log",
    "weather": "/app/logs/weather.log",
}

@app.route('/api/logs/status')
def logs_status():
    """Returnerar senaste status för varje jobb."""
    result = {}
    for name, path in LOG_FILES.items():
        try:
            # Läs sista 50 raderna
            with open(path, 'rb') as f:
                lines = f.readlines()[-50:]
                lines = [l.decode('utf-8', errors='replace').rstrip() for l in lines]

            last_success = None
            last_error = None
            for line in reversed(lines):
                low = line.lower()
                if not last_success and ('klar' in low or 'skapade event' in low or 'successful' in low or 'prognos klar' in low):
                    last_success = line.strip()
                if not last_error and ('error' in low or 'fel ' in low or 'exception' in low or 'misslyckades' in low or 'not found' in low):
                    last_error = line.strip()

            result[name] = {
                "ok": last_success is not None and (last_error is None or lines.index(last_success) > lines.index(last_error) if last_error and last_success and last_error in lines and last_success in lines else True),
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
    """Returnerar sista N raderna av en loggfil."""
    if name not in LOG_FILES:
        return jsonify({"error": f"Okänd logg: {name}", "valid": list(LOG_FILES.keys())}), 404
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

if __name__ == '__main__':
    print('OpenSTEF Manager startar pa http://0.0.0.0:5000')
    app.run(host='0.0.0.0', port=5000, debug=False)
