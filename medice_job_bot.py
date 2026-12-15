import os
import re
import sys
import time
import html
import argparse
import smtplib
import ssl
import base64
import json
from datetime import datetime, date, timedelta
from email.message import EmailMessage
from urllib.parse import quote_plus, unquote, urlencode, urljoin, urlsplit, urlunsplit, parse_qsl
import xml.etree.ElementTree as ET
import requests
from bs4 import BeautifulSoup
from jinja2 import Environment, select_autoescape

# --- CONFIGURATION (Environment variables with safe defaults) ---
if os.path.exists(".env"):
    try:
        with open(".env", "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, val = line.split("=", 1)
                    os.environ.setdefault(key.strip(), val.strip())
    except Exception as e:
        print(f"Info: Could not load .env file: {e}")

# Email Configuration
SMTP_SERVER = os.environ.get("SMTP_SERVER", "smtp.gmail.com")
SMTP_PORT = int(os.environ.get("SMTP_PORT", 587))
SMTP_USERNAME = os.environ.get("SMTP_USERNAME", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
FROM_EMAIL = os.environ.get("FROM_EMAIL", SMTP_USERNAME)
TO_EMAIL = os.environ.get("TO_EMAIL", "")

# Job Filter & Report Mode Configuration
DAYS_WINDOW = int(os.environ.get("DAYS_WINDOW", 3))
REPORT_MODE = os.environ.get("REPORT_MODE", "auto").strip().lower()
WEEKLY_DIGEST_WEEKDAY = os.environ.get("WEEKLY_DIGEST_WEEKDAY", "6").strip().lower()
TEST_RUN = os.environ.get("TEST_RUN", "false").lower() == "true"
DRY_RUN = os.environ.get("DRY_RUN", "false").lower() == "true"
SEND_EMPTY_REPORTS = os.environ.get("SEND_EMPTY_REPORTS", "false").lower() == "true"
ENABLE_ROLE_FILTER = os.environ.get("ENABLE_ROLE_FILTER", "true").lower() == "true"
INCLUDE_UNDATED_JOBS = os.environ.get("INCLUDE_UNDATED_JOBS", "false").lower() == "true"
EXCLUDE_COMPANIES = {
    c.strip().lower()
    for c in os.environ.get("EXCLUDE_COMPANIES", "Chiesi").split(",")
    if c.strip()
}

WEEKDAY_MAP = {
    "0": 0, "mon": 0, "monday": 0, "mo": 0, "montag": 0,
    "1": 1, "tue": 1, "tuesday": 1, "di": 1, "dienstag": 1,
    "2": 2, "wed": 2, "wednesday": 2, "mi": 2, "mittwoch": 2,
    "3": 3, "thu": 3, "thursday": 3, "do": 3, "donnerstag": 3,
    "4": 4, "fri": 4, "friday": 4, "fr": 4, "freitag": 4,
    "5": 5, "sat": 5, "saturday": 5, "sa": 5, "samstag": 5,
    "6": 6, "sun": 6, "sunday": 6, "so": 6, "sonntag": 6,
}


def parse_weekday(value, default=6):
    """Parses weekday setting (0=Monday .. 6=Sunday, or German/English name)."""
    if value is None:
        return default
    key = str(value).strip().lower()
    return WEEKDAY_MAP.get(key, default)


def resolve_report_mode(mode_setting=None, today=None, digest_weekday_setting=None):
    """
    Resolves effective report mode ('new' or 'all'):
    - 'all' / 'weekly' / 'digest' / 'full' -> 'all' (all currently open matching jobs)
    - 'new' / 'delta' / 'recent' -> 'new' (only new jobs within DAYS_WINDOW)
    - 'auto' (default) -> 'all' on WEEKLY_DIGEST_WEEKDAY (Sunday=6), else 'new'
    """
    raw = (mode_setting if mode_setting is not None else REPORT_MODE) or "auto"
    norm = str(raw).strip().lower()
    if norm in ("all", "weekly", "digest", "full"):
        return "all"
    if norm in ("new", "delta", "recent"):
        return "new"
    if norm not in ("auto", ""):
        print(f"Warning: Unknown REPORT_MODE '{raw}', falling back to 'auto'.")
    ref_day = today or date.today()
    digest_day = parse_weekday(
        digest_weekday_setting if digest_weekday_setting is not None else WEEKLY_DIGEST_WEEKDAY,
        default=6,
    )
    return "all" if ref_day.weekday() == digest_day else "new"

# Compact high-yield search keywords for targeted ATS queries
PROFILE_SEARCH_QUERIES = ("Medical", "MSL", "Patient", "Affairs", "Policy")

# --- ROLE & LOCATION PROFILE MATCHING ---
# Tailored for: Senior/National Patient Advocacy (10+ yrs Pharma) + MSL certification
ROLE_CATEGORIES = [
    (
        "msl",
        "🎯 MSL / Field Medical",
        0,
        [
            re.compile(r"\bmedical\s+science\s+liaison(?:\s+manager)?\b", re.I),
            re.compile(r"\bmslm?\b", re.I),
            re.compile(r"\bfield\s+medical\b", re.I),
            re.compile(r"\bmedical\s+liaison\b", re.I),
            re.compile(r"\bscientific\s+liaison\b", re.I),
            re.compile(r"\bfield\s+scientific\s+(?:advisor|manager|liaison)\b", re.I),
            re.compile(r"\bmedical\s+field\b", re.I),
            re.compile(r"\bregional\s+medical\s+(?:advisor|liaison|manager|lead|director)\b", re.I),
        ],
    ),
    (
        "patient_advocacy",
        "🤝 Patient Advocacy",
        1,
        [
            re.compile(r"\bpatient\s+advocacy\b", re.I),
            re.compile(r"\bpatient\s+advocate\b", re.I),
            re.compile(r"\bpatient\s+engagement\b", re.I),
            re.compile(r"\bpatient\s+affairs\b", re.I),
            re.compile(r"\bpatient\s+relations\b", re.I),
            re.compile(r"\bpatient\s+partnerships?\b", re.I),
            re.compile(r"\bpatient\s+journey\s+partner\b", re.I),
            re.compile(r"\bpatient\s+pathway\b", re.I),
            re.compile(r"\bpatient\s+centricity\b", re.I),
            re.compile(r"\bpatient\s+experience\b", re.I),
            re.compile(r"\bpatient\s+empowerment\b", re.I),
            re.compile(r"\bpatient\s+community\b", re.I),
            re.compile(r"\bpatient\s+access\b", re.I),
            re.compile(r"\bpatientenorganisation(?:en)?\b", re.I),
            re.compile(r"\bpatientenvertretung(?:en)?\b", re.I),
            re.compile(r"\bpatientenbelange\b", re.I),
        ],
    ),
    (
        "medical_affairs",
        "🔬 Medical Affairs",
        2,
        [
            re.compile(r"\bmedical\s+affairs\b", re.I),
            re.compile(r"\bscientific\s+affairs\b", re.I),
            re.compile(r"\bmedical\s+advisor\b", re.I),
            re.compile(r"\bscientific\s+advisor\b", re.I),
            re.compile(r"\bmedical\s+manager\b", re.I),
            re.compile(r"\bmedical\s+scientific\s+manager\b", re.I),
            re.compile(r"\bmedical\s+lead\b", re.I),
            re.compile(r"\bmedical\s+head\b", re.I),
            re.compile(r"\bcountry\s+medical\s+(?:head|director|lead|manager)\b", re.I),
            re.compile(r"\bhead\s+of\s+medical\b", re.I),
            re.compile(r"\bdirector\s+medical\b", re.I),
            re.compile(r"\bmedical\s+director\b", re.I),
            re.compile(r"\bmedical\s+strategy\b", re.I),
            re.compile(r"\bmedical\s+education\b", re.I),
            re.compile(r"\bmedical\s+excellence\b", re.I),
            re.compile(r"\bmedical\s+communications?\b", re.I),
            re.compile(r"\bscientific\s+communications?\b", re.I),
        ],
    ),
    (
        "public_affairs",
        "🏛️ Public Affairs & Policy",
        3,
        [
            re.compile(r"\bpublic\s+affairs\b", re.I),
            re.compile(r"\bhealth(?:care)?\s+policy\b", re.I),
            re.compile(r"\bpolicy\s+affairs\b", re.I),
            re.compile(r"\bgovernment(?:al)?\s+affairs\b", re.I),
            re.compile(r"\bexternal\s+affairs\b", re.I),
            re.compile(r"\bcorporate\s+affairs\b", re.I),
            re.compile(r"\bhealthcare\s+stakeholder\b", re.I),
            re.compile(r"\bstakeholder\s+(?:relations|engagement|affairs)\b", re.I),
            re.compile(r"\bgesundheitspolitik\b", re.I),
            re.compile(r"\bgesundheitspolitische\w*\b", re.I),
        ],
    ),
]

# Negative exclusions: student/entry-level, IT/SAP, production, safety/coding/writing, pure sales
NEGATIVE_TITLE_PATTERNS = [
    # Entry-level / Students (10+ years experience profile)
    re.compile(r"werkstudent(?:in|en)?\b", re.I),
    re.compile(r"\bworking\s+student\b", re.I),
    re.compile(r"\bstudent(?:in|en|ische\w*)?\b", re.I),
    re.compile(r"praktik(?:um|ant(?:in|en)?)\b", re.I),
    re.compile(r"\bintern(?:ship)?\b", re.I),
    re.compile(r"\bausbildung(?:sstelle)?\b", re.I),
    re.compile(r"\bazubi\b", re.I),
    re.compile(r"\btrainee\b", re.I),
    re.compile(r"\bduales?\s+studium\b", re.I),
    re.compile(r"\b(?:bachelor|master|abschluss)arbeit\b", re.I),
    re.compile(r"\bthesis\b", re.I),
    re.compile(r"\bapprentice(?:ship)?\b", re.I),
    re.compile(r"\brechtsreferendar\b", re.I),
    re.compile(r"\bpharmazeut(?:in)?\s+im\s+praktikum\b", re.I),
    # IT / SAP / Engineering
    re.compile(r"\bsap\b", re.I),
    re.compile(r"\bsoftware\b", re.I),
    re.compile(r"\bdeveloper\b", re.I),
    re.compile(r"\bentwickler\b", re.I),
    re.compile(r"\bdevops\b", re.I),
    re.compile(r"\bcloud\b", re.I),
    re.compile(r"\bcyber\s?security\b", re.I),
    re.compile(r"\bdata\s+engineer\b", re.I),
    re.compile(r"\bit\s+(?:manager|architect|specialist|consultant|administrator|support|infrastructure|lead)\b", re.I),
    re.compile(r"\bsystem\s+administrator\b", re.I),
    re.compile(r"\berp\b", re.I),
    re.compile(r"\b(?:it|cloud|software|solution|enterprise|data|domain|infrastructure)\s+architect\b", re.I),
    # Production / Logistics / Finance / HR / Unrelated Clinical & Pure Sales
    re.compile(r"\bproduktion\b", re.I),
    re.compile(r"\bproduction\b", re.I),
    re.compile(r"\bmanufacturing\b", re.I),
    re.compile(r"\bwarehouse\b", re.I),
    re.compile(r"\blager\b", re.I),
    re.compile(r"\bsupply\s+chain\b", re.I),
    re.compile(r"\btechniker\b", re.I),
    re.compile(r"\btechnician\b", re.I),
    re.compile(r"\boperator\b", re.I),
    re.compile(r"\bmechatroniker\b", re.I),
    re.compile(r"\belektroniker\b", re.I),
    re.compile(r"\bfacility\b", re.I),
    re.compile(r"\baccounting\b", re.I),
    re.compile(r"\bbuchhaltung\b", re.I),
    re.compile(r"\bbilanzbuchhalter\b", re.I),
    re.compile(r"\bpayroll\b", re.I),
    re.compile(r"\brecruiter\b", re.I),
    re.compile(r"\btalent\s+acquisition\b", re.I),
    re.compile(r"\bempfang\b", re.I),
    re.compile(r"\breception\b", re.I),
    re.compile(r"\bmedical\s+coding\b", re.I),
    re.compile(r"\bmedical\s+writ(?:ing|er)\b", re.I),
    re.compile(r"\bpatient\s+safety\b", re.I),
    re.compile(r"\bpharmacovigilance\b", re.I),
    re.compile(r"\bpharmakovigilanz\b", re.I),
    re.compile(r"\bpharmareferent(?:in)?\b", re.I),
    re.compile(r"\bsales\s+rep(?:resentative)?\b", re.I),
    re.compile(r"\baußendienstmitarbeiter(?:in)?\b", re.I),
    re.compile(r"\bstudy\s+nurse\b", re.I),
    re.compile(r"\bpflegefachkraft\b", re.I),
    re.compile(r"\bkrankenpfleger(?:in)?\b", re.I),
    re.compile(r"\bpathologist\b", re.I),
    re.compile(r"\bbiostatistician\b", re.I),
    re.compile(r"\bmedical\s+device\s+engineer\b", re.I),
]

NEGATIVE_LEVEL_PATTERNS = [
    re.compile(r"\b(?:werkstudent|working\s+student|praktik|intern(?:ship)?|ausbildung|azubi|student|apprentice)\b", re.I),
]

GERMANY_POSITIVE_PATTERN = re.compile(
    r"\b(?:germany|deutschland|allemagne|alemania|dach|d-a-ch|deu|bundesweit|deutschlandweit|"
    r"norddeutschland|süddeutschland|ostdeutschland|westdeutschland|mitteldeutschland|"
    r"nrw|nordrhein-?westfalen|nordrhein|bayern|bavaria|baden-?württemberg|baden-?wuerttemberg|"
    r"hessen|hesse|niedersachsen|lower\s+saxony|sachsen-?anhalt|sachsen|saxony|"
    r"rheinland-?pfalz|rheinland|saarland|schleswig-?holstein|schleswig|"
    r"brandenburg|thüringen|thueringen|thuringia|mecklenburg-?vorpommern|mecklenburg|"
    r"berlin|münchen|muenchen|munich|hamburg|frankfurt|köln|koeln|cologne|"
    r"düsseldorf|duesseldorf|stuttgart|hannover|hanover|bremen|leipzig|dresden|"
    r"nürnberg|nuernberg|nuremberg|mainz|mannheim|heidelberg|freiburg|karlsruhe|"
    r"essen|dortmund|bochum|münster|muenster|bonn|wiesbaden|darmstadt|ingelheim|"
    r"leverkusen|wuppertal|ulm|neu-?ulm|biberach|penzberg|grenzach|wyhlen|marburg|"
    r"monheim|iserlohn|neuss|bad\s+homburg|bad\s+vilbel|bad\s+soden|bad\s+aibling|"
    r"alzey|schwabenheim|aachen|kiel|rostock|augsburg|kempten|osnabrück|osnabrueck|"
    r"oldenburg|trier|saarbrücken|saarbruecken|bielefeld|erlangen|regensburg|"
    r"würzburg|wuerzburg|göttingen|goettingen|kassel|braunschweig|magdeburg|"
    r"halle|erfurt|jena|weimar|potsdam|lübeck|luebeck|flensburg|koblenz|gießen|giessen|"
    r"schwerin|holzkirchen|planegg|martinsried|gräfelfing|graefelfing|"
    r"unterschleißheim|unterschleissheim|ismaning|haar|garching|starnberg|"
    r"neu-?isenburg|eschborn|dreieich|langen|offenbach|hanau|kronberg|oberursel|"
    r"weiterstadt|ludwigshafen|springe|melsungen|ratingen|langenfeld|erkrath|"
    r"krefeld|mönchengladbach|moenchengladbach|solingen|remscheid|duisburg|"
    r"oberhausen|gelsenkirchen|hagen|paderborn|gütersloh|guetersloh|siegen|"
    r"ingolstadt|passau|bamberg|bayreuth|fürth|fuerth|aschaffenburg|heilbronn|"
    r"reutlingen|tübingen|tuebingen|esslingen|ludwigsburg|böblingen|boeblingen|"
    r"sindelfingen|konstanz|ravensburg|pforzheim|wolfsburg|hildesheim|celle|"
    r"lüneburg|lueneburg|bremerhaven|chemnitz|zwickau|dessau|cottbus|hennigsdorf|"
    r"oranienburg|norderstedt|wedel|neumünster|neumuenster|laupheim|tittmoning|"
    r"illertissen|walldorf|bensheim|offenburg|lörrach|loerrach|baden-?baden|"
    r"kaiserslautern|speyer|worms|wetzlar|fulda|dinslaken|moers|wesel|hilden|mettmann)\b",
    re.I,
)

GERMANY_COUNTRY_PATTERN = re.compile(
    r"\b(?:germany|deutschland|allemagne|alemania|dach|d-a-ch|deu|bundesweit|deutschlandweit|"
    r"norddeutschland|süddeutschland|ostdeutschland|westdeutschland|mitteldeutschland)\b",
    re.I,
)

US_DELAWARE_CITIES_PATTERN = re.compile(
    r"\b(?:wilmington|newark|dover|middletown|smyrna|milford|seaford|georgetown|lewes|rehoboth|delaware)\b",
    re.I,
)

FOREIGN_LOCATION_PATTERN = re.compile(
    r"(?:\b(?:united\s+states|u\.s\.a?\.|usa|united\s+kingdom|great\s+britain|england|scotland|wales|"
    r"london|cambridge|oxford|manchester|edinburgh|maidenhead|uxbridge|reading|hatfield|welwyn|macclesfield|"
    r"switzerland|schweiz|suisse|zurich|zürich|basel|geneva|genève|zug|lachen|allschwil|rotkreuz|baar|bern|lausanne|sisseln|kirchberg|schlieren|visp|kaiseraugst|"
    r"france|frankreich|paris|lyon|marseille|toulouse|lille|nice|strasbourg|courbevoie|rueil-malmaison|boulogne-billancourt|neuilly-sur-seine|"
    r"spain|spanien|madrid|barcelona|valencia|seville|bilbao|malaga|"
    r"italy|italien|milano|milan|rome|roma|bologna|turin|torino|naples|florence|parma|kalabrien|sizilien|sicily|calabria|"
    r"netherlands|niederlande|holland|amsterdam|rotterdam|utrecht|leiden|haarlem|eindhoven|hoofddorp|"
    r"belgium|belgien|brussels|bruxelles|antwerp|ghent|mechelen|wavre|beerse|"
    r"poland|polen|warsaw|warszawa|krakow|kraków|gdansk|wroclaw|poznan|lodz|"
    r"latvia|lettland|riga|rīga|lithuania|litauen|vilnius|estonia|estland|tallinn|"
    r"romania|rumänien|bucharest|bulgaria|bulgarien|sofia|slovakia|slowakei|bratislava|"
    r"croatia|kroatien|zagreb|slovenia|slowenien|ljubljana|serbia|serbien|belgrade|ukraine|kyiv|kiev|russia|moscow|belarus|moldova|cyprus|malta|luxembourg|luxemburg|iceland|"
    r"canada|toronto|montreal|vancouver|mississauga|ottawa|calgary|"
    r"india|bangalore|bengaluru|hyderabad|mumbai|kolkata|west\s+bengal|pune|chennai|gurugram|noida|new\s+delhi|ahmedabad|"
    r"china|shanghai|beijing|chengdu|sichuan|shenyang|liaoning|guangzhou|guangdong|shenzhen|nanjing|jiangsu|wuhan|hubei|hangzhou|zhejiang|jinan|shandong|suzhou|tianjin|chongqing|qingdao|dalian|changsha|hunan|zhengzhou|henan|xiamen|fuzhou|fujian|harbin|hefei|anhui|kunming|yunnan|xi'an|shaanxi|hong\s+kong|macau|"
    r"japan|tokyo|osaka|nagoya|kyoto|yokohama|fukuoka|sapporo|kobe|chiyoda|"
    r"singapore|australia|sydney|melbourne|brisbane|perth|adelaide|macquarie\s+park|new\s+south\s+wales|new\s+zealand|auckland|"
    r"brazil|brasil|sao\s+paulo|são\s+paulo|rio\s+de\s+janeiro|mexico|puerto\s+rico|costa\s+rica|panama|peru|lima|ecuador|uruguay|"
    r"ireland|irland|dublin|cork|galway|limerick|"
    r"sweden|schweden|stockholm|gothenburg|malmö|malmo|uppsala|södertälje|"
    r"denmark|dänemark|copenhagen|kopenhagen|hørsholm|ballerup|bagsværd|måløv|kalundborg|aarhus|"
    r"norway|norwegen|oslo|finland|finnland|helsinki|espoo|tampere|"
    r"austria|österreich|vienna|wien|graz|linz|salzburg|innsbruck|kundl|"
    r"czech|czechia|tschechien|prague|praha|hungary|ungarn|budapest|portugal|lisbon|porto|"
    r"israel|tel\s+aviv|korea|seoul|busan|taiwan|taipei|south\s+africa|johannesburg|cape\s+town|"
    r"argentina|buenos\s+aires|colombia|bogota|chile|santiago|turkey|türkei|istanbul|ankara|greece|griechenland|athens|"
    r"egypt|cairo|saudi\s+arabia|riyadh|united\s+arab\s+emirates|uae|dubai|abu\s+dhabi|qatar|kuwait|morocco|jordan|"
    r"indonesia|jakarta|philippines|manila|thailand|bangkok|vietnam|malaysia|kuala\s+lumpur|"
    r"texas|california|new\s+jersey|new\s+york|pennsylvania|massachusetts|illinois|florida|georgia|north\s+carolina|maryland|virginia|ohio|michigan|minnesota|arizona|washington|colorado|connecticut|indiana|tennessee|delaware|"
    r"mea|apac|latam|nordics|benelux|middle\s+east|latin\s+america|north\s+america)\b|"
    r",\s*(?:AL|AK|AZ|AR|CA|CO|CT|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|"
    r"MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC|"
    r"UK|GB|US|CH|AT|FR|IT|ES|NL|BE|PL|LV|LT|EE|RO|BG|CZ|SK|HU|HR|SI|RS|DK|SE|NO|FI|IE|PT|GR|TR|IL|AU|NZ|CA|BR|MX|IN|CN|JP|SG|KR|TW|HK|ZA|AE|SA|EG|ID|PH|TH|VN|MY|CO|AR|CL|PE)\b)",
    re.I,
)

GENERIC_LOCATION_PATTERN = re.compile(
    r"^(?:remote|home[\s-]?office|homeoffice|home[\s-]?based|field[\s-]?based|field|"
    r"virtual|hybrid|flexible|n/?a|unknown|unbekannt|multiple\s+locations?|"
    r"\d+\s+locations?|remote\s*[-–/]\s*(?:field|home|hybrid)?)$",
    re.I,
)

REMOTE_PATTERN = re.compile(
    r"\b(?:remote|home[\s-]?office|homeoffice|virtual|mobil(?:es)?\s+arbeiten|"
    r"deutschlandweit|bundesweit|nationwide|work\s+from\s+home|wfh)\b",
    re.I,
)

FIELD_PATTERN = re.compile(
    r"\b(?:field[\s-]?based|field\s+medical|field\s+force|gebiet|außendienst|"
    r"region\s+(?:nord|süd|ost|west|mitte|nord-?west|nord-?ost|süd-?west|süd-?ost)|"
    r"regional(?:e|er|es)?)\b",
    re.I,
)


def match_job_profile(title, level=None):
    """
    Checks whether a job title matches the target profile
    (MSL, Patient Advocacy, Medical Affairs, Public Affairs & Policy)
    while strictly excluding off-profile / junior / IT / production roles.
    Returns dict with category metadata, or None if rejected.
    """
    if not title:
        return None
    title_clean = re.sub(r"\s+", " ", str(title)).strip()
    if not title_clean:
        return None

    for neg in NEGATIVE_TITLE_PATTERNS:
        if neg.search(title_clean):
            return None

    if level:
        level_clean = str(level)
        for neg in NEGATIVE_LEVEL_PATTERNS:
            if neg.search(level_clean):
                return None

    for cat_key, cat_label, priority, patterns in ROLE_CATEGORIES:
        for pat in patterns:
            if pat.search(title_clean):
                return {
                    "category_key": cat_key,
                    "category": cat_label,
                    "category_priority": priority,
                }
    return None


US_FOREIGN_OVERRIDE_PATTERN = re.compile(
    r"(?:\b(?:united\s+states|u\.s\.a?\.|usa|canada|australia|united\s+kingdom|england|scotland|wales)\b|"
    r",\s*(?:AL|AK|AZ|AR|CA|CO|CT|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|"
    r"MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b)",
    re.I,
)

GERMANY_ISO_SUFFIX_PATTERN = re.compile(r"(?:,\s*DE(?:\s*,\s*\d{5}|\s*$|\s*\+|\b)|\bDE-\d{5}\b|^DE\s*[-–/,])")


def is_germany_location(location, title="", allow_generic=True):
    """
    Strictly validates that a job is located in Germany / DACH / Field Germany.
    Uses an allowlist-first policy: concrete non-German cities/countries (e.g. Latvia,
    Chengdu/Sichuan, Warsaw, Delaware US) are rejected even if not explicitly blacklisted.
    """
    loc_str = str(location or "").strip()
    title_str = str(title or "").strip()

    # Reject US Delaware cities like "Wilmington, DE" unless Germany is explicitly stated
    if loc_str and US_DELAWARE_CITIES_PATTERN.search(loc_str) and not GERMANY_COUNTRY_PATTERN.search(loc_str):
        return False

    # Reject US/UK/CA/AU city-name collisions (e.g. "Hamburg, NY", "Berlin, NH", "Hanover, MD")
    if loc_str and US_FOREIGN_OVERRIDE_PATTERN.search(loc_str) and not GERMANY_COUNTRY_PATTERN.search(loc_str):
        return bool(GERMANY_COUNTRY_PATTERN.search(title_str))

    # 1. Explicitly mentions Germany / German city / German region / DACH in location
    if loc_str and GERMANY_POSITIVE_PATTERN.search(loc_str):
        return True

    # 2. Explicit ", DE" country code (e.g. "Bruckmühl, DE") not matching foreign/Delaware
    if (
        loc_str
        and GERMANY_ISO_SUFFIX_PATTERN.search(loc_str)
        and not US_DELAWARE_CITIES_PATTERN.search(loc_str)
        and not FOREIGN_LOCATION_PATTERN.search(loc_str)
    ):
        return True

    # 3. Location clearly specifies a foreign country/region/city without Germany -> reject
    if loc_str and FOREIGN_LOCATION_PATTERN.search(loc_str):
        return bool(GERMANY_COUNTRY_PATTERN.search(title_str))

    # 4. Generic/empty location (e.g. "Remote", "Field based", "2 Locations")
    if not loc_str or GENERIC_LOCATION_PATTERN.match(loc_str):
        if FOREIGN_LOCATION_PATTERN.search(title_str) and not GERMANY_POSITIVE_PATTERN.search(title_str):
            return False
        if GERMANY_POSITIVE_PATTERN.search(title_str):
            return True
        return bool(allow_generic)

    # 5. Concrete unrecognized location (not Germany, not generic) -> reject unless title explicitly says Germany/DACH
    if GERMANY_COUNTRY_PATTERN.search(title_str) and not FOREIGN_LOCATION_PATTERN.search(title_str):
        return True
    return False


def detect_work_mode(location, title=""):
    """
    Detects Remote / Home-Office or Field / Regional work modes so
    remote-friendly postings can be badged and sorted to the top.
    Returns (label_or_None, sort_rank): 0=Remote, 1=Field/Regional, 2=Other.
    """
    combined = f"{location or ''} {title or ''}"
    if REMOTE_PATTERN.search(combined):
        return ("🏠 Remote / Home-Office", 0)
    if FIELD_PATTERN.search(combined):
        return ("🚗 Field / Regional", 1)
    return (None, 2)


def add_query_param(url, key, value):
    """Safely adds or replaces a single query parameter in a URL."""
    parts = urlsplit(url)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    params[key] = value
    new_query = urlencode(params)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))

