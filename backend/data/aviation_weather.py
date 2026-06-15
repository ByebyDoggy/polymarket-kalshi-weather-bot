"""Aviation weather data fetcher using NOAA AviationWeather.gov API (METAR/TAF)."""
import httpx
import logging
import re
import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional
import time

logger = logging.getLogger("trading_bot")

# ICAO station configurations
# Add more stations as needed for cities where you want temperature data
ICAO_STATIONS: Dict[str, dict] = {
    # China
    "ZSPD": {"name": "Shanghai Pudong", "city_key": "shanghai"},
    "ZSSS": {"name": "Shanghai Hongqiao", "city_key": "shanghai"},
    "ZBAA": {"name": "Beijing Capital", "city_key": "beijing"},
    "ZBAD": {"name": "Beijing Daxing", "city_key": "beijing"},
    "ZGGG": {"name": "Guangzhou Baiyun", "city_key": "guangzhou"},
    "ZGSZ": {"name": "Shenzhen Bao'an", "city_key": "shenzhen"},
    # International hubs (optional, add as needed)
    # "KJFK": {"name": "New York JFK", "city_key": "nyc"},
    # "KLAX": {"name": "Los Angeles Intl", "city_key": "los_angeles"},
    # "EGLL": {"name": "London Heathrow", "city_key": "london"},
}

# API base URL
AVIATION_WEATHER_BASE_URL = "https://aviationweather.gov/api/data"

# Cache: (station_icao, data_type) -> (timestamp, data)
_metar_taf_cache: Dict[str, tuple] = {}
_CACHE_TTL = 300  # 5 minutes


@dataclass
class MetarObservation:
    """A parsed METAR observation."""
    station_icao: str
    observation_time: datetime
    temperature_c: float
    dewpoint_c: Optional[float] = None
    wind_dir: Optional[int] = None  # degrees
    wind_speed: Optional[float] = None  # knots
    wind_gust: Optional[float] = None  # knots
    visibility: Optional[float] = None  # meters
    raw_text: str = ""
    flight_category: str = ""  # VFR, MVFR, IFR, LIFR


@dataclass
class TafForecast:
    """A parsed TAF forecast with temperature extremes."""
    station_icao: str
    issue_time: datetime
    valid_from: datetime
    valid_to: datetime
    raw_text: str = ""
    max_temp_c: Optional[float] = None  # TXnn/HHnnnn format
    max_temp_time: Optional[datetime] = None
    min_temp_c: Optional[float] = None  # TNnn/HHnnnn format
    min_temp_time: Optional[datetime] = None
    forecast_periods: List[dict] = field(default_factory=list)


def _parse_metar_json(data: dict) -> Optional[MetarObservation]:
    """Parse a single METAR JSON object into a MetarObservation."""
    try:
        # Extract observation time
        report_time_str = data.get("reportTime", "")
        if not report_time_str:
            return None
        observation_time = datetime.fromisoformat(report_time_str.replace("Z", "+00:00"))

        # Extract temperature (in Celsius)
        temp_c = data.get("temp")
        if temp_c is None:
            return None

        # Extract dewpoint
        dewpoint_c = data.get("dewpoint")

        # Extract wind
        wind = data.get("wind", {})
        wind_dir = wind.get("direction")
        wind_speed = wind.get("speed")
        wind_gust = wind.get("gust")

        # Extract visibility
        visibility = data.get("visibility")

        # Extract raw text
        raw_text = data.get("rawOb", "")

        # Extract flight category
        flight_category = data.get("flightCategory", "")

        return MetarObservation(
            station_icao=data.get("icaoId", ""),
            observation_time=observation_time,
            temperature_c=float(temp_c),
            dewpoint_c=float(dewpoint_c) if dewpoint_c is not None else None,
            wind_dir=int(wind_dir) if wind_dir is not None else None,
            wind_speed=float(wind_speed) if wind_speed is not None else None,
            wind_gust=float(wind_gust) if wind_gust is not None else None,
            visibility=float(visibility) if visibility is not None else None,
            raw_text=raw_text,
            flight_category=flight_category,
        )
    except Exception as e:
        logger.warning(f"Failed to parse METAR JSON: {e}")
        return None


def _parse_taf_temperature_groups(raw_text: str) -> tuple[Optional[float], Optional[datetime], Optional[float], Optional[datetime]]:
    """
    Extract temperature extremes from TAF raw text.

    TAF temperature groups format:
    - TXnn/HHnnnn — maximum temperature nn at HHnn UTC
    - TNnn/HHnnnn — minimum temperature nn at HHnn UTC

    Example: "TX25/1412Z TN18/1404Z" means max 25°C at 12:00 UTC on 14th, min 18°C at 04:00 UTC on 14th
    """
    max_temp_c = None
    max_temp_time = None
    min_temp_c = None
    min_temp_time = None

    # Parse TX (max temp)
    tx_match = re.search(r'TX(\d{2})/(\d{2})(\d{2})Z', raw_text)
    if tx_match:
        max_temp_c = int(tx_match.group(1))
        day = int(tx_match.group(2))
        hour = int(tx_match.group(3))
        # Approximate: use current month/year
        now = datetime.utcnow()
        max_temp_time = datetime(now.year, now.month, day, hour, 0)

    # Parse TN (min temp)
    tn_match = re.search(r'TN(\d{2})/(\d{2})(\d{2})Z', raw_text)
    if tn_match:
        min_temp_c = int(tn_match.group(1))
        day = int(tn_match.group(2))
        hour = int(tn_match.group(3))
        now = datetime.utcnow()
        min_temp_time = datetime(now.year, now.month, day, hour, 0)

    return max_temp_c, max_temp_time, min_temp_c, min_temp_time


