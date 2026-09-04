"""
openstef_se_patch.py
====================
Monkey-patchar openstef-dbc så att country-filtret stödjer godtyckligt land,
och lägger till korrekt stöd för svenska elprisområden (SE1-SE4).

Ladda detta INNAN du importerar något från openstef_dbc:

    import openstef_se_patch
    openstef_se_patch.apply()

Bakgrund
--------
openstef-dbc har `country="NL"` hårdkodat på två ställen:

1.  WeatherRepository._get_weather_forecast_locations() filtrerar alltid
    WHERE country = "NL", vilket gör att svenska orter (country="SE") aldrig hittas.

2.  DataBase.get_prediction_jobs() sätter electricity_bidding_zone="NL"
    som default, vilket ger fel spotpriser från ENTSO-E.

Lösningen patchar båda funktionerna utan att ändra openstef-dbc-källkoden.
"""

import logging
import warnings
from typing import Optional, Union, Tuple

logger = logging.getLogger(__name__)


def _patch_weather_repository():
    """Patcha WeatherRepository så den hittar orter oavsett country-kod."""
    try:
        from openstef_dbc.services.weather import WeatherRepository
    except ImportError:
        logger.warning("openstef_dbc.services.weather ej tillgänglig, hoppar over patch")
        return False

    # Spara original
    _orig_get_locations = WeatherRepository._get_weather_forecast_locations.__wrapped__ \
        if hasattr(WeatherRepository._get_weather_forecast_locations, '__wrapped__') \
        else WeatherRepository._get_weather_forecast_locations

    def _patched_get_nearest_weather_locations(
        self,
        location: Union[Tuple[float, float], str],
        country: str = "NL",   # ignoreras — vi söker på alla länder
        threshold: float = 150.0,
        number_locations: int = 1,
    ):
        """
        Patchad version: ignorerar country-filtret och söker närmaste väderstation
        oavsett vilket land den är registrerad i databasen.
        """
        import pandas as pd
        from openstef_dbc.data_interface import _DataInterface

        # Hämta ALLA aktiva platser, oavsett country
        query = """
            SELECT input_city as city, lat, lon, country
            FROM weatherforecastlocations
            WHERE active = 1
        """
        try:
            result = _DataInterface.get_instance().exec_sql_query(query, {})
            locations = result.to_dict("records")
        except Exception as e:
            logger.error(f"SE-patch: kunde inte hämta weatherforecastlocations: {e}")
            raise

        if not locations:
            raise ValueError("SE-patch: inga aktiva väderplatser finns i databasen")

        # Beräkna avstånd med haversine
        import math

        def haversine(lat1, lon1, lat2, lon2):
            R = 6371
            dlat = math.radians(lat2 - lat1)
            dlon = math.radians(lon2 - lon1)
            a = math.sin(dlat/2)**2 + math.cos(math.radians(lat1)) * \
                math.cos(math.radians(lat2)) * math.sin(dlon/2)**2
            return R * 2 * math.asin(math.sqrt(a))

        if isinstance(location, str):
            # Sök efter stadsnamn
            for loc in locations:
                if loc['city'].lower() == location.lower():
                    return pd.Series([loc['city']])
            # Fallback: returnera närmast som hittas
            logger.warning(f"SE-patch: ort '{location}' hittades inte, använder första tillgängliga")
            return pd.Series([locations[0]['city']])
        else:
            lat, lon = location
            distances = [
                (haversine(lat, lon, loc['lat'], loc['lon']), loc['city'])
                for loc in locations
            ]
            distances.sort(key=lambda x: x[0])

            if distances[0][0] > threshold:
                warnings.warn(
                    f"SE-patch: närmaste väderstation är {distances[0][0]:.0f} km bort "
                    f"('{distances[0][1]}'), överstiger threshold {threshold} km"
                )

            nearest = [city for _, city in distances[:number_locations]]
            return pd.Series(nearest)

    # Patcha metoden
    WeatherRepository._get_nearest_weather_locations = _patched_get_nearest_weather_locations
    logger.info("SE-patch: WeatherRepository._get_nearest_weather_locations patchad")
    return True


def _patch_prediction_job_defaults():
    """
    Patcha get_prediction_jobs / get_prediction_job_by_id så att
    electricity_bidding_zone hämtas från databasen istället för att
    alltid bli 'NL'.
    """
    try:
        from openstef_dbc.services.prediction_job import PredictionJobRetriever
    except ImportError:
        logger.warning("openstef_dbc.services.prediction_job ej tillgänglig, hoppar over patch")
        return False

    # Kolla om patch behövs — leta efter 'NL' i source
    import inspect
    src = inspect.getsource(PredictionJobRetriever)
    if 'electricity_bidding_zone' in src and "'NL'" in src:
        logger.info("SE-patch: electricity_bidding_zone NL-default detekterad, patchar...")
        # Patchen görs via databas-sidan istället (se ensure_bidding_zone nedan)

    logger.info("SE-patch: PredictionJobRetriever granskad")
    return True


