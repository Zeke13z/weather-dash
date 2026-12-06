"""Meteorology helpers. Inputs are SI unless the name says otherwise.

Formulas follow NWS / FAA references so the aviation numbers match what a
pilot would compute by hand:
  * Dew point: Magnus formula (Alduchov & Eskridge 1996 coefficients).
  * Altimeter setting: NWS ASOS algorithm (Smithsonian Met Tables).
  * Pressure altitude: NWS formula, 145366.45 ft * (1 - (p/1013.25)^0.190284).
  * Density altitude: NWS formula using moist air density (virtual temperature).
  * Heat index: NWS Rothfusz regression with Steadman fallback and adjustments.
  * Wind chill: NWS 2001 formula.
  * Wet bulb: Stull 2011.
"""
from __future__ import annotations

import math
from typing import Optional

# ---- unit conversions -------------------------------------------------------

def c_to_f(c: Optional[float]) -> Optional[float]:
    return None if c is None else c * 9 / 5 + 32


def f_to_c(f: float) -> float:
    return (f - 32) * 5 / 9


def ms_to_kt(ms: Optional[float]) -> Optional[float]:
    return None if ms is None else ms * 1.943844


def mb_to_inhg(mb: Optional[float]) -> Optional[float]:
    return None if mb is None else mb * 0.0295299830714


def mm_to_in(mm: Optional[float]) -> Optional[float]:
    return None if mm is None else mm / 25.4


def km_to_sm(km: Optional[float]) -> Optional[float]:
    return None if km is None else km * 0.621371


def m_to_ft(m: Optional[float]) -> Optional[float]:
    return None if m is None else m * 3.28084


# ---- moisture ---------------------------------------------------------------

def sat_vapor_pressure_mb(t_c: float) -> float:
    return 6.1094 * math.exp(17.625 * t_c / (t_c + 243.04))


def dew_point_c(t_c: Optional[float], rh: Optional[float]) -> Optional[float]:
    if t_c is None or rh is None or rh <= 0:
        return None
    gamma = math.log(rh / 100.0) + 17.625 * t_c / (243.04 + t_c)
    return 243.04 * gamma / (17.625 - gamma)


def wet_bulb_c(t_c: Optional[float], rh: Optional[float]) -> Optional[float]:
    if t_c is None or rh is None:
        return None
    return (t_c * math.atan(0.151977 * math.sqrt(rh + 8.313659))
            + math.atan(t_c + rh) - math.atan(rh - 1.676331)
            + 0.00391838 * rh ** 1.5 * math.atan(0.023101 * rh) - 4.686035)


# ---- comfort ----------------------------------------------------------------

def heat_index_f(t_f: Optional[float], rh: Optional[float]) -> Optional[float]:
    if t_f is None or rh is None:
        return None
    simple = 0.5 * (t_f + 61.0 + (t_f - 68.0) * 1.2 + rh * 0.094)
    if (simple + t_f) / 2 < 80:
        return simple
    hi = (-42.379 + 2.04901523 * t_f + 10.14333127 * rh - 0.22475541 * t_f * rh
          - 0.00683783 * t_f ** 2 - 0.05481717 * rh ** 2 + 0.00122874 * t_f ** 2 * rh
          + 0.00085282 * t_f * rh ** 2 - 0.00000199 * t_f ** 2 * rh ** 2)
    if rh < 13 and 80 <= t_f <= 112:
        hi -= ((13 - rh) / 4) * math.sqrt((17 - abs(t_f - 95)) / 17)
    elif rh > 85 and 80 <= t_f <= 87:
        hi += ((rh - 85) / 10) * ((87 - t_f) / 5)
    return hi


def wind_chill_f(t_f: Optional[float], wind_mph: Optional[float]) -> Optional[float]:
    if t_f is None or wind_mph is None:
        return None
    if t_f > 50 or wind_mph <= 3:
        return t_f
    v = wind_mph ** 0.16
    return 35.74 + 0.6215 * t_f - 35.75 * v + 0.4275 * t_f * v


def feels_like_f(t_f: Optional[float], rh: Optional[float], wind_kt: Optional[float]) -> Optional[float]:
    if t_f is None:
        return None
    mph = (wind_kt or 0) * 1.150779
    if t_f <= 50 and mph > 3:
        return wind_chill_f(t_f, mph)
    if t_f >= 80 and rh is not None:
        return heat_index_f(t_f, rh)
    return t_f


# ---- pressure / altitude ----------------------------------------------------

def altimeter_setting_mb(station_mb: Optional[float], elev_m: float) -> Optional[float]:
    """NWS ASOS altimeter setting from station pressure."""
    if station_mb is None:
        return None
    k = 0.190284
    p = station_mb - 0.3
    return p * (1 + (1013.25 ** k * 0.0065 / 288.15) * (elev_m / p ** k)) ** (1 / k)


def sea_level_pressure_mb(station_mb: Optional[float], elev_m: float, t_c: Optional[float]) -> Optional[float]:
    """Hypsometric reduction using the station temperature plus half the
    standard lapse over the fictitious column (same approach Tempest uses)."""
    if station_mb is None:
        return None
    t = (t_c if t_c is not None else 15.0) + 273.15 + 0.0065 * elev_m / 2
    return station_mb * math.exp(9.80665 * elev_m / (287.05 * t))


def pressure_altitude_ft(station_mb: Optional[float]) -> Optional[float]:
    if station_mb is None:
        return None
    return 145366.45 * (1 - (station_mb / 1013.25) ** 0.190284)