def _parse_taf_json(data: dict) -> Optional[TafForecast]:
    """Parse a single TAF JSON object into a TafForecast."""
    try:
        # Extract issue time
        issue_time_str = data.get("issueTime", "")
        if not issue_time_str:
            return None
        issue_time = datetime.fromisoformat(issue_time_str.replace("Z", "+00:00"))

        # Extract validity period
        validity = data.get("validTime", {})
        valid_from_str = validity.get("startTime", "")
        valid_to_str = validity.get("endTime", "")

        if not valid_from_str or not valid_to_str:
            return None

        valid_from = datetime.fromisoformat(valid_from_str.replace("Z", "+00:00"))
        valid_to = datetime.fromisoformat(valid_to_str.replace("Z", "+00:00"))

        # Extract raw text
        raw_text = data.get("rawTAF", "")

        # Parse temperature groups from raw text
        max_temp_c, max_temp_time, min_temp_c, min_temp_time = _parse_taf_temperature_groups(raw_text)

        # Parse forecast periods (simplified)
        forecast_periods = []
        for fcst in data.get("forecast", []):
            period = {
                "valid_from": fcst.get("validTime", {}).get("startTime"),
                "valid_to": fcst.get("validTime", {}).get("endTime"),
                "wind_dir": fcst.get("wind", {}).get("direction"),
                "wind_speed": fcst.get("wind", {}).get("speed"),
                "weather": fcst.get("weather", []),
                "clouds": fcst.get("clouds", []),
            }
            forecast_periods.append(period)

        return TafForecast(
            station_icao=data.get("icaoId", ""),
            issue_time=issue_time,
            valid_from=valid_from,
            valid_to=valid_to,
            raw_text=raw_text,
            max_temp_c=max_temp_c,
            max_temp_time=max_temp_time,
            min_temp_c=min_temp_c,
            min_temp_time=min_temp_time,
            forecast_periods=forecast_periods,
        )
    except Exception as e:
        logger.warning(f"Failed to parse TAF JSON: {e}")
        return None


async def fetch_metar(station_icao: str, hours: int = 5) -> List[MetarObservation]:
    """
    Fetch METAR observations for a station.

    Args:
        station_icao: ICAO station code (e.g., "ZSPD")
        hours: Number of hours of data to fetch (default 5)

    Returns:
        List of MetarObservation objects, sorted by observation time (newest first)
    """
    # Check cache
    cache_key = f"{station_icao}_metar"
    now = time.time()
    if cache_key in _metar_taf_cache:
        cached_time, cached_data = _metar_taf_cache[cache_key]
        if now - cached_time < _CACHE_TTL:
            return cached_data

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            params = {
                "ids": station_icao,
                "format": "json",
                "hours": hours,
            }

            response = await client.get(
                f"{AVIATION_WEATHER_BASE_URL}/metar",
                params=params,
            )
            response.raise_for_status()
            data = response.json()

            if not isinstance(data, list):
                logger.warning(f"METAR response is not a list for {station_icao}")
                return []

            observations = []
            for item in data:
                obs = _parse_metar_json(item)
                if obs:
                    observations.append(obs)

            # Sort by observation time (newest first)
            observations.sort(key=lambda x: x.observation_time, reverse=True)

            # Cache result
            _metar_taf_cache[cache_key] = (now, observations)

            logger.info(f"METAR: fetched {len(observations)} observations for {station_icao}")
            return observations

    except Exception as e:
        logger.warning(f"Failed to fetch METAR for {station_icao}: {e}")
        return []


async def fetch_taf(station_icao: str, hours: int = 5) -> List[TafForecast]:
    """
    Fetch TAF forecasts for a station.

    Args:
        station_icao: ICAO station code (e.g., "ZSPD")
        hours: Number of hours of data to fetch (default 5)

    Returns:
        List of TafForecast objects, sorted by issue time (newest first)
    """
    # Check cache
    cache_key = f"{station_icao}_taf"
    now = time.time()
    if cache_key in _metar_taf_cache:
        cached_time, cached_data = _metar_taf_cache[cache_key]
        if now - cached_time < _CACHE_TTL:
            return cached_data

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            params = {
                "ids": station_icao,
                "format": "json",
                "hours": hours,
            }

            response = await client.get(
                f"{AVIATION_WEATHER_BASE_URL}/taf",
                params=params,
            )
            response.raise_for_status()
            data = response.json()

            if not isinstance(data, list):
                logger.warning(f"TAF response is not a list for {station_icao}")
                return []

            forecasts = []
            for item in data:
                fcst = _parse_taf_json(item)
                if fcst:
                    forecasts.append(fcst)

            # Sort by issue time (newest first)
            forecasts.sort(key=lambda x: x.issue_time, reverse=True)

            # Cache result
            _metar_taf_cache[cache_key] = (now, forecasts)

            logger.info(f"TAF: fetched {len(forecasts)} forecasts for {station_icao}")
            return forecasts

    except Exception as e:
        logger.warning(f"Failed to fetch TAF for {station_icao}: {e}")
        return []


async def fetch_all_stations() -> dict:
    """
    Fetch METAR and TAF data for all configured stations.

    Returns:
        Dict with structure: {station_icao: {"metar": [...], "taf": [...]}}
    """
    results = {}

    for station_icao in ICAO_STATIONS.keys():
        metar, taf = await asyncio.gather(
            fetch_metar(station_icao),
            fetch_taf(station_icao),
        )
        results[station_icao] = {
            "metar": metar,
            "taf": taf,
        }

    return results
