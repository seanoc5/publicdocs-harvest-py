"""Country name -> ISO 3166-1 alpha-3, for ``iso3:`` manifest tags.

Names follow the World Bank's WDS ``count`` field (e.g. "Egypt, Arab Republic of"), plus common
short forms. Regions ("Africa", "World") and unknown names are deliberately absent: no guess.
"""

from __future__ import annotations

import re

# ISO3 | primary name | aliases...
_TABLE = """
AFG|Afghanistan
ALB|Albania
DZA|Algeria
ASM|American Samoa
AND|Andorra
AGO|Angola
ATG|Antigua and Barbuda
ARG|Argentina
ARM|Armenia
ABW|Aruba
AUS|Australia
AUT|Austria
AZE|Azerbaijan
BHS|Bahamas, The|Bahamas
BHR|Bahrain
BGD|Bangladesh
BRB|Barbados
BLR|Belarus
BEL|Belgium
BLZ|Belize
BEN|Benin
BMU|Bermuda
BTN|Bhutan
BOL|Bolivia
BIH|Bosnia and Herzegovina
BWA|Botswana
BRA|Brazil
VGB|British Virgin Islands
BRN|Brunei Darussalam|Brunei
BGR|Bulgaria
BFA|Burkina Faso
BDI|Burundi
CPV|Cabo Verde|Cape Verde
KHM|Cambodia
CMR|Cameroon
CAN|Canada
CYM|Cayman Islands
CAF|Central African Republic
TCD|Chad
CHI|Channel Islands
CHL|Chile
CHN|China
COL|Colombia
COM|Comoros
COD|Congo, Democratic Republic of|Congo, Dem. Rep.|Democratic Republic of Congo|Democratic Republic of the Congo
COG|Congo, Republic of|Congo, Rep.|Republic of Congo
CRI|Costa Rica
CIV|Cote d'Ivoire|Côte d'Ivoire|Ivory Coast
HRV|Croatia
CUB|Cuba
CUW|Curacao|Curaçao
CYP|Cyprus
CZE|Czech Republic|Czechia
DNK|Denmark
DJI|Djibouti
DMA|Dominica
DOM|Dominican Republic
ECU|Ecuador
EGY|Egypt, Arab Republic of|Egypt, Arab Rep.|Egypt
SLV|El Salvador
GNQ|Equatorial Guinea
ERI|Eritrea
EST|Estonia
SWZ|Eswatini|Swaziland
ETH|Ethiopia
FRO|Faroe Islands
FJI|Fiji
FIN|Finland
FRA|France
PYF|French Polynesia
GAB|Gabon
GMB|Gambia, The|Gambia
GEO|Georgia
DEU|Germany
GHA|Ghana
GIB|Gibraltar
GRC|Greece
GRL|Greenland
GRD|Grenada
GUM|Guam
GTM|Guatemala
GIN|Guinea
GNB|Guinea-Bissau
GUY|Guyana
HTI|Haiti
HND|Honduras
HKG|Hong Kong SAR, China|Hong Kong
HUN|Hungary
ISL|Iceland
IND|India
IDN|Indonesia
IRN|Iran, Islamic Republic of|Iran, Islamic Rep.|Iran
IRQ|Iraq
IRL|Ireland
IMN|Isle of Man
ISR|Israel
ITA|Italy
JAM|Jamaica
JPN|Japan
JOR|Jordan
KAZ|Kazakhstan
KEN|Kenya
KIR|Kiribati
PRK|Korea, Democratic People's Republic of|Korea, Dem. People's Rep.|North Korea
KOR|Korea, Republic of|Korea, Rep.|South Korea
XKX|Kosovo
KWT|Kuwait
KGZ|Kyrgyz Republic|Kyrgyzstan
LAO|Lao People's Democratic Republic|Lao PDR|Laos
LVA|Latvia
LBN|Lebanon
LSO|Lesotho
LBR|Liberia
LBY|Libya
LIE|Liechtenstein
LTU|Lithuania
LUX|Luxembourg
MAC|Macao SAR, China|Macao
MDG|Madagascar
MWI|Malawi
MYS|Malaysia
MDV|Maldives
MLI|Mali
MLT|Malta
MHL|Marshall Islands
MRT|Mauritania
MUS|Mauritius
MEX|Mexico
FSM|Micronesia, Federated States of|Micronesia, Fed. Sts.|Micronesia
MDA|Moldova|Republic of Moldova
MCO|Monaco
MNG|Mongolia
MNE|Montenegro
MAR|Morocco
MOZ|Mozambique
MMR|Myanmar|Burma
NAM|Namibia
NRU|Nauru|Naoero
NPL|Nepal
NLD|Netherlands
NCL|New Caledonia
NZL|New Zealand
NIC|Nicaragua
NER|Niger
NGA|Nigeria
MKD|North Macedonia|Macedonia
MNP|Northern Mariana Islands
NOR|Norway
OMN|Oman
PAK|Pakistan
PLW|Palau
PAN|Panama
PNG|Papua New Guinea
PRY|Paraguay
PER|Peru
PHL|Philippines
POL|Poland
PRT|Portugal
PRI|Puerto Rico
QAT|Qatar
ROU|Romania
RUS|Russian Federation|Russia
RWA|Rwanda
WSM|Samoa
SMR|San Marino
STP|Sao Tome and Principe|São Tomé and Príncipe
SAU|Saudi Arabia
SEN|Senegal
SRB|Serbia
SYC|Seychelles
SLE|Sierra Leone
SGP|Singapore
SXM|Sint Maarten (Dutch part)|Sint Maarten
SVK|Slovak Republic|Slovakia
SVN|Slovenia
SLB|Solomon Islands
SOM|Somalia
ZAF|South Africa
SSD|South Sudan
ESP|Spain
LKA|Sri Lanka
KNA|St. Kitts and Nevis|Saint Kitts and Nevis
LCA|St. Lucia|Saint Lucia
MAF|St. Martin (French part)|Saint Martin
VCT|St. Vincent and the Grenadines|Saint Vincent and the Grenadines
SDN|Sudan
SUR|Suriname
SWE|Sweden
CHE|Switzerland
SYR|Syrian Arab Republic|Syria
TJK|Tajikistan
TZA|Tanzania|United Republic of Tanzania
THA|Thailand
TLS|Timor-Leste|East Timor
TGO|Togo
TON|Tonga
TTO|Trinidad and Tobago
TUN|Tunisia
TUR|Turkiye|Türkiye|Turkey
TKM|Turkmenistan
TCA|Turks and Caicos Islands
TUV|Tuvalu
UGA|Uganda
UKR|Ukraine
ARE|United Arab Emirates
GBR|United Kingdom
USA|United States|United States of America
URY|Uruguay
UZB|Uzbekistan
VUT|Vanuatu
VEN|Venezuela, Republica Bolivariana de|Venezuela, RB|Venezuela, Bolivarian Republic of|Venezuela
VNM|Vietnam|Viet Nam
VIR|Virgin Islands (U.S.)|Virgin Islands, U.S.
PSE|West Bank and Gaza|Palestine
YEM|Yemen, Republic of|Yemen, Rep.|Yemen
ZMB|Zambia
ZWE|Zimbabwe
"""


