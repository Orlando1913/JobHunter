import math
import re
import unicodedata


CITY_COORDINATES = {
    "Bogotá": (4.7110, -74.0721),
    "Medellín": (6.2442, -75.5812),
    "Cali": (3.4516, -76.5320),
    "Barranquilla": (10.9639, -74.7964),
    "Cartagena": (10.3910, -75.4794),
    "Bucaramanga": (7.1193, -73.1227),
    "Pereira": (4.8143, -75.6946),
    "Manizales": (5.0703, -75.5138),
    "Santa Marta": (11.2408, -74.1990),
    "Cúcuta": (7.8891, -72.4967),
    "Ibagué": (4.4389, -75.2322),
    "Villavicencio": (4.1420, -73.6266),
    "Pasto": (1.2136, -77.2811),
    "Montería": (8.7479, -75.8814),
    "Armenia": (4.5339, -75.6811),
    "Popayán": (2.4448, -76.6147),
    "Neiva": (2.9273, -75.2819),
    "Sincelejo": (9.3047, -75.3978),
    "Tunja": (5.5353, -73.3678),
    "Valledupar": (10.4631, -73.2532),
}

SUPPORTED_CITIES = tuple(CITY_COORDINATES)
EARTH_RADIUS_KM = 6371.0


def _normalize(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value)
    without_accents = "".join(
        character
        for character in normalized
        if not unicodedata.combining(character)
    )
    return re.sub(r"\s+", " ", without_accents.casefold()).strip()


def find_city(value: str | None) -> str | None:
    normalized = _normalize(value or "")
    for city in sorted(SUPPORTED_CITIES, key=len, reverse=True):
        normalized_city = _normalize(city)
        if re.search(
            rf"(?<![a-z0-9]){re.escape(normalized_city)}(?![a-z0-9])",
            normalized,
        ):
            return city
    return None


def distance_between_locations(
    origin: str | None,
    destination: str | None,
) -> float | None:
    origin_city = find_city(origin)
    destination_city = find_city(destination)
    if origin_city is None or destination_city is None:
        return None

    origin_latitude, origin_longitude = map(
        math.radians,
        CITY_COORDINATES[origin_city],
    )
    destination_latitude, destination_longitude = map(
        math.radians,
        CITY_COORDINATES[destination_city],
    )
    latitude_delta = destination_latitude - origin_latitude
    longitude_delta = destination_longitude - origin_longitude
    haversine = (
        math.sin(latitude_delta / 2) ** 2
        + math.cos(origin_latitude)
        * math.cos(destination_latitude)
        * math.sin(longitude_delta / 2) ** 2
    )
    distance = 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(haversine))
    return round(distance, 1)
