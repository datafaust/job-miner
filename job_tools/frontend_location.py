"""Shared conservative location exclusions for display and automatic grading.

Only recognize a single geographic restriction. Unfamiliar labels and multiple
locations remain visible; commas in city/state/country addresses are not lists.
This deliberately does not infer eligibility from a posting's description.
"""

import re


# New York is intentionally absent. Country-wide US and worldwide labels do
# not match any exclusion, and therefore remain visible.
_OTHER_STATES = """Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|
Delaware|Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|
Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|
Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|North Carolina|
North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|
South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|West Virginia|
Wisconsin|Wyoming|District of Columbia|D\\.?C\\.?""".replace("\n", "")
_OTHER_CODES = (
    "AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|"
    "MS|MO|MT|NE|NV|NH|NJ|NM|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC"
)
_US_COUNTRY = r"(?:US|USA|U\.S\.?|U\.S\.A\.?|United States(?: of America)?)"
_OTHER_STATE = rf"(?:{_OTHER_STATES}|{_OTHER_CODES})"
_US_CITIES = (
    "San Francisco|San Franciso|SF|SF Bay Area|San Francisco Bay Area|Bay Area|"
    "Los Angeles|LA|Seattle|Bellevue|Portland|Boston|Chicago|Dallas|Austin|Houston|"
    "San Diego|San Jose|Santa Clara|Palo Alto|San Mateo|Irvine|Burlingame|"
    "Denver|Boulder|Phoenix|Atlanta|Miami|Tampa|Orlando|Charlotte|Raleigh|"
    "Columbus|Detroit|Minneapolis|Philadelphia|Pittsburgh|Nashville|"
    "Salt Lake City|Las Vegas|Baltimore|Washington"
)
_FOREIGN_COUNTRIES = (
    "Canada|CAN|United Kingdom|UK|U.K.|Great Britain|England|Scotland|Wales|"
    "Ireland|Germany|Poland|Romania|Australia|New Zealand|France|Spain|Portugal|"
    "Netherlands|Brazil|Mexico|Singapore|Japan|Philippines|South Africa|"
    "United Arab Emirates|UAE|Israel|India|Pakistan|Bangladesh|China|Taiwan|"
    "South Korea|Indonesia|Malaysia|Thailand|Vietnam|Italy|Estonia|Luxembourg|"
    "Sweden|Norway|Denmark|Finland|Switzerland|Austria|Belgium|Czech Republic|"
    "Czechia|Ukraine|Turkey|Türkiye|Greece|Hungary|Serbia|Croatia|Lithuania|Latvia|"
    "Iceland|Argentina|Chile|Colombia|Peru|Costa Rica|Uruguay|Ecuador|Venezuela|"
    "Saudi Arabia|Egypt|Nigeria|Kenya|Ghana|Morocco"
)
_FOREIGN_REGIONS = "Latin America|LATAM|Europe|EU|EMEA|APAC|Asia|Africa|Middle East"
_FOREIGN_CITIES = (
    "London|Toronto|Vancouver|Calgary|Montreal|Ottawa|Dublin|Berlin|Warsaw|"
    "Stockholm|Paris|Madrid|Lisbon|Amsterdam|Dubai|Kuala Lumpur|Mexico City|"
    "Ciudad de México|München|Munich|Sydney|Melbourne|Bangalore|Bengaluru|Mumbai"
)
_FOREIGN_PROVINCES = "Ontario|Alberta|British Columbia|Quebec"

_SINGLE_RESTRICTION = re.compile(
    rf"(?:"
    # A US address may begin with the country, e.g. USA - Boston, MA.
    rf"(?:{_US_COUNTRY}\s*-\s*)?"
    rf"(?:{_US_CITIES})(?:\s*,\s*{_OTHER_STATE})?(?:\s*,\s*{_US_COUNTRY})?"
    rf"|{_OTHER_STATE}(?:\s*,\s*{_US_COUNTRY})?"
    # Remote OK sometimes repeats the city and includes its federal territory.
    rf"|Kuala Lumpur(?:\s*,\s*Kuala Lumpur)?"
    rf"(?:\s*,\s*Wilayah Persekutuan Kuala Lumpur)?\s*,\s*Malaysia"
    rf"|(?:{_FOREIGN_COUNTRIES}|{_FOREIGN_REGIONS}|{_FOREIGN_PROVINCES})"
    rf"|(?:{_FOREIGN_CITIES})(?:\s*,\s*(?:{_FOREIGN_PROVINCES}))?"
    rf"(?:\s*,\s*(?:{_FOREIGN_COUNTRIES}))?"
    rf")",
    re.IGNORECASE,
)


def excludes_new_york_location(job):
    """Hide remote/hybrid jobs with one clearly incompatible location label."""
    if job.get("remote_status") not in {"remote", "hybrid"}:
        return False
    label = job.get("location")
    if not isinstance(label, str) or not label.strip():
        return False
    # Source adapters join multiple labels with semicolons. Other common list
    # separators are also preserved, regardless of the locations they contain.
    if re.search(r"[;|/\n]|\s(?:or|and|&)\s", label, re.I):
        return False
    label = label.strip()
    label = re.sub(r"^(?:remote|hybrid)\b\s*[,:(\-]*\s*", "", label, flags=re.I)
    label = re.sub(r"^work (?:must|can) be performed (?:in|from)\s+", "", label, flags=re.I)
    label = re.sub(r"^(?:only\s+)?(?:within|in|from)\s+", "", label, flags=re.I)
    label = re.sub(r"\s*[-,(]*\s*(?:remote|hybrid)\s*\)?$", "", label, flags=re.I)
    label = re.sub(r"\s+(?:only|based|residents only)$", "", label, flags=re.I)
    label = label.strip(" ()")
    return _SINGLE_RESTRICTION.fullmatch(label) is not None
