"""What to search for: one profile per vehicle, each with its own sources, trim rules and report page."""

import re
from dataclasses import dataclass

CROWN_PLATINUM_VIN = "JTDAFAAF"
ES_TRIM_BY_VIN = {"E": "Luxury", "F": "Ultra Luxury", "B": "F Sport Handling", "J": "F Sport Handling",
                  "C": "Base", "D": "Base / F Sport Design"}
ES_MODEL_WORDS = re.compile(r"\b(?:ES\s*)?\d{3}[a-z]?\b", re.I)
AWD = re.compile(r"\bAWD\b", re.I)


def badge_trim(text):
    """The trim out of a feed's marketing title: 'ES 350h PREMIUM+ AWD' and 'ES 350h AWD PREMIUM+' both give
    'Premium+ AWD'. The 2026 ES carries its trim in that title and not in the VIN, and its `grade` field is
    wrong on a fifth of the cars. Drive goes into the trim because the price model fits on trim, and an AWD
    car priced against front-drive comparables reads as over market when it is not."""
    s = re.sub(r"\s+", " ", (text or "")).strip()
    s = ES_MODEL_WORDS.sub("", s)
    awd = bool(AWD.search(s))
    s = AWD.sub("", s)
    # One trim, one spelling, whichever source names it: Carfax writes Premium Plus where Lexus writes PREMIUM+,
    # and two spellings would split the trim into two buckets in the price model and the filters.
    s = re.sub(r"\s*\bplus\b", "+", s, flags=re.I).strip(" -/")
    if not s:
        return None
    t = re.sub(r"\bF[- ]Sport\b", "F SPORT", s.title(), flags=re.I)
    return f"{t} AWD" if awd else t


@dataclass(frozen=True)
class Profile:
    key: str
    title: str
    make: str
    carfax_model: str
    brand: str
    series: str
    dealer_brand: int
    years: tuple
    focus: tuple
    sources: tuple
    miles: tuple = None
    vin_prefixes: tuple = ()
    new_series: str = None
    trim_from_badge: bool = False

    def matches(self, vin):
        vin = vin.upper()
        if self.vin_prefixes:
            return vin.startswith(self.vin_prefixes)
        if self.key == "es300h":
            return vin.startswith("58A") and vin[4:7] == "A1C"
        return True

    def trim(self, vin, raw, badge=None):
        vin = vin.upper()
        if self.trim_from_badge:
            return badge_trim(badge or raw)
        if self.key == "crown":
            if vin.startswith(CROWN_PLATINUM_VIN):
                return "Platinum"
            s = (raw or "").lower()
            return next((t for t in ("Nightshade", "Limited", "XLE") if t.lower() in s), None)
        if self.key == "es300h":
            return ES_TRIM_BY_VIN.get(vin[3]) if len(vin) > 3 else None
        return raw


CROWN = Profile(
    key="crown", title="Toyota Crown Platinum", make="Toyota", carfax_model="Crown", brand="TOYOTA",
    series="toyotacrown", dealer_brand=1, years=(2025, 2026), focus=("Platinum",),
    sources=("carfax", "toyota", "carfax_new", "toyota_new"), vin_prefixes=("JTDA",),
    new_series="toyotacrown")

ES300H = Profile(
    key="es300h", title="Lexus ES 300h Luxury / Ultra Luxury", make="Lexus", carfax_model="ES", brand="LEXUS",
    series="ESh", dealer_brand=2, years=(2025, 2025), focus=("Luxury", "Ultra Luxury"),
    sources=("carfax", "toyota"), miles=(10000, 25000))

# The 2026 ES is a different car from the 2025 ES 300h: new series codes in both feeds, trims named Premium,
# Premium+ and Luxury, and no trim in the VIN. The hybrid and the electric are separate profiles because a
# single price model across them would compare cars whose prices are set by different things. VIN position 5
# separates the four models with no overlap: E and G are the 350h front- and all-wheel-drive, C the 350e,
# D the 500e, which is not searched.
ES350H = Profile(
    key="es350h", title="Lexus ES 350h", make="Lexus", carfax_model="ES", brand="LEXUS",
    series="ESh", dealer_brand=2, years=(2026, 2027), focus=(),
    sources=("carfax", "toyota", "carfax_new", "lexus_new"),
    vin_prefixes=("JTHBE", "JTHBG"), new_series="eshybrid", trim_from_badge=True)

ES350E = Profile(
    key="es350e", title="Lexus ES 350e", make="Lexus", carfax_model="ES", brand="LEXUS",
    series="ESe", dealer_brand=2, years=(2026, 2027), focus=(),
    sources=("carfax", "toyota", "carfax_new", "lexus_new"),
    vin_prefixes=("JTHBC",), new_series="es", trim_from_badge=True)

PROFILES = {p.key: p for p in (CROWN, ES300H, ES350H, ES350E)}
