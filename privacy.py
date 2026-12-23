"""
Take house numbers and license plates out of incident text before it is published.

The database keeps the original wording. The dashboard and Facebook posts go through here:
"1234 Sample Road" becomes "Sample Road", while numbers that are part of a street or
highway name ("West 47th Street", "I-480 East") stay.
"""
import re

_SUFFIX = (
    r"(?:Street|St|Road|Rd|Avenue|Ave|Drive|Dr|Lane|Ln|Boulevard|Blvd|Court|Ct|Place|Pl|Parkway|Pkwy|"
    r"Circle|Cir|Terrace|Ter|Trail|Trl|Way|Highway|Hwy|Pike|Square|Sq|Oval|Row|Run|Loop|Alley|Plaza|Path)"
)
_DIRECTION = r"(?:North|South|East|West|[NSEW])"
_HIGHWAY = r"(?:2|3|6|8|10|14|17|20|21|42|43|71|77|80|82|87|90|91|175|176|237|252|271|322|422|480|490)"

# Spelled as heard: 1234, 12.345, 12-345, 123-45th, 1-2-3-4.
_NUMBER = r"\d+(?:[-.,]\d+)*(?:st|nd|rd|th)?[A-Za-z]?"

# Numbers in a location that are not a house number.
_KEEP = re.compile(
    rf"\b{_DIRECTION}\.?\s?\d{{1,3}}(?:st|nd|rd|th)?\b(?![-.]\d)"                 # West 47, E69
    r"|(?<![\d.-])\b\d{1,3}(?:st|nd|rd|th)\b"                                      # 53rd
    rf"|(?<![\d.-])\b{_HIGHWAY}\s+(?:North|South|East|West)(?:bound)?\b"
    rf"(?!\s+(?:\d|[A-Z][\w']*\s+{_SUFFIX}\b))"                                    # 480 East, not 480 East 131st
    r"|\b\d{1,3}\s+(?:North|South|East|West)bound\b"
    r"|\b(?:I|US|SR|OH|Route|Rte?|Interstate|Exit|Mile(?:\s+Marker)?|Terminal|Gate|Pier|Engine|Medic|Station)"
    r"[-\s.]*\d{1,3}\b(?![-.]\d)"                                                  # I-480, Exit 12
    r"|\b\d{1,3}00\s+block\b"
    r"|\b\d+-year-old\b"
    r"|\b7-Eleven\b",
    re.IGNORECASE,
)
_UNIT = r"(?:Apartment|Apt|Room|Rm|Suite|Ste|Unit|Lot)\.?\s*(?:number\s+|no\.?\s*|#\s*)?(?:\d+[A-Za-z]?|[A-Z]\d*)\b"
_LOCATION_NUMBER = re.compile(rf"#?\b{_NUMBER}(?=\b|-)")

# In a sentence most numbers are not addresses (ages, medic units, model years), so
# one only goes when a street name follows it.
_NAME_WORD = r"(?:\d{1,3}(?:st|nd|rd|th)?|[A-Z][\w.']*)"
_SENTENCE_ADDRESS = re.compile(
    rf"(?<![\w$#-])\d+(?:[-.,]\d+)*[A-Z]?,?[\s-]+(?={_NAME_WORD}(?:\s+{_NAME_WORD}){{0,4}}\s+{_SUFFIX}\b)"
)
_SENTENCE_AT = re.compile(
    r"(\(|\b(?:at|near|to|outside|address(?: of)?|from|on|of|in|inside|the|and)\s+)\d{3,5}[A-Z]?,?\s+(?=[A-Z])"
    r"(?!(?:Acura|Audi|BMW|Buick|Cadillac|Chev|Chrysler|Dodge|Ford|GMC|Honda|Hyundai|Infiniti|Jeep|Kia|Lexus|"
    r"Lincoln|Mazda|Mercedes|Mercury|Nissan|Pontiac|Ram|Subaru|Tesla|Toyota|Volkswagen|Volvo)\w*)"
)
_SENTENCE_NUMBER_ONLY = re.compile(r"\b(at|address(?: of)?|house(?: number)?)\s+\d{3,5}(?=[.,;]|$)")
_SENTENCE_UNIT = re.compile(
    r",?\s*\b(?:in\s+|to\s+|outside\s+|inside\s+|at\s+|of\s+)?"
    r"(?:[Aa]partment|[Aa]pt|[Rr]oom|[Ss]uite)\.?\s*(?:number\s+|#\s*)?\d+[A-Za-z]?\b"
)

