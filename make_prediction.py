import openstef_se_patch
openstef_se_patch.apply()

from datetime import datetime, timedelta, UTC
from openstef.pipeline.create_forecast import create_forecast_pipeline
from openstef_dbc.database import DataBase
from openstef_dbc.log import logging
from app_settings import AppSettings

Settings = AppSettings()

def main():
    logging.configure_logging(loglevel=Settings.loglevel, runtime_env=Settings.env)
    database = DataBase(Settings)
    jobs = database.get_prediction_jobs()
    for pj in jobs:
        try:
            datetime_start = datetime.now(tz=UTC) - timedelta(days=14)
            datetime_end = datetime.now(tz=UTC) + timedelta(minutes=pj["horizon_minutes"])
            # Hämta bidding zone från pj (enum-objekt) eller fallback SE_3
            zone = pj.get("electricity_bidding_zone")
            zone_str = zone.value if hasattr(zone, 'value') else str(zone) if zone else "SE_3"
            input_data = database.get_model_input(
                pid=pj["id"],
                location=[pj["lat"], pj["lon"]],
                datetime_start=datetime_start,
                datetime_end=datetime_end,
                forecast_resolution=str(pj["resolution_minutes"]) + "min",
                entsoe_bidding_zone=zone_str,
            )
            pj["completeness_threshold"] = 0.2
            forecast = create_forecast_pipeline(
                pj, input_data,
                mlflow_tracking_uri=Settings.paths_mlflow_tracking_uri
            )
            database.write_forecast(forecast, t_ahead_series=True)
            print(f"Prognos klar for pid {pj['id']}")
        except Exception as e:
            print(f"Fel for pid {pj['id']}: {e}")

if __name__ == "__main__":
    main()
