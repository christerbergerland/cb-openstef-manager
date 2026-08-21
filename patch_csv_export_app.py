#!/usr/bin/env python3
"""Patch: Lägg till /api/prices/export endpoint i app.py
   Kör: python3 patch_csv_export_app.py
   Skapar backup: app.py.bak.csv_export
"""
import re, shutil, datetime

SRC = "app.py"
BAK = f"{SRC}.bak.csv_export.{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"

ANCHOR = """    except Exception as e:
        logger.error(f"Backfill {area}: {e}")
        return jsonify({'error': str(e)}), 500


# ── API: Export ──"""

NEW_BLOCK = """    except Exception as e:
        logger.error(f"Backfill {area}: {e}")
        return jsonify({'error': str(e)}), 500


# ── API: Spotpris CSV-export ─────────────────────────────────────────────────

@app.route('/api/prices/export', methods=['GET'])
def export_prices_csv():
    \"\"\"Exportera historiska spotpriser från InfluxDB som CSV.\"\"\"
    area = request.args.get('area', 'SE3')
    start_date = request.args.get('start_date', '2022-01-01')
    end_date = request.args.get('end_date', '2026-08-17')
    bucket = request.args.get('bucket', 'mybucket')

    if area not in ('SE1', 'SE2', 'SE3', 'SE4'):
        return jsonify({"error": "Ogiltig zon"}), 400

    flux_query = f\'''
    from(bucket: "{bucket}")
      |> range(start: {start_date}T00:00:00Z, stop: {end_date}T23:59:59Z)
      |> filter(fn: (r) => r._measurement == "spot_price")
      |> filter(fn: (r) => r.area == "{area}")
      |> filter(fn: (r) => r._field == "price_EUR_per_kWh" or r._field == "price_sek_kwh")
      |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
      |> sort(columns: ["_time"])
    \'''

    try:
        query_api = influx_client.query_api()
        result = query_api.query(flux_query)

        output = io.StringIO()
        writer = csv.writer(output, delimiter=';')
        writer.writerow(['timestamp', 'area', 'price_EUR_per_kWh', 'price_sek_kwh'])

        row_count = 0
        for table in result:
            for record in table.records:
                writer.writerow([
                    record.get_time().strftime('%Y-%m-%d %H:%M'),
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


# ── API: Export ──"""

shutil.copy2(SRC, BAK)
print(f"Backup: {BAK}")

with open(SRC, 'r') as f:
    content = f.read()

if '/api/prices/export' in content:
    print("SKIP: /api/prices/export finns redan i app.py")
elif ANCHOR not in content:
    print("FEL: Kunde inte hitta ankarpunkten i app.py.")
    print("Sök efter: 'logger.error(f\"Backfill {area}:' följt av '# ── API: Export'")
else:
    content = content.replace(ANCHOR, NEW_BLOCK)
    with open(SRC, 'w') as f:
        f.write(content)
    print("OK: /api/prices/export tillagt i app.py")