# Harmonies company color scheme for premium HTML email design
COMPANY_COLORS = {
    # Original companies
    "MEDICE": "#00828A",
    "Sanofi": "#4f46e5",
    "AstraZeneca": "#8c1d40",
    "Pfizer": "#0066cc",
    "Chiesi": "#004b87",
    "Merck": "#1f005c",
    "Kade": "#003366",
    "Teva": "#0a2240",
    "Takeda": "#d6001c",
    "Novartis": "#ec1a3b",
    "J&J": "#d50000",
    "Aenova": "#009999",
    "B. Braun": "#007a87",
    "Berlin-Chemie": "#005fa9",
    "NextPharma": "#004b49",
    "Aristo": "#00529b",
    # Target companies (MSL & Patient Advocacy Priority)
    "Roche": "#006699",
    "MSD": "#00857c",
    "BMS": "#6b2c91",
    "AbbVie": "#002f6c",
    "Bayer": "#00bcff",
    "Boehringer Ingelheim": "#002d62",
    "Eli Lilly": "#d52b1e",
    "Amgen": "#1b4f72",
    "Gilead": "#c0392b",
    "Biogen": "#ea580c",
    "GSK": "#f36633",
    "Daiichi Sankyo": "#003399",
    "Novo Nordisk": "#003865",
    "Astellas": "#b22222",
    "UCB": "#2c3e50",
    "Vertex": "#4a148c",
    "CSL Behring": "#c0392b",
    "BioNTech": "#00a499",
    "Ipsen": "#004b87",
    "Servier": "#ff7f00",
    "Eisai": "#d81e05",
    "Alnylam": "#008080",
    "Incyte": "#005a9c",
    "Grünenthal": "#007833",
    "Sobi": "#e67e22",
    # Expanded Germany-wide Pharma & Rare Disease Biotech
    "Insmed": "#0f766e",
    "Sandoz": "#003da5",
    "LEO Pharma": "#0057b8",
    "Recordati": "#1d4ed8",
    "STADA": "#004f9f",
    "Santen": "#0284c7",
    "Mirum": "#0d9488",
    "BridgeBio": "#2563eb",
    "Ascendis Pharma": "#0369a1",
    "ALK-Abelló": "#1e3a8a",
    "Merz": "#003057",
    # Wave 2: Complete vfa, Rare Disease Biotech, Specialty Pharma & CSOs
    "Genmab": "#00829b",
    "Organon": "#d5006d",
    "BioMarin": "#00558c",
    "Regeneron": "#0066b2",
    "Idorsia": "#009688",
    "Octapharma": "#004c97",
    "Pharming": "#1e40af",
    "Theramex": "#7c3aed",
    "Rhythm Pharmaceuticals": "#0f766e",
    "Inizio Engage": "#6d28d9",
    "Pierre Fabre": "#0055a4",
    "argenx": "#1d4ed8",
    "BeOne": "#00338d",
    "Moderna": "#e11d48",
    "Jazz Pharmaceuticals": "#1e3a8a",
    "Galderma": "#334155",
    "Almirall": "#0284c7",
    "Ferring": "#0369a1",
    "Viatris": "#5b21b6",
    "PTC Therapeutics": "#047857",
    "Otsuka": "#005bac",
    "Mundipharma": "#0d9488",
    "IQVIA": "#00629b",
    "Amplity Health": "#4338ca"
}