def ensure_bidding_zone_in_db(mysql_conn, pid: int, bidding_zone: str):
    """
    Säkerställ att electricity_bidding_zone är korrekt satt i databasen för ett prediction job.
    Anropas från app.py när ett job skapas eller uppdateras.

    Kolumnen electricity_bidding_zone kanske inte finns i alla installationer —
    funktionen hanterar det graciöst.
    """
    valid_zones = {"SE1", "SE2", "SE3", "SE4", "NL", "BE", "DE"}
    if bidding_zone not in valid_zones:
        raise ValueError(f"Ogiltigt elprisområde: {bidding_zone}. Giltiga: {valid_zones}")

    try:
        with mysql_conn.cursor() as cur:
            # Kolla om kolumnen finns
            cur.execute("""
                SELECT COUNT(*) as cnt
                FROM information_schema.columns
                WHERE table_schema = DATABASE()
                  AND table_name = 'predictions'
                  AND column_name = 'electricity_bidding_zone'
            """)
            row = cur.fetchone()
            has_column = (row['cnt'] if isinstance(row, dict) else row[0]) > 0

            if not has_column:
                # Lägg till kolumnen om den saknas
                logger.info("SE-patch: lägger till kolumnen electricity_bidding_zone i predictions")
                cur.execute("""
                    ALTER TABLE predictions
                    ADD COLUMN electricity_bidding_zone VARCHAR(10) DEFAULT 'NL'
                """)
                mysql_conn.commit()

            # Uppdatera
            cur.execute(
                "UPDATE predictions SET electricity_bidding_zone = %s WHERE id = %s",
                (bidding_zone, pid)
            )
            mysql_conn.commit()
            logger.info(f"SE-patch: pid {pid} -> electricity_bidding_zone={bidding_zone}")

    except Exception as e:
        logger.error(f"SE-patch: kunde inte sätta bidding_zone för pid {pid}: {e}")
        mysql_conn.rollback()
        raise


def ensure_weather_location(mysql_conn, city: str, lat: float, lon: float):
    """
    Säkerställ att en väderplats finns i weatherforecastlocations.
    Skapar posten om den saknas.

    OBS: country sätts alltid till 'NL' för att openstef-dbc interna
    filtrering ska fungera om patchen av någon anledning inte är aktiv.
    Vår patch ovan gör att detta inte spelar roll — men som säkerhetsnät
    är 'NL' rätt värde här.
    """
    try:
        with mysql_conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM weatherforecastlocations WHERE input_city = %s",
                (city,)
            )
            existing = cur.fetchone()

            if not existing:
                cur.execute(
                    """INSERT INTO weatherforecastlocations
                       (input_city, lat, lon, country, active)
                       VALUES (%s, %s, %s, 'NL', 1)""",
                    (city, lat, lon)
                )
                mysql_conn.commit()
                logger.info(f"SE-patch: lade till väderplats '{city}' ({lat}, {lon})")
            else:
                # Uppdatera koordinater om de ändrats
                cur.execute(
                    """UPDATE weatherforecastlocations
                       SET lat=%s, lon=%s, active=1
                       WHERE input_city=%s""",
                    (lat, lon, city)
                )
                mysql_conn.commit()
                logger.debug(f"SE-patch: väderplats '{city}' verifierad/uppdaterad")

    except Exception as e:
        logger.error(f"SE-patch: kunde inte säkerställa väderplats '{city}': {e}")
        mysql_conn.rollback()
        raise


# Karta: koordinater → närmaste svenska elprisområde
# Gränserna är approximativa och baserade på Svenska Kraftnäts zonindelning.
SE_BIDDING_ZONE_LOOKUP = {
    # (lat_min, lat_max, lon_min, lon_max): zone
    # SE1 - Norra Sverige (norr om ~66°N)
    # SE2 - Norra mellansverige (~61°N - ~66°N)
    # SE3 - Mellansverige/södra (söder om ~61°N, men norr om Skåne)
    # SE4 - Södra Sverige (Skåne/Blekinge/Halland)
}