def _norm(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip().casefold()


NAME_TO_ISO3: dict[str, str] = {}
for _line in _TABLE.strip().splitlines():
    _code, *_names = _line.split("|")
    for _n in _names:
        NAME_TO_ISO3[_norm(_n)] = _code


ISO3_TO_NAME: dict[str, str] = {}
for _line in _TABLE.strip().splitlines():
    _code, _primary, *_ = _line.split("|")
    ISO3_TO_NAME[_code] = _primary


def name_for_iso3(code: str) -> str | None:
    """WDS-style primary country name for an ISO3 code (case-insensitive), or None if unknown."""
    return ISO3_TO_NAME.get(code.strip().upper())


def iso3_codes(value: str | None) -> list[str]:
    """ISO3 codes for a WDS-style country value: one name, or several joined by ``,`` / ``;``.

    Names that themselves contain a comma ("Korea, Republic of") are matched first, longest run of
    segments wins. Unrecognised segments (regions, typos) are skipped. Codes are unique, in order.
    """
    if not value:
        return []
    parts = [p for p in re.split(r"[;,]", value) if p.strip()]
    codes: list[str] = []
    i = 0
    while i < len(parts):
        for j in range(min(len(parts), i + 4), i, -1):
            code = NAME_TO_ISO3.get(_norm(",".join(parts[i:j])))
            if code:
                if code not in codes:
                    codes.append(code)
                i = j
                break
        else:
            i += 1
    return codes


def iso3_tags(value: str | None) -> list[str]:
    return [f"iso3:{c}" for c in iso3_codes(value)]


_NAMES_LONGEST_FIRST = sorted((n for n in NAME_TO_ISO3 if "," not in n), key=len, reverse=True)


def countries_in_text(text: str | None) -> list[str]:
    """ISO3 codes of countries named in free text (whole words; longest name first, so "Equatorial Guinea"
    is not also "Guinea"). Names containing a comma ("Korea, Republic of") are not searched for."""
    rest = f" {_norm(text or '')} "
    codes: list[str] = []
    for name in _NAMES_LONGEST_FIRST:
        pat = rf"(?<![\w]){re.escape(name)}(?![\w])"
        if re.search(pat, rest):
            rest = re.sub(pat, " ", rest)
            code = NAME_TO_ISO3[name]
            if code not in codes:
                codes.append(code)
    return codes