# Premium Responsive HTML Email Template (Corporate Design Layout)
HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="de">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{% if is_weekly_digest %}Sonntags-Übersicht: Alle offenen passenden Stellen{% else %}Karriere-Ticker: Neue Stellenangebote{% endif %}</title>
    <style>
        body {
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
            background-color: #f8fafc;
            color: #1e293b;
            margin: 0;
            padding: 0;
            -webkit-font-smoothing: antialiased;
        }
        .container {
            max-width: 600px;
            margin: 20px auto;
            background-color: #ffffff;
            border-radius: 16px;
            overflow: hidden;
            box-shadow: 0 10px 15px -3px rgba(0, 0, 0, 0.05), 0 4px 6px -2px rgba(0, 0, 0, 0.02);
            border: 1px solid #e2e8f0;
        }
        .header {
            background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%);
            padding: 36px 24px;
            text-align: center;
            border-bottom: 4px solid {% if is_weekly_digest %}#0284c7{% else %}#EE9D26{% endif %};
        }
        .header h1 {
            color: #ffffff;
            margin: 0;
            font-size: 26px;
            font-weight: 800;
            letter-spacing: -0.025em;
        }
        .header p {
            color: #94a3b8;
            margin: 8px 0 0 0;
            font-size: 15px;
        }
        .badge {
            display: inline-block;
            background-color: {% if is_weekly_digest %}#0284c7{% else %}#EE9D26{% endif %};
            color: #ffffff;
            font-size: 13px;
            font-weight: 700;
            padding: 6px 14px;
            border-radius: 9999px;
            margin-top: 14px;
            box-shadow: 0 2px 4px rgba(0,0,0,0.1);
        }
        .content {
            padding: 28px 24px;
        }
        .intro {
            font-size: 16px;
            line-height: 1.6;
            color: #475569;
            margin-bottom: 24px;
        }
        .summary-box {
            background-color: #f0f9ff;
            border: 1px solid #bae6fd;
            border-radius: 12px;
            padding: 16px 18px;
            margin-bottom: 24px;
            font-size: 13px;
            line-height: 1.8;
            color: #0f172a;
        }
        .summary-title {
            font-weight: 700;
            font-size: 14px;
            margin: 0 0 8px 0;
            color: #0369a1;
        }
        .company-section {
            margin-top: 32px;
            margin-bottom: 16px;
        }
        .company-title {
            font-size: 18px;
            font-weight: 700;
            margin-bottom: 16px;
            padding-bottom: 8px;
            border-bottom: 2px solid #e2e8f0;
        }
        .job-card {
            background-color: #f8fafc;
            border: 1px solid #e2e8f0;
            border-radius: 10px;
            padding: 20px;
            margin-bottom: 16px;
            box-sizing: border-box;
        }
        .job-title {
            font-size: 18px;
            font-weight: 700;
            margin: 0 0 10px 0;
            line-height: 1.4;
        }
        .job-meta {
            margin-bottom: 16px;
            font-size: 13px;
            line-height: 1.7;
            color: #64748b;
        }
        .meta-tag {
            display: inline-block;
            background-color: #e2e8f0;
            color: #475569;
            padding: 3px 10px;
            border-radius: 6px;
            font-weight: 500;
            margin-right: 6px;
            margin-bottom: 6px;
        }
        .meta-date {
            background-color: #fee2e2;
            color: #ef4444;
            font-weight: 600;
        }
        .meta-new {
            background-color: #fef3c7;
            color: #b45309;
            font-weight: 700;
        }
        .meta-category {
            background-color: #dbeafe;
            color: #1e40af;
            font-weight: 600;
        }
        .meta-remote {
            background-color: #dcfce7;
            color: #166534;
            font-weight: 600;
        }
        .btn-wrapper {
            margin-top: 14px;
        }
        .btn {
            display: inline-block;
            color: #ffffff !important;
            text-decoration: none;
            padding: 10px 22px;
            border-radius: 8px;
            font-size: 14px;
            font-weight: 600;
            text-align: center;
            border: none;
            box-shadow: 0 2px 4px rgba(0,0,0,0.05);
        }
        .footer {
            background-color: #f1f5f9;
            padding: 28px 24px;
            text-align: center;
            font-size: 13px;
            color: #64748b;
            border-top: 1px solid #e2e8f0;
        }
        .footer a {
            color: #0f172a;
            text-decoration: underline;
            font-weight: 500;
        }
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            {% if is_weekly_digest %}
            <h1>Sonntags-Übersicht 📋</h1>
            <p>Alle offenen Stellen · MSL · Patient Advocacy · Medical &amp; Public Affairs (Deutschland)</p>
            <div class="badge">{{ total_jobs }} offene Stelle(n) bei {{ company_count }} Firmen</div>
            {% else %}
            <h1>Karriere-Ticker 🚀</h1>
            <p>MSL · Patient Advocacy · Medical &amp; Public Affairs (Deutschland)</p>
            <div class="badge">{{ total_jobs }} neue Stelle(n) gefunden</div>
            {% endif %}
        </div>
        <div class="content">
            <p class="intro">Hallo,</p>
            <p class="intro">
                {% if is_weekly_digest %}
                    {% if grouped_jobs %}
                    hier ist deine komplette Wochenübersicht (Stand: <strong>{{ report_date }}</strong>) mit allen aktuell offenen passenden Stellenangeboten bei unseren <strong>{{ monitored_companies }}</strong> überwachten Pharma- &amp; Biotech-Firmen:
                    {% else %}
                    aktuell wurden bei unseren <strong>{{ monitored_companies }}</strong> überwachten Firmen keine offenen Stellenangebote gefunden, die deinen Kriterien entsprechen.
                    {% endif %}
                {% else %}
                    {% if grouped_jobs %}
                    unser Job-Bot hat neue passende Stellenangebote in den letzten <strong>{{ days_window }} Tagen</strong> identifiziert:
                    {% else %}
                    es wurden in den letzten <strong>{{ days_window }} Tagen</strong> keine neuen Stellenangebote veröffentlicht, die deinen Kriterien entsprechen.
                    {% endif %}
                {% endif %}
            </p>

            {% if is_weekly_digest and grouped_jobs %}
            <div class="summary-box">
                <div class="summary-title">📊 Auf einen Blick</div>
                <div>
                    {% for cat_label, cat_count in category_counts %}
                    <span class="meta-tag meta-category">{{ cat_label }}: {{ cat_count }}</span>
                    {% endfor %}
                    {% if remote_count %}
                    <span class="meta-tag meta-remote">🏠 Remote / Home-Office: {{ remote_count }}</span>
                    {% endif %}
                    {% if field_count %}
                    <span class="meta-tag meta-remote">🚗 Field / Regional: {{ field_count }}</span>
                    {% endif %}
                    {% if recent_count %}
                    <span class="meta-tag meta-new">✨ Neu (letzte 7 Tage): {{ recent_count }}</span>
                    {% endif %}
                </div>
            </div>
            {% endif %}
            
            {% for company, jobs in grouped_jobs.items() %}
            {% if jobs %}
            <div class="company-section">
                <h2 class="company-title" style="color: {{ company_colors.get(company, '#0f172a') }}; border-bottom-color: {{ company_colors.get(company, '#0f172a') }}33;">🏢 {{ company }} ({{ jobs|length }})</h2>
                {% for job in jobs %}
                <div class="job-card" style="border-left: 4px solid {{ company_colors.get(company, '#0f172a') }};">
                    <h3 class="job-title" style="color: {{ company_colors.get(company, '#0f172a') }};">{{ job.title }}</h3>
                    <div class="job-meta">
                        {% if is_weekly_digest and job.is_recent %}
                        <span class="meta-tag meta-new">✨ Neu</span>
                        {% endif %}
                        {% if job.category %}
                        <span class="meta-tag meta-category">{{ job.category }}</span>
                        {% endif %}
                        {% if job.work_mode %}
                        <span class="meta-tag meta-remote">{{ job.work_mode }}</span>
                        {% endif %}
                        <span class="meta-tag">📍 {{ job.location }}</span>
                        {% if job.level and job.level != company %}
                        <span class="meta-tag">💼 {{ job.level }}</span>
                        {% endif %}
                        {% if is_weekly_digest %}
                        <span class="meta-tag">📅 Veröffentlicht: {{ job.start_date or 'Unbekannt' }}</span>
                        {% else %}
                        <span class="meta-tag meta-date">📅 Veröffentlicht: {{ job.start_date or 'Unbekannt' }}</span>
                        {% endif %}
                    </div>
                    <div class="btn-wrapper">
                        <a href="{{ job.url }}" class="btn" style="background-color: {{ company_colors.get(company, '#0f172a') }};" target="_blank">Stellenanzeige ansehen &rarr;</a>
                    </div>
                </div>
                {% endfor %}
            </div>
            {% endif %}
            {% endfor %}
            
            <p class="intro" style="margin-top: 32px; margin-bottom: 0;">
                Viel Erfolg bei der Jobsuche!<br>
                <em>Dein Karriere-Job-Bot</em>
            </p>
        </div>
        <div class="footer">
            <p>Diese E-Mail wurde automatisch von deinem persönlichen Job-Bot erstellt.</p>
        </div>
    </div>