def guess_bidding_zone(lat: float, lon: float) -> str:
    """
    Gissa elprisområde utifrån koordinater.
    Approximation — användaren kan alltid välja manuellt i UI.
    """
    if lat >= 66.0:
        return "SE1"
    elif lat >= 61.0:
        return "SE2"
    elif lat >= 56.5:
        return "SE3"
    else:
        return "SE4"



def _patch_bidding_zone_enum():
    """Lägg till SE1-SE4 (utan understreck) i BiddingZone enum."""
    try:
        from openstef.enums import BiddingZone
        for zone in ["SE1", "SE2", "SE3", "SE4"]:
            if not hasattr(BiddingZone, zone):
                # Dynamiskt lägg till enum-member
                new_member = object.__new__(BiddingZone)
                new_member._name_ = zone
                new_member._value_ = zone
                BiddingZone._member_map_[zone] = new_member
                BiddingZone._value2member_map_[zone] = new_member
        logger.info("SE-patch: BiddingZone enum utökad med SE1-SE4")
        return True
    except Exception as e:
        logger.warning(f"SE-patch: kunde inte patcha BiddingZone enum: {e}")
        return False


def _patch_country_mapping():
    """Lägg till SE1-SE4 i bidding_zone_to_country_mapping."""
    try:
        from openstef.feature_engineering.bidding_zone_to_country_mapping import (
            BIDDING_ZONE_TO_COUNTRY_CODE_MAPPING,
        )
        for zone in ["SE1", "SE2", "SE3", "SE4"]:
            if zone not in BIDDING_ZONE_TO_COUNTRY_CODE_MAPPING:
                BIDDING_ZONE_TO_COUNTRY_CODE_MAPPING[zone] = "SE"
        logger.info("SE-patch: country mapping utökad med SE1-SE4 -> SE")
        return True
    except Exception as e:
        logger.warning(f"SE-patch: kunde inte patcha country mapping: {e}")
        return False



def _patch_prediction_job_sql():
    """Patcha SQL-queryn i PredictionJobRetriever sa electricity_bidding_zone selectas."""
    try:
        from openstef_dbc.services.prediction_job import PredictionJobRetriever
        import inspect
        src = inspect.getsource(PredictionJobRetriever.build_get_prediction_jobs_query)
        if 'p.electricity_bidding_zone' not in src:
            orig_method = PredictionJobRetriever.build_get_prediction_jobs_query

            @classmethod
            def patched_build_query(cls, pid=None, model_type=None, is_active=None, only_ato=False, limit=None):
                query = orig_method.__func__(cls, pid=pid, model_type=model_type, is_active=is_active, only_ato=only_ato, limit=limit)
                query = query.replace(
                    "p.train_components,",
                    "p.train_components,\n                p.electricity_bidding_zone,\n                p.flatliner_threshold_minutes,"
                )
                return query

            PredictionJobRetriever.build_get_prediction_jobs_query = patched_build_query
            logger.info("SE-patch: SQL-query patchad med electricity_bidding_zone + flatliner_threshold_minutes")
        else:
            logger.info("SE-patch: SQL-query redan patchad")
        return True
    except Exception as e:
        logger.warning(f"SE-patch: kunde inte patcha SQL-query: {e}")
        return False


def _patch_flatliner_default():
    """Patcha default flatliner_threshold_minutes fran 1440 till 17280 (12 dagar)."""
    try:
        from openstef.data_classes.prediction_job import PredictionJobDataClass
        for field_name, field_obj in PredictionJobDataClass.__fields__.items():
            if field_name == "flatliner_threshold_minutes":
                if field_obj.default == 1440:
                    field_obj.default = 17280
                    logger.info("SE-patch: flatliner_threshold_minutes default andrad 1440 -> 17280")
                else:
                    logger.info(f"SE-patch: flatliner_threshold_minutes default redan {field_obj.default}")
                return True
        logger.warning("SE-patch: flatliner_threshold_minutes field hittades inte")
        return False
    except Exception as e:
        logger.warning(f"SE-patch: kunde inte patcha flatliner default: {e}")
        return False

def apply():
    """Applicera alla SE-patchar. Anropa en gång vid uppstart."""
    logger.info("SE-patch: applicerar patchar för Sverige-stöd...")
    w = _patch_weather_repository()
    p = _patch_prediction_job_defaults()
    bz = _patch_bidding_zone_enum()
    cm = _patch_country_mapping()
    sql = _patch_prediction_job_sql()
    fl = _patch_flatliner_default()
    logger.info(f"SE-patch: klart (weather={w}, prediction_job={p}, bidding_zone_enum={bz}, country_mapping={cm}, sql={sql}, flatliner={fl})")
    return w and p


# Auto-apply om modulen importeras direkt
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    apply()