# "plate ABC-1234", "license plate, King Walter Zebra 1234", "plate was reported as 123-ABC"
_PLATE_TEXT = r"(?=[^.;,)]{0,45}\d)(?:(?:[A-Z]\w*|\d[A-Z0-9]*)(?:-ray)?(?:[\s-]+|(?=[.,;)\"]|$)))+"
_PLATE = re.compile(
    r"\b((?:[Pp]late|[Tt]ag)s?"
    r"(?:\s+(?:number|is|was|reported|updated|given|matching|ending|in|as|of|reading))*)[:,]?\s+"
    rf"(?:\({_PLATE_TEXT}\)|\"{_PLATE_TEXT}\"|{_PLATE_TEXT})"
)
_BARE_PLATE = re.compile(r"\b[A-Z]{3}-\d{4}\b")

# How far a map pin may land from the real spot, in degrees: up to about 280 m
# north or south and 210 m east or west.
_MAP_GRID = 0.005


def _tidy(text: str) -> str:
    text = re.sub(r"\(\s*\)", "", text)
    text = re.sub(r"\s+([,.;)])", r"\1", text)
    text = re.sub(r"(?:,\s*){2,}", ", ", text)
    return re.sub(r"\s{2,}", " ", text).strip()


def public_location(location: str | None) -> str:
    """Return a location without house or apartment numbers; empty if nothing is left."""
    if not location:
        return ""
    text = re.sub(rf",?\s*\b{_UNIT}", "", location, flags=re.IGNORECASE)
    kept: list[str] = []

    def _hold(match: re.Match) -> str:
        kept.append(match.group(0))
        return f"\x00{chr(0xE000 + len(kept) - 1)}\x00"

    # "1234-E69" and "1234E72" are a house number joined to a street, so split them first.
    text = re.sub(r"\b(\d{2,5})-?(?=[NSEW]\.?\s?\d)", r"\1 ", text)
    text = _LOCATION_NUMBER.sub("", _KEEP.sub(_hold, text))
    text = re.sub("\x00(.)\x00", lambda m: kept[ord(m.group(1)) - 0xE000], text)
    text = _tidy(text).strip(" ,.;-#/&")
    return text if re.search(r"[A-Za-z]{2}|[NSEW]\.?\s?\d", text) else ""


def _public_sentence(text: str) -> str:
    text = _SENTENCE_ADDRESS.sub("", text)
    text = _SENTENCE_AT.sub(r"\1", text)
    text = _SENTENCE_NUMBER_ONLY.sub(r"\1 an address", text)
    return _tidy(_SENTENCE_UNIT.sub("", text))


def _hide_plates(text: str) -> str:
    def _replace(match: re.Match) -> str:
        return f"{match.group(1)} withheld" + (" " if match.group(0)[-1].isspace() else "")
    return _BARE_PLATE.sub("(plate withheld)", _PLATE.sub(_replace, text))


def public_summary(summary: str | None) -> str:
    """Return a '[time] type — location — description' post without house numbers or plates."""
    parts = _hide_plates(summary or "").split(" — ")
    if len(parts) < 3:
        return " — ".join(_public_sentence(part) for part in parts)
    head, location, *rest = parts
    return " — ".join([_public_sentence(head), public_location(location) or "Location withheld",
                       *(_public_sentence(part) for part in rest)])


def public_point(lat: float, lon: float) -> tuple[float, float]:
    """Move a map pin to a coarse grid so it can't mark one house."""
    return (round(round(lat / _MAP_GRID) * _MAP_GRID, 3), round(round(lon / _MAP_GRID) * _MAP_GRID, 3))


def public_incident(row: dict) -> dict:
    """Return a copy of a database row that is safe to publish."""
    public = dict(row)
    public.pop("raw_transcript", None)
    public["location"] = public_location(row.get("location"))
    public["summary"] = public_summary(row.get("summary"))
    if row.get("lat") is not None and row.get("lon") is not None:
        public["lat"], public["lon"] = public_point(row["lat"], row["lon"])
    return public