</body>
</html>
"""

# --- DATE PARSING UTILITY ---

def parse_date(date_str):
    """
    Robust date parser supporting German, English, ISO, UNIX Timestamp, and relative formats.
    Returns a date object, or None if parsing fails.
    """
    if not date_str:
        return None
    
    if isinstance(date_str, (int, float)):
        try:
            # Handle millisecond timestamps (e.g. from AstraZeneca/Eightfold)
            if date_str > 1e11:
                date_str = date_str / 1000.0
            return datetime.fromtimestamp(date_str).date()
        except Exception:
            return None

    date_str = str(date_str).strip()
    
    if date_str.isdigit():
        try:
            val = int(date_str)
            # Handle millisecond timestamps
            if val > 1e11:
                val = val / 1000.0
            return datetime.fromtimestamp(val).date()
        except Exception:
            pass

    # 1. ISO format (YYYY-MM-DD or YYYY-M-D)
    iso_match = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", date_str)
    if iso_match:
        try:
            return date(int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3)))
        except ValueError:
            pass

    # 2. German format (DD.MM.YYYY or DD.MM.YY)
    de_match = re.search(r"\b(\d{1,2})\.(\d{1,2})\.(\d{2,4})\b", date_str)
    if de_match:
        day, month, year = int(de_match.group(1)), int(de_match.group(2)), int(de_match.group(3))
        if year < 100:
            year += 2000
        try:
            return date(year, month, day)
        except ValueError:
            pass

    # 2b. US Slash format (M/D/YY or MM/DD/YYYY)
    slash_match = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b", date_str)
    if slash_match:
        month, day, year = int(slash_match.group(1)), int(slash_match.group(2)), int(slash_match.group(3))
        if year < 100:
            year += 2000
        try:
            return date(year, month, day)
        except ValueError:
            pass

    # 3. German/English month names: e.g. "Mai 21, 2026" or "26. Mai 2026" or "May 21, 2026" or "Mon Sep 07 00:00:00 UTC 2026"
    months_map = {
        "jan": 1, "feb": 2, "mär": 3, "mar": 3, "apr": 4, "mai": 5, "may": 5,
        "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9, "okt": 10, "oct": 10, "nov": 11, "dez": 12, "dec": 12
    }
    
    clean_text = date_str.lower()
    for word in ["gepostet am", "posted on", "veröffentlicht am", "published on", "am", "posted"]:
        clean_text = clean_text.replace(word, " ")
    clean_text = clean_text.replace(",", " ")  # Remove commas for easier word/regex boundaries
    clean_text = re.sub(r"\s+", " ", clean_text).strip()

    # Clean double dots e.g. "sep.. 02"
    clean_no_dots = re.sub(r"\.+", " ", clean_text)
    clean_no_dots = re.sub(r"\s+", " ", clean_no_dots).strip()
    
    m1 = re.search(r"(\d{1,2})\s+([a-zäöüß]+)\s+(\d{4})", clean_no_dots)
    if m1:
        day = int(m1.group(1))
        month_name = m1.group(2)
        year = int(m1.group(3))
        month = months_map.get(month_name) or months_map.get(month_name[:3])
        if month:
            try:
                return date(year, month, day)
            except ValueError:
                pass
                
    m2 = re.search(r"([a-zäöüß]+)\s+(\d{1,2})\s+(\d{4})", clean_no_dots)
    if m2:
        month_name = m2.group(1)
        day = int(m2.group(2))
        year = int(m2.group(3))
        month = months_map.get(month_name) or months_map.get(month_name[:3])
        if month:
            try:
                return date(year, month, day)
            except ValueError:
                pass

    # Format like "Mon Sep 07 00:00:00 UTC 2026"
    m3 = re.search(r"\b([a-zäöüß]{3,4})\s+(\d{1,2})\b.*?\b(\d{4})\b", clean_no_dots)
    if m3:
        month_name = m3.group(1)
        day = int(m3.group(2))
        year = int(m3.group(3))
        month = months_map.get(month_name) or months_map.get(month_name[:3])
        if month:
            try:
                return date(year, month, day)
            except ValueError:
                pass

    # 4. Relative dates (German/English)
    if "heute" in clean_text or "today" in clean_text or "just posted" in clean_text or "gerade eben" in clean_text:
        return date.today()
    if "gestern" in clean_text or "yesterday" in clean_text:
        return date.today() - timedelta(days=1)
        
    days_match = re.search(r'(?:vor\s+)?(\d+)\+?\s*(?:tag|day)', clean_text)
    if days_match:
        days = int(days_match.group(1))
        return date.today() - timedelta(days=days)
        
    weeks_match = re.search(r'(?:vor\s+)?(\d+)\s*(?:woche|week)', clean_text)
    if weeks_match:
        weeks = int(weeks_match.group(1))
        return date.today() - timedelta(weeks=weeks)
        
    hours_match = re.search(r'(?:vor\s+)?(\d+)\s*(?:stunde|hour)', clean_text)
    if hours_match:
        return date.today()

    return None

# --- SCRAPER CLASS HIERARCHY ---

class BaseScraper:
    def __init__(self, company_name, base_url):
        self.company_name = company_name
        self.base_url = base_url
        self.max_detail_requests = 25  # Applied only after title pre-filtering

    def fetch_jobs(self, session):
        raise NotImplementedError("Each scraper must implement fetch_jobs")

    def _pre_matches_profile(self, title, location="", level=None, allow_generic=True):
        """
        Fast pre-filter before expensive detail page requests.
        When ENABLE_ROLE_FILTER is active, only matching Germany/DACH roles trigger detail fetches.
        """
        if not title:
            return False
        if not is_germany_location(location, title, allow_generic=allow_generic):
            return False
        if ENABLE_ROLE_FILTER:
            return match_job_profile(title, level) is not None
        return True

    def _fetch_page_and_match(self, session, url, regex, group_index=1, use_raw_html=False, headers=None):
        """
        Helper method to fetch a URL and match a regex on either raw HTML or soup text.
        Reduces code duplication across custom scrapers.
        """
        try:
            r = session.get(url, headers=headers, timeout=10)
            if r.status_code == 200:
                if use_raw_html:
                    match = re.search(regex, r.text)
                else:
                    soup = BeautifulSoup(r.text, "html.parser")
                    text = soup.get_text(" ", strip=True)
                    match = re.search(regex, text)
                if match:
                    return match.group(group_index)
        except Exception as e:
            print(f"  [{self.company_name}] Failed to fetch detail page or match regex for {url}: {e}")
        return None

class SuccessFactorsScraper(BaseScraper):
    def __init__(self, company_name, domain, search_path, payload_filters=None, locale=None, location=None, search_keywords=None):
        super().__init__(company_name, f"https://{domain}{search_path}")
        self.domain = domain
        self.search_path = search_path
        # Strip invalid "locationsearch" key from facetFilters (belongs in location param)
        cleaned_filters = {}
        for k, v in (payload_filters or {}).items():
            if k == "locationsearch":
                continue
            cleaned_filters[k] = v if isinstance(v, list) else [v]
        self.payload_filters = cleaned_filters
        self.locale = locale
        self.location = location
        self.search_keywords = search_keywords if search_keywords is not None else PROFILE_SEARCH_QUERIES

    def fetch_jobs(self, session):
        search_url = self.base_url
        print(f"[{self.company_name}] Scraping SuccessFactors via {search_url}...")
        
        locale = self.locale or ("de_DE" if any(k in (self.search_path + self.domain).lower() for k in ["de", "bbraun", "medice", "nextpharma"]) else "en_US")
        
        location_val = self.location
        if not location_val and "locationsearch=" in self.search_path:
            m_loc = re.search(r"locationsearch=([^&]+)", self.search_path)
            if m_loc:
                location_val = m_loc.group(1)
        location_val = location_val or ""

        keywords_to_query = list(self.search_keywords) if (ENABLE_ROLE_FILTER and self.search_keywords) else [""]

        # Try API first
        try:
            r = session.get(search_url, timeout=15)
            r.raise_for_status()
            
            csrf_match = re.search(r'var CSRFToken\s*=\s*"([^"]+)";', r.text)
            if csrf_match:
                csrf_token = csrf_match.group(1)
                api_url = f"https://{self.domain}/services/recruiting/v1/jobs"
                api_headers = {
                    "Accept": "application/json, text/plain, */*",
                    "Content-Type": "application/json",
                    "X-CSRF-Token": csrf_token,
                    "Referer": search_url,
                    "Origin": f"https://{self.domain}"
                }
                
                jobs = []
                seen_ids = set()
                api_worked = False
                for kw in keywords_to_query:
                    payload = {
                        "locale": locale,
                        "pageNumber": 0,
                        "sortBy": "",
                        "keywords": kw,
                        "location": location_val,
                        "facetFilters": self.payload_filters,
                        "brand": "",
                        "skills": [],
                        "categoryId": 0
                    }
                    resp = session.post(api_url, headers=api_headers, json=payload, timeout=15)
                    if resp.status_code != 200:
                        continue
                    api_worked = True
                    data = resp.json()
                    raw_results = data.get("jobSearchResult", [])
                    for item in raw_results:
                        res = item.get("response", {})
                        title = res.get("unifiedStandardTitle") or res.get("title")
                        url_title = res.get("urlTitle") or "job"
                        job_id = res.get("id")
                        if not (title and job_id) or job_id in seen_ids:
                            continue
                        seen_ids.add(job_id)
                        location = res.get("jobLocationShort")
                        if isinstance(location, list):
                            location = ", ".join(location)
                        country_val = res.get("country")
                        if isinstance(country_val, list):
                            country_val = ", ".join(str(c) for c in country_val if c)
                        if country_val and country_val not in (location or ""):
                            location = f"{location}, {country_val}" if location else str(country_val)
                        location = (location or "").strip()
                        if not location and self.payload_filters.get("cust_country") == ["Deutschland"]:
                            location = "Deutschland"
                        start_date = res.get("unifiedStandardStart")
                        job_url = f"https://{self.domain}/job/{url_title}/{job_id}-{locale}"
                        
                        level_info = None
                        if "jobLevel" in res:
                            levels = res["jobLevel"]
                            level_info = ", ".join(levels) if isinstance(levels, list) else str(levels)
                            
                        jobs.append({
                            "title": title,
                            "url": job_url,
                            "location": location,
                            "start_date": start_date,
                            "level": level_info
                        })
                if api_worked:
                    print(f"  [API] Found {len(jobs)} candidate jobs across {len(keywords_to_query)} queries")
                    return jobs
        except Exception as e:
            print(f"  API failed: {e}. Trying HTML fallback...")

        # HTML Fallback across targeted search queries
        try:
            jobs = []
            seen = set()
            detail_fetches = 0

            for kw in keywords_to_query:
                kw_url = add_query_param(search_url, "q", kw) if kw else search_url
                try:
                    r = session.get(kw_url, timeout=15)
                    if r.status_code != 200:
                        continue
                except Exception:
                    continue

                soup = BeautifulSoup(r.text, "html.parser")
                
                # Check for standard SuccessFactors data table (tr.data-row)
                rows = soup.find_all("tr", class_="data-row")
                if rows:
                    for row in rows:
                        a = row.find("a", class_="jobTitle-link") or row.find("a")
                        if not a:
                            continue
                        href = a.get("href")
                        url = f"https://{self.domain}{href}" if href.startswith("/") else href
                        if url in seen:
                            continue
                        title = a.get_text(strip=True)
                        if not title or len(title) < 3:
                            continue
                        seen.add(url)
                        date_span = row.find(class_="jobDate") or row.find("td", class_="colDate")
                        start_date = date_span.get_text(strip=True) if date_span else None
                        loc_span = row.find(class_="jobLocation") or row.find("td", class_="colLocation")
                        loc = loc_span.get_text(strip=True) if loc_span else "Deutschland"
                        jobs.append({
                            "title": title,
                            "url": url,
                            "location": loc,
                            "start_date": start_date,
                            "level": self.company_name
                        })
                    continue

                # Fallback to /job/ links and cards/tiles
                job_links = soup.find_all("a", href=re.compile(r"/job/"))
                for link in job_links:
                    href = link.get("href")
                    url = f"https://{self.domain}{href}" if href.startswith("/") else href
                    if url in seen:
                        continue
                    title = link.get_text(strip=True)
                    if not title:
                        title = link.parent.get_text(strip=True)
                    if not title or len(title) < 3:
                        continue
                    seen.add(url)
                    
                    parent_card = None
                    for anc in link.parents:
                        anc_cls = " ".join(anc.get("class") or [])
                        if anc_cls and re.search(r"\b(?:sub-section|job-row|job-tile-cell|job-tile|jobCard|data-row)\b", anc_cls, re.I):
                            parent_card = anc
                            break
                    if not parent_card:
                        parent_card = link.find_parent(["tr", "article", "li"]) or link.parent.parent
                    card_text = parent_card.get_text(" | ", strip=True) if parent_card else ""

                    loc = ""
                    m_loc = re.search(
                        r"(?:Office\s+)?(?:Location|Standort|Lieu|Ubicaci[oó]n|Sede)\s*(?:\|\s*)?([^|\n\r]+)",
                        card_text,
                        re.I,
                    )
                    if m_loc:
                        loc = m_loc.group(1).strip()
                    else:
                        loc_el = parent_card.find(class_=re.compile(r"location|colLocation", re.I)) if parent_card else None
                        if loc_el:
                            loc = loc_el.get_text(" ", strip=True)
                    if not loc:
                        # Infer city from SuccessFactors URL slug (/job/City-Title/ID/) when card lacks location text
                        m_slug = re.search(r"/job/([^/]+)/", url)
                        if m_slug:
                            slug_city = unquote(m_slug.group(1)).split("-")[0].strip()
                            if slug_city and len(slug_city) >= 3:
                                loc = slug_city

                    # Pre-filter BEFORE fetching detail page for date!
                    allow_gen = bool(self.payload_filters.get("cust_country") == ["Deutschland"])
                    if not self._pre_matches_profile(title, loc, allow_generic=allow_gen):
                        continue

                    date_match = re.search(r"\b(\d{2}\.\d{2}\.\d{2,4})\b", card_text)
                    start_date = date_match.group(1) if date_match else None
                    if not start_date and detail_fetches < self.max_detail_requests:
                        start_date = self._fetch_page_and_match(
                            session, url, r'(?:"datePosted"\s*:\s*"|<meta[^>]+itemprop=[\'"]datePosted[\'"][^>]+content=[\'"])([^\'">]+)', group_index=1, use_raw_html=True
                        )
                        detail_fetches += 1

                    jobs.append({
                        "title": title,
                        "url": url,
                        "location": loc,
                        "start_date": start_date,
                        "level": self.company_name
                    })
            print(f"  [HTML] Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  HTML fallback failed: {e}")
            return []

class TalentBrewScraper(BaseScraper):
    def __init__(self, company_name, domain, search_path, active_facet_id, facet_type, facet_count, display):
        super().__init__(company_name, f"https://{domain}{search_path}")
        self.domain = domain
        self.search_path = search_path
        self.active_facet_id = active_facet_id
        self.facet_type = facet_type
        self.facet_count = facet_count
        self.display = display

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping TalentBrew via {self.base_url}...")
        
        try:
            r = session.get(self.base_url, timeout=15)
            r.raise_for_status()
        except Exception as e:
            print(f"  Error fetching landing page: {e}")
            return []
            
        soup = BeautifulSoup(r.text, "html.parser")
        results_elem = soup.find(id="search-results")
        results_data = results_elem.attrs if results_elem else {}
        
        filter_elem = soup.find(id="search-filters")
        filter_data = filter_elem.attrs if filter_elem else {}
        
        de_checkbox = soup.find("input", class_="filter-checkbox", attrs={"data-display": self.display})
        active_facet_id = self.active_facet_id
        facet_type = self.facet_type
        facet_count = self.facet_count
        facet_field_name = ""
        if de_checkbox:
            active_facet_id = de_checkbox.get("data-id", self.active_facet_id)
            facet_type = de_checkbox.get("data-facet-type", self.facet_type)
            facet_count = de_checkbox.get("data-count", self.facet_count)
            facet_field_name = de_checkbox.get("data-field-name", "")

        ajax_url = f"https://{self.domain}/search-jobs/results"
        keywords_to_query = list(PROFILE_SEARCH_QUERIES) if ENABLE_ROLE_FILTER else [""]
        
        jobs = []
        seen_urls = set()
        detail_fetches = 0
        
        for kw in keywords_to_query:
            page = 1
            while page <= 3:
                params = {
                    "ActiveFacetID": active_facet_id,
                    "CurrentPage": str(page),
                    "RecordsPerPage": results_data.get("data-records-per-page", "15"),
                    "TotalPages": results_data.get("data-total-pages", "0"),
                    "TotalResults": results_data.get("data-total-results", "0"),
                    "Distance": results_data.get("data-distance", "50"),
                    "Keywords": kw,
                    "Location": results_data.get("data-location", ""),
                    "LocationPath": results_data.get("data-location-path", ""),
                    "LocationType": results_data.get("data-location-type", ""),
                    "Latitude": results_data.get("data-latitude", ""),
                    "Longitude": results_data.get("data-longitude", ""),
                    "ShowRadius": results_data.get("data-show-radius", "False"),
                    "IsPagination": "True" if page > 1 else "False",
                    "CustomFacetName": results_data.get("data-custom-facet-name", ""),
                    "FacetTerm": results_data.get("data-facet-term", ""),
                    "FacetType": results_data.get("data-facet-type", "0"),
                    "SearchResultsModuleName": results_data.get("data-search-results-module-name", "Search Results"),
                    "SearchFiltersModuleName": filter_data.get("data-search-filters-module-name", "Search Filters"),
                    "SortCriteria": "1",
                    "SortDirection": "0",
                    "SearchType": results_data.get("data-search-type", "5"),
                    "ResultsType": results_data.get("data-results-type", "0"),
                    "OrganizationIds": results_data.get("data-organization-ids", ""),
                    
                    "FacetFilters[0].ID": active_facet_id,
                    "FacetFilters[0].FacetType": facet_type,
                    "FacetFilters[0].Count": facet_count,
                    "FacetFilters[0].Display": self.display,
                    "FacetFilters[0].IsApplied": "true",
                    "FacetFilters[0].FieldName": facet_field_name
                }
                
                try:
                    r2 = session.get(ajax_url, params=params, headers={"Referer": self.base_url, "X-Requested-With": "XMLHttpRequest"}, timeout=15)
                    r2.raise_for_status()
                    data = r2.json()
                except Exception as e:
                    print(f"  Error fetching kw='{kw}' page {page}: {e}")
                    break
                    
                if not data.get("hasJobs", False):
                    break
                    
                soup2 = BeautifulSoup(data.get("results", ""), "html.parser")
                job_links = soup2.find_all("a", href=re.compile(r"/stellenbeschreibung/|/job-details/|/job/"))
                if not job_links:
                    break
                    
                page_jobs_processed = 0
                for a in job_links:
                    href = a["href"]
                    url = f"https://{self.domain}{href}" if href.startswith("/") else href
                    if url in seen_urls:
                        continue
                    seen_urls.add(url)
                    page_jobs_processed += 1
                    
                    title_tag = a.find(["h2", "h3"]) or a
                    title = title_tag.get_text(strip=True)
                    
                    location = self.display
                    loc_tag = a.find(class_=re.compile("job-location|location", re.I))
                    if loc_tag:
                        location = re.sub(r"^(?:Standort|Location)\s*:\s*", "", loc_tag.get_text(strip=True), flags=re.I).strip()
                        
                    category = self.company_name
                    cat_tag = a.find(class_=re.compile("job-category|category", re.I))
                    if cat_tag:
                        category = re.sub(r"^(?:Kategorie|Category)\s*:\s*", "", cat_tag.get_text(strip=True), flags=re.I).strip()

                    # Pre-filter BEFORE fetching individual job detail pages!
                    if not self._pre_matches_profile(title, location, category):
                        continue
                        
                    date_text = None
                    if detail_fetches < self.max_detail_requests:
                        try:
                            rj = session.get(url, timeout=10)
                            detail_fetches += 1
                            if rj.status_code == 200:
                                soup_j = BeautifulSoup(rj.text, "html.parser")
                                date_tag = soup_j.find(class_=re.compile("job-date|date-posted|posted-date", re.I))
                                if date_tag:
                                    date_text = date_tag.get_text(strip=True)
                                else:
                                    m_date = re.search(r'"datePosted"\s*:\s*"([^"]+)"', rj.text)
                                    if m_date:
                                        date_text = m_date.group(1)
                        except Exception:
                            pass
                        
                    jobs.append({
                        "title": title,
                        "url": url,
                        "location": location,
                        "start_date": date_text,
                        "level": category
                    })
                    
                if page_jobs_processed == 0:
                    break
                page += 1
            
        print(f"  Found {len(jobs)} candidate jobs")
        return jobs

class AstraZenecaScraper(BaseScraper):
    def __init__(self):
        super().__init__("AstraZeneca", "https://astrazeneca.eightfold.ai/api/pcsx/search?domain=astrazeneca.com&location=Germany")

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping AstraZeneca Eightfold PCSX API...")
        queries = ("Medical Science Liaison", "MSL", "Patient", "Medical Affairs", "Policy") if ENABLE_ROLE_FILTER else ("",)
        jobs = []
        seen_ids = set()
        try:
            for q in queries:
                start = 0
                fetched_for_q = 0
                while fetched_for_q < 40:
                    api_url = f"{self.base_url}&start={start}"
                    if q:
                        api_url += f"&query={quote_plus(q)}"
                    r = session.get(api_url, timeout=15)
                    r.raise_for_status()
                    data = r.json()
                    positions = data.get("data", {}).get("positions", [])
                    if not positions:
                        break
                    for item in positions:
                        title = item.get("name")
                        job_id = item.get("id")
                        if not (title and job_id) or job_id in seen_ids:
                            continue
                        seen_ids.add(job_id)
                        pos_url = item.get("positionUrl")
                        url = f"https://astrazeneca.eightfold.ai{pos_url}" if pos_url else f"https://astrazeneca.eightfold.ai/careers/job/{job_id}"
                        locations = item.get("locations", [])
                        location = ", ".join(locations) if locations else "Deutschland"
                        pub_timestamp = item.get("postedTs") or item.get("creationTs")
                        jobs.append({
                            "title": title,
                            "url": url,
                            "location": location,
                            "start_date": pub_timestamp,
                            "level": item.get("department")
                        })
                    count = data.get("data", {}).get("count", 0)
                    start += len(positions)
                    fetched_for_q += len(positions)
                    if start >= count:
                        break
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  AstraZeneca scraping failed: {e}")
            return []

class WorkdayScraper(BaseScraper):
    _last_request_ts = 0.0
    _min_interval = float(os.environ.get("WORKDAY_MIN_INTERVAL", 2.0))

    def __init__(self, company_name, host, tenant, site, search_text="Germany", applied_facets=None, limit=20, url_prefix=None):
        self.host = host
        self.tenant = tenant
        self.site = site
        self.search_text = search_text
        self.applied_facets = applied_facets or {}
        self.limit = limit
        self.url_prefix = url_prefix or f"https://{host}/{site}"
        super().__init__(company_name, f"https://{host}/wday/cxs/{tenant}/{site}/jobs")

    @classmethod
    def _pace_workday(cls):
        now = time.monotonic()
        wait = cls._min_interval - (now - cls._last_request_ts)
        if wait > 0:
            time.sleep(wait)
        cls._last_request_ts = time.monotonic()

    def _discover_germany_facet(self, facets):
        """Recursively inspects Workday facets to find a Germany country facet."""
        for f in facets or []:
            fp = f.get("facetParameter")
            for v in f.get("values", []):
                if isinstance(v, dict) and "values" in v:
                    sub_fp = v.get("facetParameter") or fp
                    for sv in v.get("values", []):
                        desc = (sv.get("descriptor") or "").lower()
                        if desc in ("germany", "deutschland") or "germany" == desc:
                            if sub_fp and sv.get("id"):
                                return {sub_fp: [sv["id"]]}
                elif isinstance(v, dict):
                    desc = (v.get("descriptor") or "").lower()
                    if desc in ("germany", "deutschland"):
                        if fp and v.get("id"):
                            return {fp: [v["id"]]}
        return None

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping Workday CXS API...")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json"
        }

        jobs = []
        seen_paths = set()
        detail_fetches = 0
        active_facets = dict(self.applied_facets)

        def query_workday(search_text, facets, offset=0):
            WorkdayScraper._pace_workday()  # Global polite pacing to minimize Workday 429 throttling
            payload = {
                "limit": self.limit,
                "offset": offset,
                "searchText": search_text,
                "appliedFacets": facets
            }
            r = session.post(self.base_url, json=payload, headers=headers, timeout=15)
            r.raise_for_status()
            return r.json()

        def process_postings(raw_postings, trusted_germany=True):
            nonlocal detail_fetches
            for posting in raw_postings:
                title = posting.get("title")
                path = posting.get("externalPath")
                if not (title and path) or path in seen_paths:
                    continue
                seen_paths.add(path)
                posted_date = posting.get("postedOn")
                location = posting.get("locationsText") or ("Deutschland" if trusted_germany else "")

                # Pre-filter BEFORE fetching detail page for missing date
                if not self._pre_matches_profile(title, location, allow_generic=trusted_germany):
                    continue

                if not posted_date and detail_fetches < self.max_detail_requests:
                    try:
                        time.sleep(0.3)
                        det_url = f"https://{self.host}/wday/cxs/{self.tenant}/{self.site}{path}"
                        r_det = session.get(det_url, headers={"Accept": "application/json"}, timeout=10)
                        detail_fetches += 1
                        if r_det.status_code == 200:
                            d_info = r_det.json().get("jobPostingInfo", {})
                            posted_date = d_info.get("postedOn") or d_info.get("startDate")
                    except Exception:
                        pass
                job_url = f"{self.url_prefix}{path}"
                jobs.append({
                    "title": title,
                    "url": job_url,
                    "location": location,
                    "start_date": posted_date,
                    "level": self.company_name
                })

        try:
            # First request: if no facet configured, probe with search_text ("Germany") to discover Germany country facet.
            # Only process unfiltered probe postings if NO country facet exists on this Workday tenant.
            if not active_facets:
                first_data = query_workday(self.search_text, {}, offset=0)
                discovered = self._discover_germany_facet(first_data.get("facets"))
                if discovered:
                    active_facets = discovered
                else:
                    process_postings(first_data.get("jobPostings", []), trusted_germany=False)
                    if first_data.get("total", 0) <= self.limit:
                        print(f"  Found {len(jobs)} candidate jobs")
                        return jobs

            if active_facets:
                # Germany facet is active: first check total Germany jobs (many pharma DE portals have <60 total jobs!)
                base_data = query_workday("", active_facets, offset=0)
                total_de = base_data.get("total", 0)
                process_postings(base_data.get("jobPostings", []), trusted_germany=True)
                if total_de <= 60:
                    # Paginate all Germany jobs directly (catches 100% of German & English titles)
                    offset = self.limit
                    while offset < total_de:
                        page_data = query_workday("", active_facets, offset=offset)
                        postings = page_data.get("jobPostings", [])
                        if not postings:
                            break
                        process_postings(postings, trusted_germany=True)
                        offset += self.limit
                else:
                    # Large Germany portal (>60 jobs): run targeted profile keyword queries within Germany
                    for kw in ("Medical", "MSL", "Patient", "Affairs"):
                        kw_data = query_workday(kw, active_facets, offset=0)
                        process_postings(kw_data.get("jobPostings", []), trusted_germany=True)
                        if kw_data.get("total", 0) > self.limit:
                            kw_data2 = query_workday(kw, active_facets, offset=self.limit)
                            process_postings(kw_data2.get("jobPostings", []), trusted_germany=True)
            else:
                # No country facet discovered & >20 matches: run targeted Germany + keyword queries (strict location check)
                search_terms = (
                    ("Medical Germany", "MSL Germany", "Patient Germany", "Affairs Germany")
                    if ENABLE_ROLE_FILTER
                    else ()
                )
                for term in search_terms:
                    data = query_workday(term, {}, offset=0)
                    process_postings(data.get("jobPostings", []), trusted_germany=False)

            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  {self.company_name} Workday API failed: {e}")
            return jobs

class PfizerScraper(WorkdayScraper):
    def __init__(self):
        super().__init__(
            "Pfizer", 
            "pfizer.wd1.myworkdayjobs.com", 
            "pfizer", 
            "PfizerCareers", 
            search_text="", 
            applied_facets={"Location_Country": ["dcc5b7608d8644b3a93716604e78e995"]},
            url_prefix="https://pfizer.wd1.myworkdayjobs.com/pfizer/PfizerCareers"
        )

class PhenomScraper(BaseScraper):
    def __init__(self, company_name, search_url, job_base_url, max_offsets=(0, 10, 20)):
        super().__init__(company_name, search_url)
        self.job_base_url = job_base_url.rstrip("/")
        self.max_offsets = max_offsets

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping Phenom DDO state...")
        jobs = []
        seen = set()

        # Always enforce Phenom's server-side country filter (qcountry=Germany)
        country_base = add_query_param(self.base_url, "qcountry", "Germany")
        # Remove any stale keywords=Germany from base URL so we can query cleanly
        parts = urlsplit(country_base)
        clean_params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "keywords"]
        country_base = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(clean_params), parts.fragment))

        # Run targeted role keyword queries within Germany (+ empty query so <=30 DE jobs are covered 100%)
        if ENABLE_ROLE_FILTER:
            query_urls = [country_base] + [
                add_query_param(country_base, "keywords", kw)
                for kw in ("Medical", "MSL", "Patient", "Affairs")
            ]
        else:
            query_urls = [country_base]

        for q_url in query_urls:
            for offset in self.max_offsets:
                url = add_query_param(q_url, "from", str(offset))
                try:
                    r = session.get(url, timeout=15)
                    r.raise_for_status()
                    m = re.search(r'phApp\.ddo\s*=\s*(\{.*?\});', r.text)
                    if not m:
                        break
                    ddo = json.loads(m.group(1))
                    raw_jobs = ddo.get('eagerLoadRefineSearch', {}).get('data', {}).get('jobs', [])
                    if not raw_jobs:
                        break
                    for j in raw_jobs:
                        title = j.get("title")
                        job_seq = j.get("jobSeqNo")
                        country = (j.get("country") or "").strip()
                        multi_locs = j.get("multi_location") or []
                        if isinstance(multi_locs, str):
                            multi_locs = [multi_locs]
                        location = j.get("location") or j.get("city") or ""
                        posted_date = j.get("postedDate")

                        # Strictly validate country when Phenom provides it (never accept e.g. country="Latvia")
                        is_germany = False
                        if country:
                            if country.lower() in ("germany", "deutschland", "de"):
                                is_germany = True
                            elif any(GERMANY_COUNTRY_PATTERN.search(str(ml)) for ml in multi_locs):
                                is_germany = True
                                de_loc = next((str(ml) for ml in multi_locs if GERMANY_COUNTRY_PATTERN.search(str(ml))), None)
                                if de_loc:
                                    location = de_loc
                        else:
                            is_germany = is_germany_location(location, title or "", allow_generic=False)

                        if not location and is_germany:
                            location = "Deutschland"

                        if is_germany and title and job_seq:
                            if job_seq in seen:
                                continue
                            seen.add(job_seq)
                            url_title = re.sub(r'[^a-zA-Z0-9-]', '-', title.lower())
                            url_title = re.sub(r'-+', '-', url_title).strip('-')
                            job_url = f"{self.job_base_url}/{job_seq}/{url_title}"
                            jobs.append({
                                "title": title,
                                "url": job_url,
                                "location": location,
                                "start_date": posted_date,
                                "level": j.get("category") or self.company_name
                            })
                    if len(raw_jobs) < 10:
                        break
                except Exception as e:
                    print(f"  [{self.company_name}] Phenom offset {offset} failed: {e}")
                    break
        print(f"  Found {len(jobs)} candidate jobs")
        return jobs

class MerckScraper(PhenomScraper):
    def __init__(self):
        super().__init__(
            "Merck", 
            "https://careers.merckgroup.com/de/de/search-results", 
            "https://careers.merckgroup.com/de/de/job",
            max_offsets=(0, 10, 20)
        )

class KadeScraper(BaseScraper):
    def __init__(self):
        super().__init__("Kade", "https://www.kade.de/karriere/stellenangebote/")

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping Kade...")
        try:
            r = session.get(self.base_url, timeout=15)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            
            jobs = []
            seen = set()
            processed_count = 0
            for a in soup.find_all("a", href=True):
                href = a["href"]
                if "/karriere/stellenangebote/job/" in href:
                    url = f"https://www.kade.de{href}" if href.startswith("/") else href
                    if url in seen:
                        continue
                    seen.add(url)
                    
                    title = a.get_text(strip=True)
                    if not title:
                        title = a.parent.get_text(strip=True)
                    if not title or len(title) < 3:
                        continue

                    if not self._pre_matches_profile(title, "Deutschland"):
                        continue
                    
                    start_date = None
                    if processed_count < self.max_detail_requests:
                        start_date = self._fetch_page_and_match(
                            session, url, r"\b\d{2}\.\d{2}\.\d{4}\b", group_index=0, use_raw_html=False
                        )
                        processed_count += 1
                        
                    jobs.append({
                        "title": title,
                        "url": url,
                        "location": "Deutschland",
                        "start_date": start_date,
                        "level": "DR. KADE"
                    })
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  Kade scraping failed: {e}")
            return []

class TevaScraper(BaseScraper):
    def __init__(self):
        super().__init__("Teva", "https://www.careers.teva/careers?location=Germany")

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping Teva Eightfold HTML...")
        queries = PROFILE_SEARCH_QUERIES if ENABLE_ROLE_FILTER else ("",)
        jobs = []
        seen_ids = set()
        try:
            for q in queries:
                url_q = add_query_param(self.base_url, "query", q) if q else self.base_url
                r = session.get(url_q, timeout=15)
                r.raise_for_status()
                soup = BeautifulSoup(r.text, "html.parser")
                script_tag = soup.find("code", id="smartApplyData")
                if not script_tag:
                    continue
                unescaped_json = html.unescape(script_tag.get_text(strip=True))
                data = json.loads(unescaped_json)
                for item in data.get("positions", []):
                    title = item.get("name")
                    job_id = item.get("id")
                    if not (title and job_id) or job_id in seen_ids:
                        continue
                    seen_ids.add(job_id)
                    url = item.get("canonicalPositionUrl") or f"https://www.careers.teva/careers/job/{job_id}"
                    locations = item.get("locations", [])
                    location = ", ".join(locations) if locations else "Deutschland"
                    pub_timestamp = item.get("t_create") or item.get("t_update")
                    jobs.append({
                        "title": title,
                        "url": url,
                        "location": location,
                        "start_date": pub_timestamp,
                        "level": item.get("department", "Teva / ratiopharm")
                    })
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  Teva scraping failed: {e}")
            return jobs

class NovartisScraper(BaseScraper):
    def __init__(self):
        super().__init__("Novartis", "https://www.novartis.com/de-de/careers/career-search?country%5B0%5D=LOC_DE&field_alternative_country%5B0%5D=LOC_DE&items_per_page=50")

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping Novartis HTML Table...")
        queries = ("", "Medical", "MSL", "Patient", "Affairs") if ENABLE_ROLE_FILTER else ("",)
        jobs = []
        seen = set()
        try:
            for q in queries:
                url_q = add_query_param(self.base_url, "search_api_fulltext", q) if q else self.base_url
                r = session.get(url_q, timeout=15)
                r.raise_for_status()
                soup = BeautifulSoup(r.text, "html.parser")
                table = soup.find("table")
                if not table:
                    continue
                rows = table.find_all("tr")[1:]
                for tr in rows:
                    cols = tr.find_all("td")
                    if len(cols) >= 5:
                        title_cell = cols[0]
                        business = cols[1].get_text(strip=True)
                        location = cols[3].get_text(strip=True)
                        date_text = cols[4].get_text(strip=True)
                        
                        a = title_cell.find("a", href=True)
                        if a:
                            title = a.get_text(strip=True)
                            title = re.sub(r'Regulär.*|Regular.*|Befristet.*|Temporary.*', '', title).strip()
                            href = a["href"]
                            url = f"https://www.novartis.com{href}" if href.startswith("/") else href
                            if url in seen:
                                continue
                            seen.add(url)
                            jobs.append({
                                "title": title,
                                "url": url,
                                "location": f"{location}, Deutschland" if location else "Deutschland",
                                "start_date": date_text,
                                "level": business
                            })
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  Novartis scraping failed: {e}")
            return jobs

class JNJScraper(BaseScraper):
    def __init__(self):
        super().__init__("J&J", "https://www.careers.jnj.com/en/jobs/?search=&country=Germany&pagesize=50")

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping J&J Career List...")
        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8"
        }
        queries = ("Medical", "MSL", "Patient", "Affairs", "Policy") if ENABLE_ROLE_FILTER else ("",)
        jobs = []
        seen = set()
        processed_count = 0
        try:
            for q in queries:
                url_q = add_query_param(self.base_url, "search", q)
                r = session.get(url_q, headers=headers, timeout=15)
                r.raise_for_status()
                soup = BeautifulSoup(r.text, "html.parser")
                
                job_links = soup.find_all('a', href=re.compile(r'/jobs/r-'))
                for link in job_links:
                    href = link['href']
                    url = f"https://www.careers.jnj.com{href}" if href.startswith("/") else href
                    if url in seen:
                        continue
                    seen.add(url)
                    
                    title = link.get_text(strip=True)
                    if not title or len(title) < 3:
                        continue

                    if not self._pre_matches_profile(title, "Deutschland"):
                        continue
                    
                    start_date = None
                    if processed_count < self.max_detail_requests:
                        start_date = self._fetch_page_and_match(
                            session, url, r'"datePosted"\s*:\s*"([^"]+)"', group_index=1, use_raw_html=True, headers=headers
                        )
                        processed_count += 1
                        
                    jobs.append({
                        "title": title,
                        "url": url,
                        "location": "Deutschland",
                        "start_date": start_date,
                        "level": "J&J"
                    })
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  J&J scraping failed: {e}")
            return jobs

class AenovaScraper(BaseScraper):
    def __init__(self):
        super().__init__("Aenova", "https://aenova-group.onlyfy.jobs/candidate/job/ajax_list?display_length=100&page=1&sort=date&sort_dir=DESC")

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping Aenova onlyfy AJAX...")
        try:
            r = session.get(self.base_url, timeout=15)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            
            jobs = []
            for row in soup.find_all(class_=re.compile("row-table")):
                title_a = row.find("strong", class_="job-title").find("a") if row.find("strong", class_="job-title") else None
                if not title_a:
                    continue
                title = title_a.get_text(strip=True)
                href = title_a.get("href")
                url = f"https://aenova-group.onlyfy.jobs{href}" if href.startswith("/") else href
                
                loc_div = row.find(class_=re.compile("icon-map-marker"))
                location = loc_div.parent.get_text(strip=True) if loc_div else "Deutschland"
                
                date_str = None
                for cell in row.find_all(class_=re.compile("cell-table")):
                    text = cell.get_text(strip=True)
                    if re.match(r"^\d{2}\.\d{2}\.\d{2,4}$", text):
                        date_str = text
                        break
                        
                jobs.append({
                    "title": title,
                    "url": url,
                    "location": location,
                    "start_date": date_str,
                    "level": "Aenova"
                })
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  Aenova scraping failed: {e}")
            return []

class BerlinChemieScraper(BaseScraper):
    def __init__(self):
        super().__init__("Berlin-Chemie", "https://karriere.berlin-chemie.de/search")

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping Berlin-Chemie...")
        try:
            r = session.get(self.base_url, timeout=15)
            r.raise_for_status()
            
            # Try Typesense with specific key first
            candidates = re.findall(r'[A-Za-z0-9+/]{40,320}={0,2}', r.text)
            found_key = None
            filter_by_policy = None
            
            for c in candidates:
                if len(c) > 60:
                    try:
                        decoded = base64.b64decode(c).decode('utf-8', errors='ignore')
                        if 'berlin-chemie' in decoded:
                            m_policy = re.search(r'"filter_by"\s*:\s*"([^"]+)"', decoded)
                            if m_policy:
                                policy = m_policy.group(1)
                                if 'professionals' in policy or 'aussendienst' in policy:
                                    found_key = c
                                    filter_by_policy = policy
                                    break
                                elif not found_key:
                                    found_key = c
                                    filter_by_policy = policy
                    except Exception:
                        pass
                        
            if found_key and filter_by_policy:
                api_url = "https://api.my-job-shop.com/api/typesense/multi_search"
                headers = {
                    "Content-Type": "application/json",
                    "X-Typesense-API-Key": found_key,
                    "Origin": "https://karriere.berlin-chemie.de",
                    "Referer": "https://karriere.berlin-chemie.de/"
                }
                ts_queries = ("*", "Medical", "MSL", "Patient") if ENABLE_ROLE_FILTER else ("*",)
                payload = {
                    "searches": [
                        {
                            "collection": "offers",
                            "q": q,
                            "query_by": "title",
                            "filter_by": filter_by_policy,
                            "page": 1,
                            "per_page": 100,
                            "sort_by": "create_date_timestamp:desc"
                        }
                        for q in ts_queries
                    ]
                }
                resp = session.post(f"{api_url}?x-typesense-api-key={found_key}", json=payload, headers=headers, timeout=15)
                if resp.status_code == 200:
                    results = resp.json().get("results", [])
                    jobs = []
                    seen_urls = set()
                    for res_block in results:
                        for hit in res_block.get("hits", []):
                            doc = hit.get("document", {})
                            title = doc.get("title")
                            url = doc.get("url")
                            if not (title and url) or url in seen_urls:
                                continue
                            seen_urls.add(url)
                            location = doc.get("location", "Deutschland")
                            pub_timestamp = doc.get("create_date_timestamp")
                            start_date = None
                            if pub_timestamp:
                                try:
                                    start_date = datetime.fromtimestamp(pub_timestamp).strftime("%d.%m.%y")
                                except Exception:
                                    pass
                            jobs.append({
                                "title": title,
                                "url": url,
                                "location": location,
                                "start_date": start_date,
                                "level": doc.get("department", "Berlin-Chemie")
                            })
                    if jobs:
                        print(f"  [Typesense] Found {len(jobs)} candidate jobs")
                        return jobs
            
            # HTML Fallback from search page
            soup = BeautifulSoup(r.text, "html.parser")
            jobs = []
            seen = set()
            for a in soup.find_all("a", href=True):
                href = a["href"]
                if "/jobs/" in href and href not in seen:
                    seen.add(href)
                    title = a.get_text(strip=True)
                    if not title or len(title) < 3:
                        continue
                    url = href if href.startswith("http") else f"https://karriere.berlin-chemie.de{href}"
                    jobs.append({
                        "title": title,
                        "url": url,
                        "location": "Deutschland",
                        "start_date": None,
                        "level": "Berlin-Chemie"
                    })
            print(f"  [HTML Fallback] Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  Berlin-Chemie scraping failed: {e}")
            return []

class AristoScraper(BaseScraper):
    def __init__(self):
        super().__init__("Aristo", "https://www.aristo-pharma.de/de/karriere")

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping Aristo...")
        try:
            r = session.get(self.base_url, timeout=15)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            
            jobs = []
            seen = set()
            processed_count = 0
            for a in soup.find_all("a", href=True):
                href = a["href"]
                if href.startswith("/de/karriere/") and href != "/de/karriere/":
                    url = f"https://www.aristo-pharma.de{href}"
                    if url in seen:
                        continue
                    seen.add(url)
                    
                    title = a.get_text(strip=True)
                    if not title:
                        title = a.parent.get_text(strip=True)
                    if not title or len(title) < 3:
                        continue

                    if not self._pre_matches_profile(title, "Deutschland"):
                        continue
                    
                    start_date = None
                    if processed_count < self.max_detail_requests:
                        start_date = self._fetch_page_and_match(
                            session, url, r"\b\d{1,2}\.\s+[a-zA-Zäöüß]+\s+\d{4}\b", group_index=0, use_raw_html=False
                        )
                        processed_count += 1
                        
                    jobs.append({
                        "title": title,
                        "url": url,
                        "location": "Deutschland",
                        "start_date": start_date,
                        "level": "Aristo Pharma"
                    })
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  Aristo scraping failed: {e}")
            return []

class GreenhouseScraper(BaseScraper):
    def __init__(self, company_name, board_token, location_filter="germany"):
        super().__init__(company_name, f"https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs")
        self.location_filter = location_filter.lower()

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping Greenhouse API...")
        try:
            r = session.get(self.base_url, timeout=15)
            r.raise_for_status()
            data = r.json()
            jobs = []
            for j in data.get("jobs", []):
                loc_name = (j.get("location", {}).get("name") or "")
                loc_lower = loc_name.lower()
                if self.location_filter in loc_lower or "deutschland" in loc_lower or "dach" in loc_lower:
                    jobs.append({
                        "title": j.get("title"),
                        "url": j.get("absolute_url"),
                        "location": loc_name or "Deutschland",
                        "start_date": j.get("updated_at"),
                        "level": self.company_name
                    })
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  {self.company_name} Greenhouse scraping failed: {e}")
            return []

class SmartRecruitersScraper(BaseScraper):
    def __init__(self, company_name, company_identifier, country_filter="de"):
        super().__init__(company_name, f"https://api.smartrecruiters.com/v1/companies/{company_identifier}/postings")
        self.company_identifier = company_identifier
        self.country_filter = country_filter.lower()

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping SmartRecruiters API...")
        try:
            # Filter directly by country=de & limit=100 so DE jobs aren't lost on later global pages
            r = session.get(
                self.base_url,
                params={"country": self.country_filter, "limit": 100},
                timeout=15
            )
            r.raise_for_status()
            data = r.json()
            jobs = []
            for j in data.get("content", []):
                country = (j.get("location", {}).get("country") or "").lower()
                if country == self.country_filter or "germany" in country or "deutschland" in country:
                    job_id = j.get("id")
                    loc = j.get("location", {}).get("fullLocation") or j.get("location", {}).get("city") or "Deutschland"
                    job_url = f"https://jobs.smartrecruiters.com/{self.company_identifier}/{job_id}"
                    dept = j.get("department")
                    if isinstance(dept, dict):
                        dept = dept.get("label") or self.company_name
                    jobs.append({
                        "title": j.get("name"),
                        "url": job_url,
                        "location": loc,
                        "start_date": j.get("releasedDate"),
                        "level": dept or self.company_name
                    })
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  {self.company_name} SmartRecruiters scraping failed: {e}")
            return []

class JibeScraper(BaseScraper):
    def __init__(self, company_name, domain, location="Germany"):
        super().__init__(company_name, f"https://{domain}/api/jobs?location={location}&limit=100")
        self.domain = domain

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping Jibe API...")
        try:
            r = session.get(self.base_url, timeout=15)
            r.raise_for_status()
            data = r.json()
            jobs = []
            for item in data.get("jobs", []):
                doc = item.get("data", {})
                title = doc.get("title")
                slug = doc.get("slug")
                if title and slug:
                    country_code = (doc.get("country_code") or "").strip().upper()
                    country_name = (doc.get("country") or "").strip().lower()
                    if country_code and country_code != "DE":
                        continue
                    if country_name and country_name not in ("germany", "deutschland", "de"):
                        continue
                    url = f"https://{self.domain}/jobs/{slug}"
                    loc = doc.get("full_location") or doc.get("city") or ""
                    if not loc and (country_code == "DE" or country_name in ("germany", "deutschland")):
                        loc = "Deutschland"
                    posted = doc.get("create_date") or doc.get("posted_date")
                    jobs.append({
                        "title": title,
                        "url": url,
                        "location": loc,
                        "start_date": posted,
                        "level": self.company_name
                    })
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  {self.company_name} Jibe scraping failed: {e}")
            return []

class AbbVieScraper(BaseScraper):
    def __init__(self):
        # AbbVie uses Attrax query params ln=Germany&li=DE (location=Germany is ignored by the portal!)
        super().__init__("AbbVie", "https://careers.abbvie.com/en/jobs?ln=Germany&li=DE")

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping AbbVie careers...")
        queries = ("", "Medical", "MSL", "Patient", "Affairs", "Policy") if ENABLE_ROLE_FILTER else ("",)
        jobs = []
        seen = set()
        processed_count = 0
        try:
            for q in queries:
                url_q = add_query_param(self.base_url, "q", q) if q else self.base_url
                r = session.get(url_q, timeout=15)
                r.raise_for_status()
                r.encoding = "utf-8"
                soup = BeautifulSoup(r.text, "html.parser")
                job_links = soup.find_all("a", href=re.compile(r"/en/job/"))
                for link in job_links:
                    href = link.get("href")
                    url = f"https://careers.abbvie.com{href}" if href.startswith("/") else href
                    if url in seen:
                        continue
                    title = link.get_text(strip=True)
                    if not title or title.lower() in ["learn more", "apply"] or len(title) < 3:
                        continue
                    seen.add(url)

                    # Match the exact individual Attrax vacancy tile (not the outer list container!)
                    card = link.find_parent(class_=re.compile(r"\battrax-vacancy-tile\b", re.I))
                    if not card:
                        card = link.find_parent(["article", "li"]) or link.parent
                    card_classes = " ".join(card.get("class") or []) if card else ""
                    is_germany_tile = "attrax-vacancy-tile--germany" in card_classes.lower()

                    location = ""
                    if card:
                        card_text = card.get_text(" | ", strip=True)
                        m_loc = re.search(r"Location\s*\|\s*([^|]+)", card_text)
                        if m_loc:
                            location = m_loc.group(1).strip()

                    if is_germany_tile:
                        if not location:
                            location = "Deutschland"
                        elif not GERMANY_COUNTRY_PATTERN.search(location):
                            location = f"{location}, Deutschland"

                    if not self._pre_matches_profile(title, location, allow_generic=is_germany_tile):
                        continue

                    start_date = None
                    if processed_count < self.max_detail_requests:
                        start_date = self._fetch_page_and_match(
                            session, url, r'"datePosted"\s*:\s*"([^"]+)"', group_index=1, use_raw_html=True
                        )
                        processed_count += 1

                    jobs.append({
                        "title": title,
                        "url": url,
                        "location": location,
                        "start_date": start_date,
                        "level": "AbbVie"
                    })
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  AbbVie scraping failed: {e}")
            return jobs

class EisaiScraper(BaseScraper):
    def __init__(self):
        super().__init__("Eisai", "https://www.eisai.de/karriere/stellenangebote/stellenanzeigen-deutschland/")

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping Eisai Deutschland...")
        try:
            r = session.get(self.base_url, timeout=15)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            prefix = "/karriere/stellenangebote/stellenanzeigen-deutschland/"
            jobs = []
            seen = set()
            processed_count = 0
            for a in soup.find_all("a", href=True):
                href = a["href"]
                if href.startswith(prefix) and href != prefix:
                    url = f"https://www.eisai.de{href}" if href.startswith("/") else href
                    if url in seen:
                        continue
                    seen.add(url)
                    title = a.get_text(strip=True)
                    if not title or len(title) < 3 or "stellenanzeigen" in title.lower():
                        continue

                    if not self._pre_matches_profile(title, "Frankfurt am Main, Deutschland"):
                        continue

                    start_date = None
                    if processed_count < self.max_detail_requests:
                        start_date = self._fetch_page_and_match(
                            session, url, r'(?:"datePosted"\s*:\s*"(\d{4}-\d{2}-\d{2})"|\b(\d{2}\.\d{2}\.\d{4})\b)', group_index=0, use_raw_html=True
                        )
                        processed_count += 1

                    jobs.append({
                        "title": title,
                        "url": url,
                        "location": "Frankfurt am Main, Deutschland",
                        "start_date": start_date,
                        "level": "Eisai Deutschland"
                    })
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  Eisai scraping failed: {e}")
            return []

class WorkableScraper(BaseScraper):
    def __init__(self, company_name, account_slug, country="Germany", country_code="DE"):
        super().__init__(company_name, f"https://apply.workable.com/api/v3/accounts/{account_slug}/jobs")
        self.account_slug = account_slug
        self.country = country
        self.country_code = country_code

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping Workable API...")
        jobs = []
        seen = set()
        token = None
        try:
            for _ in range(10):
                payload = {
                    "query": "",
                    "location": [{"country": self.country, "countryCode": self.country_code}],
                    "department": [],
                    "worktype": [],
                    "remote": [],
                }
                if token:
                    payload["token"] = token
                r = session.post(self.base_url, json=payload, headers={"Accept": "application/json"}, timeout=15)
                r.raise_for_status()
                data = r.json()
                results = data.get("results", [])
                if not results:
                    break
                for item in results:
                    shortcode = item.get("shortcode")
                    title = item.get("title")
                    if not (shortcode and title) or shortcode in seen:
                        continue
                    seen.add(shortcode)
                    loc_obj = item.get("location") or {}
                    loc_parts = [p for p in (loc_obj.get("city"), loc_obj.get("region"), loc_obj.get("country")) if p]
                    location = ", ".join(loc_parts) or "Deutschland"
                    if item.get("remote") and "remote" not in location.lower():
                        location = f"{location} (Remote)"
                    dept = item.get("department")
                    if isinstance(dept, list):
                        dept = ", ".join(str(d) for d in dept if d)
                    jobs.append({
                        "title": title,
                        "url": f"https://apply.workable.com/{self.account_slug}/j/{shortcode}/",
                        "location": location,
                        "start_date": item.get("published"),
                        "level": dept or self.company_name,
                    })
                token = data.get("nextPage")
                if not token:
                    break
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  {self.company_name} Workable scraping failed: {e}")
            return jobs


class TeamtailorRssScraper(BaseScraper):
    def __init__(self, company_name, rss_url):
        super().__init__(company_name, rss_url)

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping Teamtailor RSS...")
        jobs = []
        try:
            r = session.get(self.base_url, timeout=15)
            r.raise_for_status()
            root = ET.fromstring(r.content)
            for item in root.findall(".//item"):
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub_date = (item.findtext("pubDate") or "").strip()
                if not (title and link):
                    continue
                loc_parts = []
                for elem in item.iter():
                    tag = elem.tag.split("}")[-1].lower()
                    if tag in ("city", "country", "name") and elem.text and elem.text.strip():
                        val = elem.text.strip()
                        if val not in loc_parts:
                            loc_parts.append(val)
                remote_status = (item.findtext("remoteStatus") or "").strip()
                location = ", ".join(loc_parts)
                if remote_status.lower() == "fully" and "remote" not in location.lower():
                    location = f"{location} (Remote)" if location else "Remote"
                if not is_germany_location(location, title, allow_generic=False):
                    continue
                jobs.append({
                    "title": title,
                    "url": link,
                    "location": location,
                    "start_date": pub_date,
                    "level": self.company_name,
                })
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  {self.company_name} Teamtailor RSS scraping failed: {e}")
            return []


class SoftgardenScraper(BaseScraper):
    def __init__(self, company_name, subdomain):
        super().__init__(company_name, f"https://{subdomain}.softgarden.io/de/vacancies")
        self.subdomain = subdomain

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping Softgarden...")
        jobs = []
        seen = set()
        try:
            r = session.get(self.base_url, timeout=15)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            for card in soup.select("div.matchElement"):
                a = card.find("a", href=re.compile(r"/job/"))
                if not a:
                    continue
                title = a.get_text(" ", strip=True)
                url = urljoin(self.base_url, a["href"])
                if not title or url in seen:
                    continue
                seen.add(url)
                card_text = card.get_text(" | ", strip=True)
                m_date = re.search(r"\b(\d{2}\.\d{2}\.\d{2,4})\b", card_text)
                start_date = m_date.group(1) if m_date else None
                vals = [el.get_text(" ", strip=True) for el in card.select(".matchValue") if el.get_text(strip=True)]
                location = vals[-1] if len(vals) >= 2 else "Deutschland"
                level = vals[2] if len(vals) >= 4 else self.company_name
                jobs.append({
                    "title": title,
                    "url": url,
                    "location": location,
                    "start_date": start_date,
                    "level": level,
                })
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  {self.company_name} Softgarden scraping failed: {e}")
            return []


class BioMarinScraper(BaseScraper):
    def __init__(self):
        super().__init__("BioMarin", "https://www.biomarin.com/wp-json/bmrn/v1/jobs")

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping BioMarin WP JSON API (incl. Amicus)...")
        jobs = []
        seen = set()
        detail_fetches = 0
        try:
            for kw in ("Germany", "Deutschland"):
                r = session.get(self.base_url, params={"keyword": kw}, timeout=15)
                r.raise_for_status()
                html_str = r.json().get("html", "")
                soup = BeautifulSoup(html_str, "html.parser")
                for card in soup.select("article.job"):
                    a = card.find("a", href=True)
                    if not a:
                        continue
                    url = a["href"].split("?")[0]
                    if url in seen:
                        continue
                    seen.add(url)
                    h3 = card.find(["h2", "h3"])
                    title = h3.get_text(" ", strip=True) if h3 else a.get_text(" ", strip=True)
                    meta = card.find("p", class_="meta")
                    location = meta.get_text(" ", strip=True) if meta else "Deutschland"
                    if not title or not self._pre_matches_profile(title, location):
                        continue
                    start_date = None
                    if detail_fetches < self.max_detail_requests:
                        start_date = self._fetch_page_and_match(
                            session,
                            url,
                            r'itemprop="datePosted"\s+content="([^"]+)"',
                            group_index=1,
                            use_raw_html=True,
                        )
                        detail_fetches += 1
                    jobs.append({
                        "title": title,
                        "url": url,
                        "location": location,
                        "start_date": start_date,
                        "level": "BioMarin / Amicus",
                    })
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  BioMarin scraping failed: {e}")
            return jobs


class RegeneronScraper(BaseScraper):
    def __init__(self):
        super().__init__("Regeneron", "https://careers.regeneron.com/en/jobs/?search=Germany&pagesize=50")

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping Regeneron careers...")
        jobs = []
        seen = set()
        detail_fetches = 0
        try:
            r = session.get(self.base_url, timeout=15)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            for a in soup.find_all("a", href=re.compile(r"/en/jobs/r\d+|/en/jobs/\d+", re.I)):
                href = a["href"]
                url = f"https://careers.regeneron.com{href}" if href.startswith("/") else href
                if url in seen:
                    continue
                seen.add(url)
                title = a.get_text(" ", strip=True)
                if not title or len(title) < 3:
                    continue
                card = a.find_parent(class_=re.compile(r"card|job", re.I)) or a.parent.parent
                location = "Deutschland"
                if card:
                    card_text = card.get_text(" | ", strip=True)
                    m_loc = re.search(r"Location\s*\|\s*:\s*\|\s*([^|]+)", card_text)
                    if m_loc:
                        location = m_loc.group(1).strip()
                if not self._pre_matches_profile(title, location):
                    continue
                start_date = None
                if detail_fetches < self.max_detail_requests:
                    start_date = self._fetch_page_and_match(
                        session,
                        url,
                        r'article:published_time"\s+content="([^"]+)"',
                        group_index=1,
                        use_raw_html=True,
                    )
                    detail_fetches += 1
                jobs.append({
                    "title": title,
                    "url": url,
                    "location": location,
                    "start_date": start_date,
                    "level": self.company_name,
                })
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  Regeneron scraping failed: {e}")
            return jobs


class JazzHRScraper(BaseScraper):
    def __init__(self, company_name, subdomain):
        super().__init__(company_name, f"https://{subdomain}.applytojob.com/apply")

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping JazzHR...")
        jobs = []
        seen = set()
        detail_fetches = 0
        try:
            r = session.get(self.base_url, timeout=15)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            for a in soup.find_all("a", href=re.compile(r"/apply/[a-zA-Z0-9]+/")):
                url = a["href"]
                if url in seen:
                    continue
                seen.add(url)
                title = a.get_text(" ", strip=True)
                if not title or len(title) < 3:
                    continue
                li = a.find_parent("li")
                location = "Deutschland"
                if li:
                    meta_items = [el.get_text(" ", strip=True) for el in li.find_all("li") if el.get_text(strip=True)]
                    if meta_items:
                        location = meta_items[0]
                if not self._pre_matches_profile(title, location):
                    continue
                start_date = None
                if detail_fetches < self.max_detail_requests:
                    start_date = self._fetch_page_and_match(
                        session, url, r'"datePosted"\s*:\s*"([^"]+)"', group_index=1, use_raw_html=True
                    )
                    detail_fetches += 1
                jobs.append({
                    "title": title,
                    "url": url,
                    "location": location,
                    "start_date": start_date,
                    "level": self.company_name,
                })
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  {self.company_name} JazzHR scraping failed: {e}")
            return jobs


class AvatureScraper(BaseScraper):
    def __init__(self, company_name, search_base_url, detail_path_marker="/JobDetail/"):
        super().__init__(company_name, search_base_url.rstrip("/"))
        self.detail_path_marker = detail_path_marker

    def fetch_jobs(self, session):
        print(f"[{self.company_name}] Scraping Avature portal...")
        queries = list(PROFILE_SEARCH_QUERIES) if ENABLE_ROLE_FILTER else [""]
        jobs = []
        seen = set()
        detail_fetches = 0
        try:
            for kw in queries:
                url_q = f"{self.base_url}/{quote_plus(kw)}?jobRecordsPerPage=50" if kw else f"{self.base_url}/?jobRecordsPerPage=50"
                r = session.get(url_q, timeout=15)
                r.raise_for_status()
                soup = BeautifulSoup(r.text, "html.parser")
                for a in soup.find_all("a", href=True):
                    href = a["href"]
                    if self.detail_path_marker not in href or href.startswith("mailto:"):
                        continue
                    if any(soc in href.lower() for soc in ("facebook.com", "linkedin.com", "twitter.com", "xing.com", "_linkedin")):
                        continue
                    url = urljoin(self.base_url + "/", href)
                    if url in seen:
                        continue
                    seen.add(url)
                    title = a.get_text(" ", strip=True)
                    if not title or len(title) < 4:
                        continue
                    card = a.find_parent(["article", "li", "div"])
                    location = "Deutschland"
                    if card:
                        m_loc = re.search(r"\b(Germany|Deutschland|Berlin|München|Munich|Frankfurt|Hamburg|Köln|Düsseldorf|Stuttgart|Remote|Home[\s-]?Office)\b[^|\n]{0,30}", card.get_text(" | ", strip=True), re.I)
                        if m_loc:
                            location = m_loc.group(0).strip()
                    if not self._pre_matches_profile(title, location):
                        continue
                    start_date = None
                    if detail_fetches < self.max_detail_requests:
                        start_date = self._fetch_page_and_match(
                            session, url, r'"datePosted"\s*:\s*"([^"]+)"', group_index=1, use_raw_html=True
                        )
                        detail_fetches += 1
                    jobs.append({
                        "title": title,
                        "url": url,
                        "location": location,
                        "start_date": start_date,
                        "level": self.company_name,
                    })
            print(f"  Found {len(jobs)} candidate jobs")
            return jobs
        except Exception as e:
            print(f"  {self.company_name} Avature scraping failed: {e}")
            return jobs


# --- SCRAPER REGISTRY ---
# Note: Workday scrapers are interleaved with non-Workday scrapers (and rotated across
# wd1 / wd3 / wd5 / wd103 / wd115 / wd504 shards) to avoid Cloudflare edge burst 429s.

SCRAPERS = [
    # --- Top Pharma, Rare Disease, Biotech & CSOs (deutschlandweit, 75 aktive Firmen) ---
    WorkdayScraper("Roche", "roche.wd3.myworkdayjobs.com", "roche", "roche-ext", search_text="Germany"),
    NovartisScraper(),
    AstraZenecaScraper(),
    WorkdayScraper("Bayer", "bayer.wd103.myworkdayjobs.com", "bayer", "Bayer_External_Career_Site", search_text="Germany"),
    PhenomScraper("MSD", "https://jobs.msd.com/gb/en/search-results?qcountry=Germany", "https://jobs.msd.com/gb/en/job"),
    AbbVieScraper(),
    WorkdayScraper("BMS", "bristolmyerssquibb.wd5.myworkdayjobs.com", "bristolmyerssquibb", "BMS", search_text="Germany"),
    JNJScraper(),
    TalentBrewScraper("Sanofi", "jobs.sanofi.com", "/de/jobsuche", "2921044", "2", "50", "Deutschland"),
    PfizerScraper(),
    SuccessFactorsScraper("Boehringer Ingelheim", "jobs.boehringer-ingelheim.com", "/search/?q=&locationsearch=Germany", location="Germany", locale="de_DE"),
    TalentBrewScraper("Takeda", "jobs.takeda.com", "/search-jobs/Germany/1113/2/2921044/51x5/10x5/50/2", "2921044", "2", "50", "Germany"),
    WorkdayScraper("Eli Lilly", "lilly.wd115.myworkdayjobs.com", "lilly", "LLY", search_text="Germany"),
    MerckScraper(),
    PhenomScraper("GSK", "https://jobs.gsk.com/gb/en/search-results?qcountry=Germany", "https://jobs.gsk.com/gb/en/job"),
    WorkdayScraper("argenx", "argenx.wd3.myworkdayjobs.com", "argenx", "External_Careers", search_text="Germany"),
    BioMarinScraper(),
    RegeneronScraper(),
    WorkdayScraper("Amgen", "amgen.wd1.myworkdayjobs.com", "amgen", "Careers", search_text="Germany", applied_facets={"LocationCountry": ["dcc5b7608d8644b3a93716604e78e995"]}),
    PhenomScraper("Genmab", "https://careers.genmab.com/global/en/search-results?qcountry=Germany", "https://careers.genmab.com/global/en/job"),
    SuccessFactorsScraper("Daiichi Sankyo", "careers.daiichisankyo.com", "/search/?q=&locationsearch=Germany", location="Germany", locale="en_US"),
    WorkdayScraper("BeOne", "beone.wd5.myworkdayjobs.com", "beone", "BeOne_Careers", search_text="Germany"),
    SuccessFactorsScraper("Novo Nordisk", "careers.novonordisk.com", "/search/?q=&locationsearch=Germany", location="Germany", locale="de_DE"),
    SuccessFactorsScraper("Astellas", "careers.astellas.com", "/search/?q=&locationsearch=Germany", location="Germany", locale="en_US"),
    WorkdayScraper("Gilead", "gilead.wd1.myworkdayjobs.com", "gilead", "gileadcareers", search_text="Germany"),
    PhenomScraper("UCB", "https://careers.ucb.com/global/en/search-results?qcountry=Germany", "https://careers.ucb.com/global/en/job"),
    SuccessFactorsScraper("BioNTech", "jobs.biontech.com", "/search/?q=&locationsearch=Germany", location="Germany", locale="de_DE"),
    WorkdayScraper("Biogen", "biibhr.wd3.myworkdayjobs.com", "biibhr", "external", search_text="Germany"),
    SuccessFactorsScraper("Servier", "jobs.servier.com", "/search/?q=&locationsearch=Germany", location="Germany", locale="de_DE"),
    EisaiScraper(),
    WorkdayScraper("Vertex", "vrtx.wd501.myworkdayjobs.com", "vrtx", "Vertex_Careers", search_text="Germany"),
    GreenhouseScraper("Alnylam", "alnylampharmaceuticals"),
    JibeScraper("Incyte", "careers.incyte.com", location="Germany"),
    WorkdayScraper("CSL Behring", "csl.wd1.myworkdayjobs.com", "csl", "CSL_External", search_text="Germany"),
    SuccessFactorsScraper("Grünenthal", "careers.grunenthal.com", "/search/?q=&locationsearch=Germany", location="Germany", locale="de_DE"),
    SmartRecruitersScraper("Sobi", "sobi"),
    WorkdayScraper("Ipsen", "ipsen.wd103.myworkdayjobs.com", "ipsen", "Ipsen_Careers", search_text="Germany"),
    SuccessFactorsScraper("LEO Pharma", "jobs.leo-pharma.com", "/search/?q=&locationsearch=Germany", location="Germany", locale="de_DE"),
    SuccessFactorsScraper("Recordati", "careers.recordati.com", "/search/?q=&locationsearch=Germany", location="Germany", locale="en_US"),
    WorkdayScraper("Insmed", "insmed.wd504.myworkdayjobs.com", "insmed", "EXTERNAL", search_text="Germany"),
    GreenhouseScraper("Mirum", "mirumpharmaceuticals"),
    GreenhouseScraper("BridgeBio", "bridgebio"),
    WorkdayScraper("Pierre Fabre", "pierrefabre.wd3.myworkdayjobs.com", "pierrefabre", "External_Career_Site", search_text="Germany"),
    WorkableScraper("Ascendis Pharma", "ascendis-pharma"),
    SmartRecruitersScraper("Santen", "Santen"),
    WorkdayScraper("Moderna", "modernatx.wd1.myworkdayjobs.com", "modernatx", "M_tx", search_text="Germany"),
    SuccessFactorsScraper("Idorsia", "careers.idorsia.com", "/search/?q=&locationsearch=Germany", location="Germany", locale="en_US"),
    PhenomScraper("Organon", "https://jobs.organon.com/us/en/search-results?qcountry=Germany", "https://jobs.organon.com/us/en/job"),
    WorkdayScraper("PTC Therapeutics", "ptcbio.wd5.myworkdayjobs.com", "ptcbio", "PTC_Careers", search_text="Germany"),
    SuccessFactorsScraper("Pharming", "careers.pharming.com", "/search/?q=&locationsearch=Germany", location="Germany", locale="en_US"),
    JazzHRScraper("Rhythm Pharmaceuticals", "rhythmpharmaceuticals"),
    WorkdayScraper("Sandoz", "sandoz.wd103.myworkdayjobs.com", "sandoz", "Sandoz_Careers", search_text="Germany"),
    SuccessFactorsScraper("STADA", "jobs.stada.com", "/search/?q=&locationsearch=Deutschland", location="Deutschland", locale="de_DE"),
    TeamtailorRssScraper("ALK-Abelló", "https://careers.alk.net/jobs.rss"),
    WorkdayScraper("Jazz Pharmaceuticals", "vhr-jazz.wd1.myworkdayjobs.com", "vhr-jazz", "JazzPharmaceuticals", search_text="Germany"),
    SoftgardenScraper("Merz", "merz"),
    SuccessFactorsScraper("Octapharma", "careers.octapharma.com", "/search/?q=&locationsearch=Germany", location="Germany", locale="de_DE"),
    WorkdayScraper("Galderma", "galderma.wd3.myworkdayjobs.com", "galderma", "External", search_text="Germany"),
    TeamtailorRssScraper("Theramex", "https://careers.theramex.com/jobs.rss"),
    AvatureScraper("Inizio Engage", "https://engagecareers.inizioengage.com/de_DE/careers/SearchJobs"),
    WorkdayScraper("Viatris", "viatris.wd5.myworkdayjobs.com", "viatris", "External", search_text="Germany"),
    SuccessFactorsScraper("MEDICE", "career.medice-health-family.com", "/search/?q=", locale="de_DE"),
    # Chiesi bewusst entfernt (aktueller Arbeitgeber; zusätzlich über EXCLUDE_COMPANIES geschützt)
    KadeScraper(),
    WorkdayScraper("Otsuka", "vhr-otsuka.wd1.myworkdayjobs.com", "vhr-otsuka", "External", search_text="Germany"),
    TevaScraper(),
    AenovaScraper(),
    WorkdayScraper("Almirall", "almirall.wd3.myworkdayjobs.com", "almirall", "External", search_text="Germany"),
    SuccessFactorsScraper("B. Braun", "jobs.bbraun.com", "/search/?q=&facetFilters=%7B%22cust_country%22%3A%5B%22Deutschland%22%5D%7D", {"cust_country": ["Deutschland"]}, locale="de_DE"),
    BerlinChemieScraper(),
    WorkdayScraper("IQVIA", "iqvia.wd1.myworkdayjobs.com", "iqvia", "IQVIA", search_text="Germany"),
    SuccessFactorsScraper("NextPharma", "careers.nextpharma.com", "/search/?q=&locationsearch=Germany", location="Germany", locale="de_DE"),
    WorkdayScraper("Ferring", "ferring.wd3.myworkdayjobs.com", "ferring", "Ferring", search_text="Germany"),
    AristoScraper(),
    WorkdayScraper("Amplity Health", "amplity.wd1.myworkdayjobs.com", "amplity", "AmplityHealth", search_text="Germany"),
    WorkdayScraper("Mundipharma", "mundipharma.wd3.myworkdayjobs.com", "mundipharma", "External", search_text="Germany"),
]
def send_combined_email_alert(grouped_jobs, report_mode="new", dry_run=False, preview_html_path=None):
    """
    Renders the premium HTML template and sends the alert email.
    Supports both 'new' (Tue/Thu new postings) and 'all' (Sunday full open-jobs overview).
    """
    is_weekly_digest = (report_mode == "all")
    total_jobs = sum(len(jobs) for jobs in grouped_jobs.values())
    company_count = sum(1 for jobs in grouped_jobs.values() if jobs)
    monitored_companies = sum(1 for s in SCRAPERS if s.company_name.lower() not in EXCLUDE_COMPANIES)
    report_date = date.today().strftime("%d.%m.%Y")

    # Summary statistics for the Sunday overview
    cat_counter = {}
    remote_count = 0
    field_count = 0
    recent_count = 0
    for jobs in grouped_jobs.values():
        for job in jobs:
            cat = job.get("category")
            if cat:
                cat_counter[cat] = cat_counter.get(cat, 0) + 1
            if job.get("remote_rank") == 0:
                remote_count += 1
            elif job.get("remote_rank") == 1:
                field_count += 1
            if job.get("is_recent"):
                recent_count += 1

    category_order = [cat_label for _, cat_label, _, _ in ROLE_CATEGORIES]
    category_counts = [(lbl, cat_counter[lbl]) for lbl in category_order if lbl in cat_counter]
    for lbl, cnt in cat_counter.items():
        if lbl not in category_order:
            category_counts.append((lbl, cnt))

    env = Environment(autoescape=select_autoescape(["html", "xml"]))
    template = env.from_string(HTML_TEMPLATE)

    html_content = template.render(
        grouped_jobs=grouped_jobs,
        total_jobs=total_jobs,
        company_count=company_count,
        monitored_companies=monitored_companies,
        report_date=report_date,
        days_window=DAYS_WINDOW,
        company_colors=COMPANY_COLORS,
        is_weekly_digest=is_weekly_digest,
        category_counts=category_counts,
        remote_count=remote_count,
        field_count=field_count,
        recent_count=recent_count,
    )

    if preview_html_path:
        with open(preview_html_path, "w", encoding="utf-8") as f:
            f.write(html_content)
        print(f"Saved HTML email preview to {preview_html_path}")

    # Text fallback compilation
    if is_weekly_digest:
        text_content = (
            f"Sonntags-Übersicht 📋 (Alle offenen Stellen · MSL · Patient Advocacy · Medical & Public Affairs)\n\n"
            f"Hallo,\n\n"
            f"hier ist deine komplette Wochenübersicht (Stand: {report_date}) mit aktuell {total_jobs} offenen passenden Stellen bei {company_count} von {monitored_companies} überwachten Firmen:\n\n"
        )
    else:
        text_content = (
            f"Karriere-Ticker 🚀 (MSL · Patient Advocacy · Medical & Public Affairs)\n\n"
            f"Hallo,\n\n"
            f"es wurden {total_jobs} neue passende Stellenangebote in den letzten {DAYS_WINDOW} Tagen gefunden:\n\n"
        )

    for company, jobs in grouped_jobs.items():
        if jobs:
            noun = "offene Stelle/n" if is_weekly_digest else "neue Stelle/n"
            text_content += f"--- {company} ({len(jobs)} {noun}) ---\n"
            for idx, job in enumerate(jobs, 1):
                new_prefix = "[NEU] " if (is_weekly_digest and job.get("is_recent")) else ""
                cat_prefix = f"[{job['category']}] " if job.get("category") else ""
                text_content += f"{idx}. {new_prefix}{cat_prefix}{job['title']}\n"
                text_content += f"   📍 {job['location']}"
                if job.get('work_mode'):
                    text_content += f" | {job['work_mode']}"
                if job.get('level') and job.get('level') != company:
                    text_content += f" | 💼 {job['level']}"
                text_content += f"\n   📅 Veröffentlicht: {job.get('start_date') or 'Unbekannt'}\n"
                text_content += f"   🔗 Link: {job['url']}\n\n"

    text_content += "Dein Karriere-Job-Bot"

    subject_prefix = "[TEST] " if TEST_RUN else ""
    if is_weekly_digest:
        if total_jobs > 0:
            subject = f"{subject_prefix}Sonntags-Übersicht: {total_jobs} offene MSL/Advocacy-Stellen bei {company_count} Firmen 📋"
        else:
            subject = f"{subject_prefix}Sonntags-Übersicht: Aktuell keine passenden offenen Stellen gefunden"
    else:
        if total_jobs > 0:
            subject = f"{subject_prefix}Karriere-Ticker: {total_jobs} neue MSL/Advocacy-Stellen gefunden! 🎯"
        else:
            subject = f"{subject_prefix}Job-Ticker: Keine neuen Stellen in den letzten {DAYS_WINDOW} Tagen"

    if dry_run:
        print(f"[DRY_RUN] Skipping SMTP send. Subject: {subject}")
        print(f"[DRY_RUN] HTML size: {len(html_content.encode('utf-8'))} bytes, jobs: {total_jobs}, companies: {company_count}")
        return

    if not all([SMTP_SERVER, SMTP_PORT, SMTP_USERNAME, SMTP_PASSWORD, TO_EMAIL]):
        print("Error: SMTP configuration is incomplete. Check environment variables!")
        sys.exit(1)

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = FROM_EMAIL
    msg["To"] = TO_EMAIL

    msg.set_content(text_content)
    msg.add_alternative(html_content, subtype="html")

    try:
        print(f"Connecting to SMTP server {SMTP_SERVER}:{SMTP_PORT}...")
        server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT)
        # Security: Enforce certificate validation and secure settings using ssl context
        context = ssl.create_default_context()
        server.starttls(context=context)
        server.login(SMTP_USERNAME, SMTP_PASSWORD)
        server.send_message(msg)
        server.quit()
        # GDPR: Mask recipient email address in logs
        parts = TO_EMAIL.split("@")
        masked_to_email = f"{parts[0][:3]}...@{parts[1]}" if len(parts) == 2 else "recipient"
        print(f"Email successfully sent to {masked_to_email} at {datetime.now()}")
    except Exception as e:
        print(f"Failed to send email: {e}")
        sys.exit(1)

# --- MAIN EXECUTION ---

def parse_cli_args(argv=None):
    parser = argparse.ArgumentParser(description="Pharma Job Bot (MSL & Patient Advocacy)")
    parser.add_argument(
        "--mode",
        choices=["auto", "new", "all", "weekly", "digest", "full"],
        default=None,
        help="Report mode override (auto=Sunday all open / other days new only)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Scrape and render email without sending via SMTP",
    )
    parser.add_argument(
        "--preview-html",
        default=None,
        help="Optional output path to save rendered HTML email preview",
    )
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_cli_args(argv)
    today = date.today()
    mode_setting = args.mode if args.mode is not None else REPORT_MODE
    effective_mode = resolve_report_mode(mode_setting, today=today, digest_weekday_setting=WEEKLY_DIGEST_WEEKDAY)
    is_weekly_digest = (effective_mode == "all")
    dry_run = DRY_RUN or args.dry_run

    print(f"--- Combined Job Bot execution started at {datetime.now()} ---")
    print(
        f"Settings: REPORT_MODE={mode_setting} -> effective={effective_mode}, "
        f"WEEKLY_DIGEST_WEEKDAY={WEEKLY_DIGEST_WEEKDAY}, DAYS_WINDOW={DAYS_WINDOW}, "
        f"TEST_RUN={TEST_RUN}, DRY_RUN={dry_run}, SEND_EMPTY_REPORTS={SEND_EMPTY_REPORTS}, "
        f"ENABLE_ROLE_FILTER={ENABLE_ROLE_FILTER}, EXCLUDE_COMPANIES={sorted(EXCLUDE_COMPANIES)}"
    )
    
    # Apply automatic retries for HTTP calls (including polite 429 Retry-After handling)
    from urllib3.util import Retry
    from requests.adapters import HTTPAdapter
    retries = Retry(
        total=3,
        backoff_factor=2.0,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=frozenset(["HEAD", "GET", "POST", "OPTIONS"]),
        respect_retry_after_header=True
    )
    
    # Resource Management: using context manager to guarantee proper cleanup of connection pool
    with requests.Session() as session:
        session.mount("https://", HTTPAdapter(max_retries=retries))
        session.mount("http://", HTTPAdapter(max_retries=retries))
        
        session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept-Language": "de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7",
        })
        
        grouped_jobs = {}
        total_matched_jobs = 0
        
        for scraper in SCRAPERS:
            if scraper.company_name.lower() in EXCLUDE_COMPANIES:
                print(f"Skipping excluded company: {scraper.company_name}")
                continue

            print(f"Running scraper for {scraper.company_name}...")
            try:
                all_jobs = scraper.fetch_jobs(session)
                
                company_matched_jobs = []
                seen_urls = set()
                filtered_out_role = 0
                filtered_out_loc = 0

                for job in all_jobs:
                    # Security/Input Validation: Validate scraped URL schemes to prevent malicious javascript: redirects
                    job_url = job.get("url", "")
                    if not (job_url.startswith("http://") or job_url.startswith("https://")):
                        print(f"  [Security] Skipping job '{job.get('title')}' due to insecure URL scheme: '{job_url}'")
                        continue

                    if job_url in seen_urls:
                        continue
                    seen_urls.add(job_url)

                    # 1. Location check (Germany / DACH / Field Germany)
                    if not is_germany_location(job.get("location"), job.get("title")):
                        filtered_out_loc += 1
                        continue

                    # 2. Strict Profile Filter (MSL, Patient Advocacy, Medical Affairs, Public Affairs & Policy)
                    match_info = match_job_profile(job.get("title"), job.get("level"))
                    if ENABLE_ROLE_FILTER:
                        if not match_info:
                            filtered_out_role += 1
                            continue
                        job["category"] = match_info["category"]
                        job["category_key"] = match_info["category_key"]
                        job["category_priority"] = match_info["category_priority"]
                    else:
                        job["category"] = match_info["category"] if match_info else None
                        job["category_priority"] = match_info["category_priority"] if match_info else 99

                    # 3. Remote / Field prioritization metadata
                    work_mode_label, remote_rank = detect_work_mode(job.get("location"), job.get("title"))
                    job["work_mode"] = work_mode_label
                    job["remote_rank"] = remote_rank

                    # 4. Date check (bypassed in weekly digest 'all' mode to include every open matching position)
                    pub_date = parse_date(job.get("start_date"))
                    job["_pub_date_ord"] = pub_date.toordinal() if pub_date else 0
                    job["is_recent"] = False

                    if is_weekly_digest:
                        if pub_date:
                            delta = (today - pub_date).days
                            job["start_date"] = pub_date.strftime("%d.%m.%Y")
                            job["is_recent"] = -1 <= delta <= 7
                        else:
                            job["start_date"] = "Unbekannt"
                        company_matched_jobs.append(job)
                        mode_tag = f" | {work_mode_label}" if work_mode_label else ""
                        print(f"  Open match: [{job.get('category')}] {job['title']}{mode_tag} ({job['start_date']})")
                    elif TEST_RUN:
                        if pub_date:
                            job["start_date"] = pub_date.strftime("%d.%m.%Y")
                        else:
                            job["start_date"] = "Unbekannt"
                        company_matched_jobs.append(job)
                    elif pub_date:
                        delta = (today - pub_date).days
                        if 0 <= delta <= DAYS_WINDOW:
                            job["start_date"] = pub_date.strftime("%d.%m.%Y")
                            company_matched_jobs.append(job)
                            mode_tag = f" | {work_mode_label}" if work_mode_label else ""
                            print(f"  Match: [{job.get('category')}] {job['title']}{mode_tag} (posted {delta}d ago, {job['start_date']})")
                    elif INCLUDE_UNDATED_JOBS:
                        job["start_date"] = "Unbekannt"
                        company_matched_jobs.append(job)
                    else:
                        print(f"  Info: Skipping matched job '{job['title']}' due to missing/unparseable date '{job.get('start_date')}'")

                if filtered_out_role or filtered_out_loc:
                    print(f"  Filtered out: {filtered_out_role} off-profile, {filtered_out_loc} non-Germany")

                if company_matched_jobs:
                    # Prioritize Remote/Home-Office -> Field/Regional -> Category (MSL/Advocacy first) -> Newest date
                    company_matched_jobs.sort(
                        key=lambda j: (j.get("remote_rank", 2), j.get("category_priority", 99), -j.get("_pub_date_ord", 0))
                    )
                    grouped_jobs[scraper.company_name] = company_matched_jobs
                    total_matched_jobs += len(company_matched_jobs)
                    
            except Exception as e:
                print(f"Error executing scraper for {scraper.company_name}: {e}")
                
        job_label = "open matching jobs" if is_weekly_digest else "new jobs"
        print(f"Scraping complete. Total {job_label}: {total_matched_jobs}")
        for company, jobs in grouped_jobs.items():
            print(f"  - {company}: {len(jobs)} {job_label}")
            
        if total_matched_jobs > 0:
            print(f"Sending {effective_mode} email notification with {total_matched_jobs} jobs...")
            send_combined_email_alert(
                grouped_jobs,
                report_mode=effective_mode,
                dry_run=dry_run,
                preview_html_path=args.preview_html,
            )
        elif SEND_EMPTY_REPORTS:
            print(f"No {job_label} found, but SEND_EMPTY_REPORTS is true. Sending report email...")
            send_combined_email_alert(
                {},
                report_mode=effective_mode,
                dry_run=dry_run,
                preview_html_path=args.preview_html,
            )
        else:
            print(f"No {job_label} found. Skipping email report.")
            
    print("--- Combined Job Bot execution completed successfully ---")

if __name__ == "__main__":
    main()
