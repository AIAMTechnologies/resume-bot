"""Recognize US and Canadian ATS locations that omit their country."""
import re

US_STATES = dict(zip(
    'AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC'.split(),
    'Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|West Virginia|Wisconsin|Wyoming|District of Columbia'.split('|'), strict=True))


US_CITIES = ("San Francisco", "New York", "NYC", "Seattle", "Austin", "Boston", "Chicago", "Los Angeles",
             "Denver", "Atlanta", "Dallas", "Houston", "Miami", "Washington, D.C.", "Palo Alto", "Mountain View",
             "San Jose", "Sunnyvale", "San Diego", "Portland", "Philadelphia", "Phoenix", "Salt Lake City",
             "Pittsburgh", "Minneapolis", "Raleigh", "Nashville", "Bay Area")


def is_us_location(location: str) -> bool:
    if re.search(r'\b(United States|USA|US)\b|\bU\.S\.(?:A\.)?', location, re.I):
        return True
    if any(re.search(rf"\b{re.escape(city)}\b", location, re.I) for city in US_CITIES):
        return True
    # Require a city/state separator to avoid e.g. Georgia (the country).
    states = '|'.join([*US_STATES, *US_STATES.values()])
    return bool(re.search(r',\s*(?:' + states + r')(?:\s+\d{5})?\s*$', location, re.I))


CA_PLACES = ("Canada", "Ontario", "Quebec", "Québec", "British Columbia", "Alberta", "Manitoba", "Saskatchewan",
             "Nova Scotia", "New Brunswick", "Newfoundland", "Prince Edward Island", "Toronto", "GTA", "Vancouver",
             "Montreal", "Montréal", "Ottawa", "Calgary", "Edmonton", "Waterloo", "Kitchener", "Mississauga",
             "Winnipeg", "Halifax", "Markham", "Brampton", "Hamilton", "Burnaby", "Guelph", "Oakville", "Vaughan")
_CA_PLACE_RE = re.compile(r"\b(" + "|".join(re.escape(p) for p in CA_PLACES) + r")\b", re.I)
# Province codes as written in postings ("Toronto, ON", "Remote - BC"); upper-case only, so the word "on" never counts.
_CA_PROVINCE_RE = re.compile(r"(?:^|[\s,(/-])(ON|BC|AB|QC|MB|SK|NS|NB|NL|PE)(?=$|[\s,)/])")


def is_canada_location(location: str) -> bool:
    return bool(_CA_PLACE_RE.search(location or "") or _CA_PROVINCE_RE.search(location or ""))