def pressure_altitude_from_altimeter_ft(altim_inhg: float, elev_ft: float) -> float:
    """The cockpit rule: PA = field elevation + (29.92 - altimeter) * 1000.
    Used for airports where we only have a METAR altimeter setting."""
    return elev_ft + (29.921 - altim_inhg) * 1000


def station_pressure_from_altimeter_mb(altim_mb: float, elev_m: float) -> float:
    """Inverse of the ASOS altimeter formula."""
    k = 0.190284
    return ((altim_mb ** k) - (1013.25 ** k * 0.0065 / 288.15) * elev_m) ** (1 / k) + 0.3


def density_altitude_ft(station_mb: Optional[float], t_c: Optional[float], dewpoint_c: Optional[float]) -> Optional[float]:
    """NWS density altitude using moist-air density."""
    if station_mb is None or t_c is None:
        return None
    e = sat_vapor_pressure_mb(dewpoint_c) if dewpoint_c is not None else 0.0
    t_k = t_c + 273.15
    pd = (station_mb - e) * 100
    rho = pd / (287.05 * t_k) + (e * 100) / (461.495 * t_k)
    da_km = 44.3308 - 42.2665 * rho ** 0.234969
    return da_km * 3280.84


def isa_temp_c(alt_ft: float) -> float:
    return 15 - 1.98 * alt_ft / 1000


def lcl_ft_agl(t_c: Optional[float], td_c: Optional[float]) -> Optional[float]:
    """Estimated convective cloud base (Espy): ~125 m per deg C of spread."""
    if t_c is None or td_c is None:
        return None
    return max(0.0, (t_c - td_c) * 125 * 3.28084)


def air_density(station_mb: float, t_c: float) -> float:
    return station_mb * 100 / (287.05 * (t_c + 273.15))


# ---- wind / aviation --------------------------------------------------------

def wind_components(wind_dir_true: float, wind_kt: float, runway_true: float) -> tuple[float, float]:
    """Returns (headwind, crosswind). Negative headwind is a tailwind.
    Positive crosswind is from the right."""
    angle = math.radians(wind_dir_true - runway_true)
    return wind_kt * math.cos(angle), wind_kt * math.sin(angle)


def runway_heading(designator: str) -> float:
    digits = "".join(ch for ch in designator if ch.isdigit())
    return (int(digits) * 10) % 360 or 360


def flight_category(ceiling_ft: Optional[float], vis_sm: Optional[float]) -> str:
    c = ceiling_ft if ceiling_ft is not None else 99999
    v = vis_sm if vis_sm is not None else 99
    if c < 500 or v < 1:
        return "LIFR"
    if c < 1000 or v < 3:
        return "IFR"
    if c <= 3000 or v <= 5:
        return "MVFR"
    return "VFR"


def cardinal(deg: Optional[float]) -> str:
    if deg is None:
        return "--"
    names = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
             "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
    return names[int((deg % 360) / 22.5 + 0.5) % 16]


def pressure_tendency_label(delta_inhg_3h: Optional[float]) -> str:
    """NWS-style 3-hour tendency wording."""
    if delta_inhg_3h is None:
        return "Unknown"
    d = delta_inhg_3h
    if d >= 0.06:
        return "Rising rapidly"
    if d >= 0.02:
        return "Rising"
    if d <= -0.06:
        return "Falling rapidly"
    if d <= -0.02:
        return "Falling"
    return "Steady"


def beaufort(kt: Optional[float]) -> tuple[int, str]:
    if kt is None:
        return 0, "Calm"
    scale = [(1, "Calm"), (4, "Light air"), (7, "Light breeze"), (11, "Gentle breeze"),
             (17, "Moderate breeze"), (22, "Fresh breeze"), (28, "Strong breeze"),
             (34, "Near gale"), (41, "Gale"), (48, "Strong gale"), (56, "Storm"),
             (64, "Violent storm")]
    for i, (limit, name) in enumerate(scale):
        if kt < limit:
            return i, name
    return 12, "Hurricane force"


def precip_type_name(code: Optional[int]) -> str:
    return {0: "none", 1: "rain", 2: "hail", 3: "rain + hail"}.get(code or 0, "none")


def rain_intensity(in_per_hr: float) -> str:
    if in_per_hr <= 0:
        return "None"
    if in_per_hr < 0.1:
        return "Light"
    if in_per_hr < 0.3:
        return "Moderate"
    if in_per_hr < 2.0:
        return "Heavy"
    return "Violent"


# ---- display units (text written by the server, e.g. alerts and the summary) ----
_WIND = {"kt": 1.0, "mph": 1.150779, "km/h": 1.852, "m/s": 0.514444}
_DIST = {"SM": 1.0, "mi": 1.0, "km": 1.609344, "NM": 0.868976}


def show_temp(f: float, units: dict, unit_sign: bool = True) -> str:
    """72.4 (°F) -> '72°F' or '22°C' depending on the chosen unit."""
    c = units.get("temp") == "C"
    v = (f - 32) * 5 / 9 if c else f
    return f"{round(v)}°{('C' if c else 'F') if unit_sign else ''}"


def show_wind(kt: float, units: dict) -> str:
    u = units.get("wind", "kt")
    v = kt * _WIND.get(u, 1.0)
    return f"{v:.1f} {u}" if u == "m/s" else f"{round(v)} {u}"


def show_dist(sm: float, units: dict) -> str:
    u = units.get("distance", "SM")
    return f"{sm * _DIST.get(u, 1.0):.0f} {u}"
