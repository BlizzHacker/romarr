"""Location-aware global seasonal theme calendar.

Resolves the implicit default theme for browsers that have not explicitly
chosen their own mode, accent, or theme pack. Resolution uses only local date,
IANA timezone, DST polarity, and BCP-47 locale tag -- strictly offline with
zero network requests or tracking.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Callable

SEASONAL_IDS = (
    "seasonal-christmas",
    "seasonal-new-year",
    "seasonal-lunar-new-year",
    "seasonal-sakura",
    "seasonal-diwali",
    "seasonal-halloween",
    "seasonal-winter",
    "seasonal-spring",
    "seasonal-summer",
    "seasonal-autumn",
)
SEASON_REGIONS = ("auto", "northern", "southern")

_SOUTH_TZ_PREFIXES = (
    "Australia/", "Antarctica/", "America/Argentina/", "Brazil/", "Chile/",
)
_SOUTH_TZ_EXACT = frozenset({
    "Africa/Blantyre", "Africa/Brazzaville", "Africa/Bujumbura",
    "Africa/Dar_es_Salaam", "Africa/Gaborone", "Africa/Harare",
    "Africa/Johannesburg", "Africa/Kigali", "Africa/Kinshasa",
    "Africa/Luanda", "Africa/Lubumbashi", "Africa/Lusaka", "Africa/Maputo",
    "Africa/Maseru", "Africa/Mbabane", "Africa/Nairobi", "Africa/Windhoek",
    "America/Araguaina", "America/Asuncion", "America/Bahia", "America/Belem",
    "America/Buenos_Aires", "America/Campo_Grande", "America/Catamarca",
    "America/Cordoba", "America/Coyhaique", "America/Cuiaba",
    "America/Eirunepe", "America/Fortaleza",
    "America/Guayaquil", "America/Jujuy", "America/La_Paz",
    "America/La_Rioja", "America/Lima", "America/Maceio", "America/Manaus",
    "America/Mendoza", "America/Montevideo", "America/Noronha",
    "America/Porto_Velho", "America/Punta_Arenas", "America/Recife",
    "America/Rio_Branco", "America/Rio_Gallegos", "America/Rosario",
    "America/Salta", "America/San_Juan", "America/San_Luis",
    "America/Santarem", "America/Santiago", "America/Sao_Paulo",
    "America/Tucuman", "America/Ushuaia",
    "Asia/Dili", "Asia/Jakarta", "Asia/Jayapura", "Asia/Makassar",
    "Asia/Pontianak",
    "Atlantic/South_Georgia", "Atlantic/St_Helena", "Atlantic/Stanley",
    "Indian/Antananarivo", "Indian/Chagos", "Indian/Christmas",
    "Indian/Cocos", "Indian/Comoro", "Indian/Kerguelen", "Indian/Mahe",
    "Indian/Mauritius", "Indian/Mayotte", "Indian/Reunion",
    "NZ", "NZ-CHAT",
    "Pacific/Apia", "Pacific/Auckland", "Pacific/Bougainville",
    "Pacific/Chatham", "Pacific/Easter", "Pacific/Efate", "Pacific/Enderbury",
    "Pacific/Fakaofo",
    "Pacific/Fiji", "Pacific/Funafuti", "Pacific/Galapagos",
    "Pacific/Gambier", "Pacific/Guadalcanal", "Pacific/Kanton",
    "Pacific/Marquesas", "Pacific/Nauru", "Pacific/Niue", "Pacific/Norfolk",
    "Pacific/Noumea", "Pacific/Pago_Pago", "Pacific/Pitcairn",
    "Pacific/Port_Moresby", "Pacific/Rarotonga", "Pacific/Tahiti",
    "Pacific/Tongatapu", "Pacific/Wallis",
})
_SOUTH_COUNTRIES = frozenset({
    "AO", "AR", "AU", "BO", "BR", "BW", "CL", "EC", "FJ", "ID", "LS", "MG",
    "MU", "MW", "MZ", "NA", "NC", "NZ", "PE", "PF", "PG", "PY", "RE", "SB",
    "SZ", "TL", "TO", "TZ", "UY", "VU", "WS", "ZA", "ZM", "ZW",
})
_EAST_ASIA_TZ = frozenset({
    "Asia/Chongqing", "Asia/Harbin", "Asia/Hong_Kong", "Asia/Hovd",
    "Asia/Macau", "Asia/Pyongyang", "Asia/Seoul", "Asia/Shanghai",
    "Asia/Taipei", "Asia/Tokyo", "Asia/Ulaanbaatar", "Asia/Urumqi",
    "Hongkong", "Japan", "PRC", "ROC", "ROK",
})
_EAST_ASIA_COUNTRIES = frozenset({"CN", "HK", "JP", "KR", "MN", "MO", "TW"})
_EAST_ASIA_LANGS = frozenset({"ja", "ko", "zh"})
_SE_ASIA_TZ = frozenset({
    "Asia/Bangkok", "Asia/Brunei", "Asia/Ho_Chi_Minh", "Asia/Jakarta",
    "Asia/Jayapura", "Asia/Kuala_Lumpur", "Asia/Kuching", "Asia/Makassar",
    "Asia/Manila", "Asia/Phnom_Penh", "Asia/Pontianak", "Asia/Saigon",
    "Asia/Singapore", "Asia/Vientiane", "Singapore",
})
_SE_ASIA_COUNTRIES = frozenset({"BN", "ID", "KH", "LA", "MY", "PH", "SG", "TH", "VN"})
_SE_ASIA_LANGS = frozenset({"vi"})
_SOUTH_ASIA_TZ = frozenset({
    "Asia/Calcutta", "Asia/Colombo", "Asia/Dhaka", "Asia/Kathmandu",
    "Asia/Katmandu", "Asia/Kolkata", "Asia/Thimphu",
})
_DIWALI_EXTRA_TZ = frozenset({
    "Asia/Kuala_Lumpur", "Asia/Kuching", "Asia/Singapore",
    "Indian/Mauritius", "Pacific/Fiji", "Singapore",
})
_SOUTH_ASIA_COUNTRIES = frozenset({"BT", "IN", "LK", "NP"})
_DIWALI_EXTRA_COUNTRIES = frozenset({"FJ", "MU", "MY", "SG"})
_SOUTH_ASIA_LANGS = frozenset({
    "bn", "gu", "hi", "kn", "ml", "mr", "ne", "pa", "si", "ta", "te",
})
_UTC_TZS = frozenset({"", "utc", "etc/utc", "etc/gmt", "gmt", "z"})

# First day of Lunar New Year (eve through +5 days observed) and main Diwali
# day (eve through +2 days observed), Gregorian calendar, 2025-2040.
_LUNAR_NEW_YEAR_DATES: dict[int, tuple[int, int]] = {
    2025: (1, 29), 2026: (2, 17), 2027: (2, 6), 2028: (1, 26),
    2029: (2, 13), 2030: (2, 3), 2031: (1, 23), 2032: (2, 11),
    2033: (1, 31), 2034: (2, 19), 2035: (2, 8), 2036: (1, 28),
    2037: (2, 15), 2038: (2, 4), 2039: (1, 24), 2040: (2, 12),
}
_DIWALI_DATES: dict[int, tuple[int, int]] = {
    2025: (10, 20), 2026: (11, 8), 2027: (10, 29), 2028: (10, 17),
    2029: (11, 5), 2030: (10, 26), 2031: (11, 14), 2032: (11, 2),
    2033: (10, 22), 2034: (11, 10), 2035: (10, 30), 2036: (10, 19),
    2037: (11, 7), 2038: (10, 27), 2039: (11, 15), 2040: (11, 4),
}
_NORTH_MONTH_SEASON: dict[int, tuple[str, str]] = {
    12: ("seasonal-winter", "Winter"), 1: ("seasonal-winter", "Winter"),
    2: ("seasonal-winter", "Winter"), 3: ("seasonal-spring", "Spring"),
    4: ("seasonal-spring", "Spring"), 5: ("seasonal-spring", "Spring"),
    6: ("seasonal-summer", "Summer"), 7: ("seasonal-summer", "Summer"),
    8: ("seasonal-summer", "Summer"), 9: ("seasonal-autumn", "Autumn"),
    10: ("seasonal-autumn", "Autumn"), 11: ("seasonal-autumn", "Autumn"),
}
_SOUTH_MONTH_SEASON: dict[int, tuple[str, str]] = {
    12: ("seasonal-summer", "Summer"), 1: ("seasonal-summer", "Summer"),
    2: ("seasonal-summer", "Summer"), 3: ("seasonal-autumn", "Autumn"),
    4: ("seasonal-autumn", "Autumn"), 5: ("seasonal-autumn", "Autumn"),
    6: ("seasonal-winter", "Winter"), 7: ("seasonal-winter", "Winter"),
    8: ("seasonal-winter", "Winter"), 9: ("seasonal-spring", "Spring"),
    10: ("seasonal-spring", "Spring"), 11: ("seasonal-spring", "Spring"),
}


def _locale_parts(locale: str) -> tuple[str, str]:
    """Return ``(language_lower, country_upper)`` from a BCP-47 locale tag."""
    raw = str(locale or "").strip().replace("_", "-")
    if not raw:
        return "", ""
    parts = [p for p in raw.split("-") if p]
    lang = parts[0].lower() if parts else ""
    country = ""
    for part in parts[1:]:
        if len(part) == 1:
            break
        if len(part) == 2 and part.isalpha():
            country = part.upper()
            break
    return lang, country


def detect_hemisphere(tz_name: str = "", locale: str = "", *,
                      dst_south: bool = False, region: str = "auto") -> str:
    """Resolve ``'northern'`` or ``'southern'`` without any network request."""
    if region in ("northern", "southern"):
        return region
    tz = str(tz_name or "").strip()
    if tz and tz.lower() not in _UTC_TZS:
        if tz.startswith(_SOUTH_TZ_PREFIXES) or tz in _SOUTH_TZ_EXACT or dst_south:
            return "southern"
        return "northern"
    if dst_south:
        return "southern"
    _, country = _locale_parts(locale)
    return "southern" if country in _SOUTH_COUNTRIES else "northern"


def detect_festivals(tz_name: str = "", locale: str = "") -> set[str]:
    """Regional cultural festivals observed for a timezone or locale."""
    tz = str(tz_name or "").strip()
    found: set[str] = set()
    if tz and tz.lower() not in _UTC_TZS:
        if tz in _EAST_ASIA_TZ:
            found.update(("lunar-new-year", "sakura"))
        if tz in _SE_ASIA_TZ:
            found.add("lunar-new-year")
        if tz in _SOUTH_ASIA_TZ or tz in _DIWALI_EXTRA_TZ:
            found.add("diwali")
        return found
    lang, country = _locale_parts(locale)
    if country in _EAST_ASIA_COUNTRIES or (not country and lang in _EAST_ASIA_LANGS):
        found.update(("lunar-new-year", "sakura"))
    if country in _SE_ASIA_COUNTRIES or (not country and lang in _SE_ASIA_LANGS):
        found.add("lunar-new-year")
    if (country in _SOUTH_ASIA_COUNTRIES or country in _DIWALI_EXTRA_COUNTRIES
            or (not country and lang in _SOUTH_ASIA_LANGS)):
        found.add("diwali")
    return found


def _in_date_window(day: date, dates: dict[int, tuple[int, int]],
                    before: int, after: int) -> bool:
    for yr in (day.year - 1, day.year, day.year + 1):
        md = dates.get(yr)
        if md is None:
            continue
        delta = (day - date(yr, md[0], md[1])).days
        if -before <= delta <= after:
            return True
    return False


def resolve_occasion(day: date, *, hemi: str, festivals: set[str]) -> tuple[str, str, str]:
    """Return ``(theme_id, occasion_label, scope)`` for ``day`` and location."""
    if day.month == 12 and 18 <= day.day <= 26:
        return "seasonal-christmas", "Christmas", "global"
    if (day.month == 12 and day.day >= 30) or (day.month == 1 and day.day <= 2):
        return "seasonal-new-year", "New Year", "global"
    if "lunar-new-year" in festivals and _in_date_window(day, _LUNAR_NEW_YEAR_DATES, 1, 5):
        return "seasonal-lunar-new-year", "Lunar New Year", "regional"
    if "sakura" in festivals and ((day.month == 3 and day.day >= 20)
                                  or (day.month == 4 and day.day <= 15)):
        return "seasonal-sakura", "Sakura Season", "regional"
    if "diwali" in festivals and _in_date_window(day, _DIWALI_DATES, 1, 2):
        return "seasonal-diwali", "Diwali", "regional"
    if (day.month == 10 and day.day >= 24) or (day.month == 11 and day.day == 1):
        return "seasonal-halloween", "Halloween", "global"
    season_map = _SOUTH_MONTH_SEASON if hemi == "southern" else _NORTH_MONTH_SEASON
    tid, occasion = season_map[day.month]
    return tid, occasion, "hemisphere"


def build_seasonal_info(
    when: date | datetime | None,
    *,
    tz_name: str,
    locale: str,
    region: str,
    dst_south: bool,
    load_packs: Callable[[], dict[str, dict[str, Any]]],
    load_fallback: Callable[[], dict[str, Any] | None],
) -> dict[str, Any]:
    """Compute active seasonal theme metadata for ``when`` and location."""
    day = when.date() if isinstance(when, datetime) else (when or date.today())
    chosen_region = region if region in SEASON_REGIONS else "auto"
    detected_hemi = detect_hemisphere(tz_name, locale, dst_south=dst_south, region="auto")
    hemi = detected_hemi if chosen_region == "auto" else chosen_region
    tid, occasion, scope = resolve_occasion(
        day, hemi=hemi, festivals=detect_festivals(tz_name, locale))
    pack = load_packs().get(tid) or load_fallback()
    return {
        "id": pack["id"] if pack else tid,
        "name": pack["name"] if pack else occasion,
        "occasion": occasion,
        "scope": scope,
        "hemisphere": hemi,
        "detected_hemisphere": detected_hemi,
        "region": chosen_region,
    }


def seasonal_rules_payload() -> dict[str, Any]:
    """Serializable location & calendar rule tables shared with the head script."""
    return {
        "southPrefixes": list(_SOUTH_TZ_PREFIXES),
        "southTz": sorted(_SOUTH_TZ_EXACT),
        "southCountries": sorted(_SOUTH_COUNTRIES),
        "eastAsiaTz": sorted(_EAST_ASIA_TZ),
        "eastAsiaCountries": sorted(_EAST_ASIA_COUNTRIES),
        "eastAsiaLangs": sorted(_EAST_ASIA_LANGS),
        "seAsiaTz": sorted(_SE_ASIA_TZ),
        "seAsiaCountries": sorted(_SE_ASIA_COUNTRIES),
        "seAsiaLangs": sorted(_SE_ASIA_LANGS),
        "southAsiaTz": sorted(_SOUTH_ASIA_TZ | _DIWALI_EXTRA_TZ),
        "southAsiaCountries": sorted(_SOUTH_ASIA_COUNTRIES | _DIWALI_EXTRA_COUNTRIES),
        "southAsiaLangs": sorted(_SOUTH_ASIA_LANGS),
        "lunarNewYear": {str(y): [m, d] for y, (m, d) in _LUNAR_NEW_YEAR_DATES.items()},
        "diwali": {str(y): [m, d] for y, (m, d) in _DIWALI_DATES.items()},
    }
