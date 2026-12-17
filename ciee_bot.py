"""
CIEE Connect iş takip botu
==========================
beacon.ciee.org'a giriş yapar, CIEE Connect'teki işverenleri ve pozisyonları okur,
yeni olanları maaş/masraf hesabıyla birlikte Telegram'dan bildirir.

  python ciee_bot.py          -> Tek kontrol (GitHub Actions bunu birkaç dakikada bir çalıştırır)
  python ciee_bot.py --loop   -> Sürekli çalışma (kendi sunucun olursa)

Ayarlar ortam değişkenlerinden okunur (açıklamalar README'de).
"""

import html
import json
import os
import random
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutTimeout
from datetime import date, datetime, timedelta, timezone

import requests
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright


# ------------------------------------------------------------------ Ayarlar

def load_dotenv(path):
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))


def env(name, default=""):
    v = os.environ.get(name)
    return v if v not in (None, "") else default


def fenv(name, default):
    return float(env(name, str(default)))


USERNAME = env("CIEE_USERNAME")
PASSWORD = env("CIEE_PASSWORD")
# --- İkili mod: Ahmed başvurunca aynı ilana Bora'nın hesabıyla da başvur (boşsa kapalı)
BUDDY_USERNAME = env("BUDDY_USERNAME")
BUDDY_PASSWORD = env("BUDDY_PASSWORD")
BUDDY_NAME = env("BUDDY_NAME", "Bora")
BUDDY_COVER_LETTER = env("BUDDY_COVER_LETTER")
BUDDY_SESSION_FILE = env("BUDDY_SESSION_FILE", "session_buddy.json")
# Bora SADECE bu işverenlere otomatik başvurur (adında geçmesi yeter, virgülle ayır). Boş "" = her uygun ilana.
BUDDY_ONLY = [k.strip().lower() for k in env("BUDDY_ONLY", "").split(",") if k.strip()]
# Ahmed'in aktif başvurusu olan işyerinde Bora'nın başvurusu yoksa: Bora SADECE o işyerine başvurur, ilan gelene
# kadar bekler (orada housekeeping/sahil şartı aranmaz). "false" = kapalı.
BUDDY_FOLLOW = env("BUDDY_FOLLOW", "true").lower() == "true"
# Ahmed'in o işyerindeki pozisyonu bilinmiyorsa (elle başvurmuşsa) adında bu geçen pozisyon tercih edilir.
BUDDY_FOLLOW_JOB = env("BUDDY_FOLLOW_JOB", "host").lower()
# Ahmed ve Bora bu işverenlere ARTIK başvurmaz (geri çekilenler; virgülle ayır). Arkadaşı etkilemez.
SKIP_HOSTS = [k.strip().lower() for k in env("SKIP_HOSTS", "island house").split(",") if k.strip()]
# --- Üçüncü hesap (arkadaş): bizim başvurularımızdan BAĞIMSIZ, aynı kriterlere uyan ilanlara başvurur (boşsa kapalı)
FRIEND_USERNAME = env("FRIEND_USERNAME")
FRIEND_PASSWORD = env("FRIEND_PASSWORD")
FRIEND_NAME = env("FRIEND_NAME", "Arkadaş")
FRIEND_COVER_LETTER = env("FRIEND_COVER_LETTER")
FRIEND_SESSION_FILE = env("FRIEND_SESSION_FILE", "session_friend.json")
# Arkadaş SADECE bu işverenlere başvurur (virgülle ayır). Boş "" = her uygun ilana.
FRIEND_ONLY = [k.strip().lower() for k in env("FRIEND_ONLY", "").split(",") if k.strip()]
# --- Hangi hesaplar otomatik başvursun: me (Ahmed), buddy (Bora), friend (arkadaş). Örn. sadece arkadaş: "friend"
#     (İlan taraması her zaman Ahmed'in hesabıyla yapılır; bu ayar sadece başvuruları etkiler.)
APPLY_ACCOUNTS = [k.strip().lower() for k in env("APPLY_ACCOUNTS", "me,buddy,friend").split(",") if k.strip()]
TG_TOKEN = env("TELEGRAM_BOT_TOKEN")
TG_CHAT = env("TELEGRAM_CHAT_ID")

# --- SADECE housekeeping'e başvur: "true". "false" = housekeeping şartı yok, sadece öncelikli.
ONLY_HOUSEKEEPING = env("ONLY_HOUSEKEEPING", "true").lower() == "true"
# Başlığında bunlardan biri geçen pozisyon housekeeping sayılır.
TARGET_KEYWORDS = [k.strip().lower() for k in env(
    "TARGET_KEYWORDS",
    "housekeep,room attendant,room cleaner,cleaner,cleaning,laundry,turndown,janitor,custodian",
).split(",") if k.strip()]

# --- Başvurulmayacak pozisyonlar (başlıkta geçerse): yaş sınırı, ehliyet, sertifika veya yöneticilik gerektirenler
EXCLUDE_KEYWORDS = [k.strip().lower() for k in env(
    "EXCLUDE_KEYWORDS",
    "bartend,barback,lifeguard,life guard,driver,delivery,manager,supervisor,chef,massage,nanny",
).split(",") if k.strip()]
# --- "Eğlenceli tatil yeri" ölçüsü (ünlü olmayan sahiller): merkezde en az bu kadar restoran+otel+dükkan olmalı
LIVELY_MIN = int(env("LIVELY_MIN", "25"))

# --- Ünlü sahiller (işveren adı veya konumunda geçmeli). Buradaki yerlere harita beklemeden hemen başvurulur.
FAMOUS_PLACES = [k.strip().lower() for k in env(
    "FAMOUS_PLACES",
    "miami beach,south beach,fort lauderdale,key west,daytona beach,clearwater,st. pete beach,"
    "panama city beach,destin,naples | florida,myrtle beach,hilton head,outer banks,nags head,virginia beach,"
    "ocean city,rehoboth beach,wildwood,cape may,atlantic city,seaside heights,montauk,hamptons,"
    "southampton,cape cod,hyannis,provincetown,nantucket,martha's vineyard,newport,old orchard beach,"
    "bar harbor,kennebunkport,ogunquit,gulf shores,galveston,south padre,santa monica,malibu,"
    "newport beach,huntington beach,laguna beach,san diego,la jolla,santa cruz,monterey,cannon beach,"
    "honolulu,waikiki,maui,lahaina,kauai",
).split(",") if k.strip()]   # "naples | florida" = adı Naples VE eyaleti Florida
# --- SADECE ünlü sahillere otomatik başvur: "true" yap. "false" = ünlü olmayan sahillere de (🟢 ise) başvurur.
ONLY_FAMOUS = env("ONLY_FAMOUS", "false").lower() == "true"
# --- Telegram mesajları: "apply" = sadece kriterlere uyan ilanlar + başvurular,
#     "housekeeping" = sadece housekeeping ilanları + başvurular, "all" = her ilan
NOTIFY_MODE = env("NOTIFY_MODE", "apply").lower()

# --- Para hesabı
def denv(name, default):
    return datetime.strptime(env(name, default), "%Y-%m-%d").date()


# --- Tarihler: senin planın (travel haftası sona dahil)
WORK_START = denv("WORK_START", "2027-05-20")
WORK_END = denv("WORK_END", "2027-09-20")
TRAVEL_DAYS = int(env("TRAVEL_DAYS", "7"))
WORK_LAST = WORK_END - timedelta(days=TRAVEL_DAYS)   # son çalışma günü
WORK_WEEKS = max(1.0, (WORK_LAST - WORK_START).days / 7)
LIVING_PER_WEEK = fenv("LIVING_PER_WEEK", 100)  # yemek, telefon, kişisel (housing hariç)
TRAVEL_COST = fenv("TRAVEL_COST", 3000)
PROGRAM_COST = fenv("PROGRAM_COST", 5000)
GOAL = fenv("GOAL", 9000)                      # 4 ayın sonunda cepte kalması istenen
SECOND_JOB_WAGE = fenv("SECOND_JOB_WAGE", 15)
DEFAULT_HOURS = fenv("DEFAULT_HOURS", 35)       # ilanda saat yazmıyorsa
STATE_TAX_DEFAULT = fenv("STATE_TAX_DEFAULT", 0.04)

CHECK_INTERVAL = int(env("CHECK_INTERVAL", "120"))
FULL_REFRESH_MIN = int(env("FULL_REFRESH_MIN", "15"))
DETAILS_PER_SCAN = int(env("DETAILS_PER_SCAN", "8"))    # tam taramada en fazla bu kadar işverenin ayrıntısı okunur
HEARTBEAT_HOUR = int(env("HEARTBEAT_HOUR", "10"))
STATE_FILE = env("STATE_FILE", "state.json")
SESSION_FILE = env("SESSION_FILE", "session.json")
HEADLESS = env("HEADLESS", "true").lower() != "false"
MAX_RUNTIME_MIN = int(env("MAX_RUNTIME_MIN", "0"))      # --loop: bu kadar dakika sonra düzgünce çık (0 = sınırsız)

# --- Otomatik başvuru
AUTO_APPLY = env("AUTO_APPLY", "true").lower() == "true"
APPLY_RETRY_MIN = int(env("APPLY_RETRY_MIN", "3"))       # başvuramadığı uygun ilanı listede durdukça bu aralıkla tekrar dener
APPLY_TRY_MAX = int(env("APPLY_TRY_MAX", "5"))           # bir ilana hesap başına en fazla bu kadar deneme
ACTIVE_CHECK_MIN = int(env("ACTIVE_CHECK_MIN", "10"))    # My Hosts aktif başvuru kontrolünü bu kadar dakika hatırla
COVER_LETTER = env("COVER_LETTER", (
    "Hello {host} team! My name is Ahmed and I am a computer engineering student at Istanbul Technical "
    "University in Turkey. I am applying for your {job} position because I would love to spend my "
    "summer in {town}, working hard in a lively seaside community and meeting people from all over the world.\n\n"
    "I previously worked at a pharmacy where I served customers every day, so I am used to being friendly, "
    "careful and responsible in a busy environment. I am detail-oriented, physically active (I train with my "
    "university swim club) and I take pride in doing every task properly, whether it is cleaning a room or "
    "helping a guest. I am reliable, punctual and happy to work weekends, holidays and flexible shifts.\n\n"
    "Through this cultural exchange I hope to improve my English, experience American summer traditions and "
    "share Turkish culture with my coworkers and guests. I am available from May 20 to mid-September. "
    "Thank you for considering my application!"))

COAST_RADIUS = int(env("COAST_RADIUS", "3000"))       # metre: kasaba merkezine bu mesafede deniz kıyısı var mı
NEARBY_RADIUS = int(env("NEARBY_RADIUS", "1500"))     # metre: kasaba merkezinin çevresinde iş yeri sayımı

BASE = "https://beacon.ciee.org"
LOGIN_URL = f"{BASE}/login/"
TR = timezone(timedelta(hours=3))
ERROR_REPEAT_HOURS = 3
FAST_RETRY_SEC = int(env("FAST_RETRY_SEC", "10"))
FAST_RETRY_COUNT = int(env("FAST_RETRY_COUNT", "30"))   # ~10-20 dk boyunca hızlı dene
SLOW_RETRY_SEC = int(env("SLOW_RETRY_SEC", "60"))       # sonrasında en fazla bu kadar bekle
ERROR_NOTIFY_AFTER = 5                                   # bu kadar üst üste hatadan sonra Telegram'a yaz


FULL_MSG = "ilan dolmuş (This job is no longer available)"


def log(*a):
    print(datetime.now(TR).strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


def esc(s):
    return html.escape(str(s or ""), quote=False)


def money(x):
    sign = "−" if x < 0 else ""
    return f"{sign}${abs(x):,.0f}"


# ------------------------------------------------------------------ Telegram

def tg(method, files=None, **payload):
    if not TG_TOKEN:
        return None
    try:
        url = f"https://api.telegram.org/bot{TG_TOKEN}/{method}"
        if files:
            r = requests.post(url, data=payload, files=files, timeout=60)
        else:
            r = requests.post(url, json=payload, timeout=payload.get("timeout", 0) + 20)
        data = r.json()
        if not data.get("ok"):
            log("Telegram hatası:", data.get("description"))
        return data
    except Exception as e:
        log("Telegram bağlantı hatası:", type(e).__name__)
        return None


def tg_send(text, chat_id=None):
    if not TG_TOKEN or not (chat_id or TG_CHAT):
        print("[telegram kapalı]\n" + text)
        return
    chunks, cur = [], ""
    for block in text.split("\n\n"):
        if len(cur) + len(block) + 2 > 3900:
            chunks.append(cur)
            cur = ""
        cur += block + "\n\n"
    if cur.strip():
        chunks.append(cur)
    for c in chunks:
        tg("sendMessage", chat_id=chat_id or TG_CHAT, text=c, parse_mode="HTML",
           disable_web_page_preview=True)
        time.sleep(0.4)


def tg_photo(path, caption):
    if TG_TOKEN and TG_CHAT and os.path.exists(path):
        with open(path, "rb") as f:
            tg("sendPhoto", files={"photo": f}, chat_id=TG_CHAT, caption=caption[:1000])


# ------------------------------------------------------------------ Durum

def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_state(state):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(tmp, STATE_FILE)


# ------------------------------------------------------------------ Para hesabı

NO_TAX_STATES = {"alaska", "florida", "nevada", "new hampshire", "south dakota", "tennessee",
                 "texas", "washington", "wyoming"}


def federal_tax(gross):
    """J-1 (nonresident) kaba federal vergi: standart indirim yok. 2026 dilimleri yaklaşık."""
    brackets = [(12_400, 0.10), (50_400, 0.12), (105_700, 0.22)]
    tax, prev = 0.0, 0.0
    for limit, rate in brackets:
        if gross > prev:
            tax += (min(gross, limit) - prev) * rate
        prev = limit
    if gross > prev:
        tax += (gross - prev) * 0.24
    return tax


def state_tax_rate(location):
    state = (location.split(",")[-1] if location else "").strip().lower()
    return 0.0 if state in NO_TAX_STATES else STATE_TAX_DEFAULT


def finance(job, host):
    weeks = job_window(host)[2]
    hours = job.get("hours") or DEFAULT_HOURS
    weekly = job.get("weekly_wage") or ((job["wage"] or 0) * hours)
    gross = weekly * weeks
    st_rate = state_tax_rate(host.get("location", ""))
    tax = federal_tax(gross) + gross * st_rate
    housing_w = (host.get("housing_per_week") or 0) + (host.get("utilities_per_week") or 0)
    housing = housing_w * weeks
    living = LIVING_PER_WEEK * weeks
    final = gross - tax - housing - living - TRAVEL_COST - PROGRAM_COST
    gap = GOAL - final
    second_hours = 0.0
    if gap > 0:
        marginal = 0.12 + st_rate
        second_hours = gap / max(weeks, 1) / (SECOND_JOB_WAGE * (1 - marginal))
    return {
        "weeks": weeks, "hours": hours, "hours_from_page": bool(job.get("hours")), "weekly": weekly,
        "gross": gross, "tax": tax, "housing_w": housing_w, "housing": housing,
        "living": living, "final": final, "gap": gap, "second_hours": second_hours,
    }


# ------------------------------------------------------------------ Çevredeki iş yerleri (OpenStreetMap)

OSM_HEADERS = {"User-Agent": "ciee-job-watcher/1.0 (personal, non-commercial)"}


def nearby_places(location):
    """Kasaba merkezinin NEARBY_RADIUS metre çevresindeki restoran/kafe, otel/motel ve dükkan sayısı,
    ayrıca COAST_RADIUS içinde deniz kıyısı olup olmadığı (coast; göl ve nehir sayılmaz).
    Ücretsiz OpenStreetMap servisleri (Nominatim + Overpass). Hata olursa None."""
    if not location:
        return None
    try:
        r = requests.get("https://nominatim.openstreetmap.org/search",
                         params={"q": f"{location}, USA", "format": "json", "limit": 1, "countrycodes": "us"},
                         headers=OSM_HEADERS, timeout=15)
        res = r.json()
        if not res:
            return None
        lat, lon = float(res[0]["lat"]), float(res[0]["lon"])
        a = f"around:{NEARBY_RADIUS},{lat},{lon}"
        q = (f'[out:json][timeout:25];'
             f'nwr({a})[amenity~"^(restaurant|cafe|fast_food|bar|pub|ice_cream|food_court)$"];out count;'
             f'nwr({a})[tourism~"^(hotel|motel|guest_house|hostel|resort)$"];out count;'
             f'nwr({a})[shop];out count;'
             f'way(around:{COAST_RADIUS},{lat},{lon})[natural=coastline];out count;')
        r = requests.post("https://overpass-api.de/api/interpreter", data={"data": q},
                          headers=OSM_HEADERS, timeout=40)
        counts = [int(e["tags"]["total"]) for e in r.json().get("elements", []) if e.get("type") == "count"]
        if len(counts) != 4:
            return None
        return {"food": counts[0], "hotels": counts[1], "shops": counts[2], "coast": counts[3]}
    except Exception as e:
        log("Harita verisi alınamadı:", type(e).__name__)
        return None


# ------------------------------------------------------------------ Sayfa ayrıştırma

WAGE_RE = re.compile(r"^\$\s*([\d.,]+)\s*/\s*h(ou)?r", re.I)
COMMUNITY_HEADERS = {
    "walking distance from worksite": "walk_work",
    "walking distance from housing": "walk_house",
    "in town, requires transportation": "needs_car",
}


def num(s):
    return float(s.replace(",", ""))


SECOND_JOB_RE = re.compile(r"second\s+jobs?|2nd\s+jobs?|second\s+employ\w*|additional\s+jobs?", re.I)
NEGATION_RE = re.compile(
    r"\b(no|not|never|nor|unfortunately|unlikely|unable|cannot|can't|cant|don't|doesn't|won't|isn't|"
    r"aren't|prohibit\w*|forbid\w*|not\s+allowed|not\s+permitted|not\s+possible|impossible|without)\b", re.I)
SECOND_JOB_FIELD_RE = re.compile(r"second\s+job\s+availab\w*\s*:?\s*\n?\s*([^\n]+)", re.I)


def parse_second_job(text):
    """İlandaki ikinci iş bilgisini okur.

    Dönüş: (field, positive, negative)
      field: CIEE'nin "Second Job Availability" alanı -> "yes" / "no" / "maybe" / None
      positive / negative: serbest metinde olumlu / olumsuz geçen cümle var mı
    """
    field = None
    m = SECOND_JOB_FIELD_RE.search(text)
    if m:
        val = m.group(1).strip().lower()
        if re.match(r"(no\b|not\b|unlikely|none)", val):
            field = "no"
        elif re.match(r"(yes\b|likely|possible|available)", val):
            field = "yes"
        else:
            field = "maybe"

    positive = negative = False
    # Cümle cümle bak: "no second jobs", "Unfortunately ... second job" gibi olumsuzları ayır
    for sent in re.split(r"(?<=[.!?])\s+|\n+", text):
        if not SECOND_JOB_RE.search(sent):
            continue
        if SECOND_JOB_FIELD_RE.match(sent.strip()) or re.fullmatch(
                r"\s*second\s+job\s+availab\w*\s*:?\s*", sent, re.I):
            continue  # alan satırı yukarıda işlendi
        if NEGATION_RE.search(sent):
            negative = True
        else:
            positive = True
    return field, positive, negative


MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december"]
TR_MONTHS = ["Oca", "Şub", "Mar", "Nis", "May", "Haz", "Tem", "Ağu", "Eyl", "Eki", "Kas", "Ara"]
MONTH_RE = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
            r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
DATE_RE = (rf"(\d{{4}}-\d{{1,2}}-\d{{1,2}}|\d{{1,2}}/\d{{1,2}}/\d{{2,4}}|"
           rf"{MONTH_RE}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s*\d{{4}})")
DATE_LABEL_RE = re.compile(
    rf"\b(earliest|latest)?\s*(start|arrival|begin\w*|end|departure|finish)\s*date\s*:?\s*\n?\s*{DATE_RE}", re.I)
DATE_HINT_RE = re.compile(
    rf"\b{MONTH_RE}\s+\d|\b(?:mid|early|late|end of|middle of|beginning of|first week of|last week of)"
    rf"[\s-]+{MONTH_RE}\b|labor day|memorial day", re.I)


def parse_date(s):
    s = s.strip().lower().replace(",", " ")
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(s.split()[0], fmt).date()
        except ValueError:
            pass
    m = re.match(r"([a-z]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?\s+(\d{4})", s)
    if m:
        mon = next((i for i, k in enumerate(MONTHS, 1) if k.startswith(m.group(1)[:3])), None)
        if mon:
            try:
                return date(int(m.group(3)), mon, int(m.group(2)))
            except ValueError:
                return None
    return None


def parse_dates(text):
    """İlandaki başlangıç/bitiş tarihleri + tarihten bahseden cümleler."""
    start = end = None
    for m in DATE_LABEL_RE.finditer(text):
        d = parse_date(m.group(3))
        if not d:
            continue
        kind, which = m.group(2).lower(), (m.group(1) or "").lower()
        if kind.startswith(("start", "arrival", "begin")):
            if which != "latest":
                start = d if start is None else min(start, d)
        elif which != "earliest":
            end = d if end is None else max(end, d)
    notes = []
    for sent in re.split(r"(?<=[.!?])\s+|\n+", text):
        sent = sent.strip(" o•-\t")
        if (re.search(r"\b(arriv\w*|start\w*|depart\w*|season|stay\w*|until|through|reduc\w*)\b", sent, re.I)
                and DATE_HINT_RE.search(sent) and 10 < len(sent) <= 220 and sent not in notes):
            notes.append(sent)
    if start or end:
        notes = []  # tarih zaten okundu, cümleleri tekrar gösterme
    return (start.isoformat() if start else None), (end.isoformat() if end else None), notes[:2]


def fmt_d(iso):
    d = date.fromisoformat(iso) if isinstance(iso, str) else iso
    return f"{d.day} {TR_MONTHS[d.month - 1]}"


def job_window(h):
    """Senin planınla ilanın tarihlerinin kesişimi -> (başlangıç, bitiş, hafta)."""
    s, e = WORK_START, WORK_LAST
    if h.get("date_start"):
        s = max(s, date.fromisoformat(h["date_start"]))
    if h.get("date_end"):
        e = min(e, date.fromisoformat(h["date_end"]))
    return s, e, max(0.0, (e - s).days / 7)


def date_fit(h):
    """(uyuyor_mu, açıklama). Tarih yazmıyorsa uyuyor_mu=None."""
    js, je = h.get("date_start"), h.get("date_end")
    if not js and not je:
        return None, f"İlanda tarih yok, sor (planın {fmt_d(WORK_START)}–{fmt_d(WORK_END)})"
    parts = []
    if js:
        parts.append(f"başlangıç {fmt_d(js)}")
    if je:
        parts.append(f"bitiş {fmt_d(je)}")
    lost = WORK_WEEKS - job_window(h)[2]
    ok = lost < 1
    return ok, ", ".join(parts) + (" → planına uyuyor" if ok else f" → planından ~{lost:.0f} hafta kısa")


def parse_host_text(text):
    """Pozisyonlar kapalıyken alınan sayfa metnini ayrıştırır."""
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    up = [l.upper() for l in lines]

    def idx(label):
        return next((i for i, l in enumerate(up) if label in l), None)

    jobs = []
    start = idx("AVAILABLE JOB INFORMATION")
    if start is not None:
        prev = None
        for l in lines[start + 1:]:
            if l.upper().startswith("CONTACT CIEE"):
                break
            m = WAGE_RE.match(l)
            if m and prev:
                jobs.append({"title": prev, "wage": num(m.group(1)), "wage_text": l,
                             "tips": "tip" in l.lower()})
                prev = None
            else:
                if prev:
                    jobs.append({"title": prev, "wage": None, "wage_text": "", "tips": False})
                prev = l
        if prev:
            jobs.append({"title": prev, "wage": None, "wage_text": "", "tips": False})

    community = {"walk_work": [], "walk_house": [], "needs_car": []}
    cs = idx("ABOUT THE COMMUNITY")
    if cs is not None:
        cur = None
        end = start if start is not None and start > cs else len(lines)
        for l in lines[cs + 1:end]:
            key = COMMUNITY_HEADERS.get(l.lower())
            if key:
                cur = key
            elif cur and l.lower() != "unavailable":
                community[cur].append(l)

    m = re.search(r"Nearest Major City:\s*(.+?)\s*\((Less than|Over|More than)\s*(\d+)\s*miles?\)", text, re.I)
    city = {"name": m.group(1), "near": m.group(2).lower().startswith("less"), "miles": m.group(3)} if m else None

    # Housing: ilk "Cost per week" konaklama, "Utilities costs: Yes" sonrası gelen faturalar
    housing = utilities = None
    m = re.search(r"Cost per week:\s*\$\s*([\d.,]+)", text, re.I)
    if m:
        housing = num(m.group(1))
    m = re.search(r"Utilities costs:\s*Yes\s*\n\s*Cost per week:\s*\$\s*([\d.,]+)", text, re.I)
    if m:
        utilities = num(m.group(1))
    housing_free = bool(re.search(r"required\s+to\s+pay\s+for\s+provided\s+housing\s*:?\s*\n?\s*no\b", text, re.I))
    if housing_free:
        housing = 0.0
        if re.search(r"utilities\s+costs?\s*:?\s*\n?\s*no\b", text, re.I):
            utilities = 0.0

    sj_field, sj_pos, sj_neg = parse_second_job(text)
    d_start, d_end, d_notes = parse_dates(text)
    m = re.search(r"maximum\s+occupancy\s+per\s+room\s*:?\s*\n?\s*(\d+)", text, re.I)
    max_occ = int(m.group(1)) if m else None

    return {
        "jobs": jobs,
        "community": community,
        "city": city,
        "housing_per_week": housing,
        "utilities_per_week": utilities,
        "housing_required": bool(re.search(r"required to stay in provided housing", text, re.I)),
        "alt_housing_ok": bool(re.search(r"may choose to find alternative housing", text, re.I)),
        "housing_free": housing_free,
        "date_start": d_start,
        "date_end": d_end,
        "date_notes": d_notes,
        "labor_day_cut": bool(re.search(r"after\s+labor\s+day[^.]*(reduc|cut|fewer|less)|"
                                        r"(reduc|cut|fewer|less)[^.]*after\s+labor\s+day", text, re.I)),
        "hire_groups": bool(re.search(r"hire\s+in\s+groups\s*:?\s*\n?\s*yes", text, re.I)),
        "max_occupancy": max_occ,
        "meals": bool(re.search(r"free meals?|staff meals?|meals? (are |is )?provided|meal plan\s*:?\s*\n?\s*(yes|available)",
                                text, re.I)),
        "no_cell": bool(re.search(r"no cell(ular)? (phone )?service|no cell signal", text, re.I)),
        "second_job_field": sj_field,
        "second_job_positive": sj_pos,
        "second_job_negative": sj_neg,
        "flexible": bool(re.search(r"flexible schedul", text, re.I)),
        "bikes": bool(re.search(r"bicycles? (are |is )?provided|\bbik(e|es|ing)\b", text, re.I)),
        "public_transport": bool(re.search(r"public transport|\bbus(es)?\b|shuttle|trolley", text, re.I)),
        "coastal_text": bool(COASTAL_RE.search(text)),
    }


def parse_job_details(text, title, next_title):
    """Pozisyon açıldıktan sonraki sayfa metninden o pozisyonun ayrıntıları."""
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    try:
        hdr = next(i for i, l in enumerate(lines) if "AVAILABLE JOB INFORMATION" in l.upper())
    except StopIteration:
        hdr = 0
    try:
        s = next(i for i in range(hdr, len(lines)) if lines[i] == title)
    except StopIteration:
        return {}
    e = len(lines)
    for i in range(s + 1, len(lines)):
        if (next_title and lines[i] == next_title) or lines[i].upper().startswith("CONTACT CIEE"):
            e = i
            break
    block = "\n".join(lines[s:e])
    out = {}
    m = re.search(r"Weekly Average Minimum Hours:\s*([\d.]+)", block, re.I)
    if m:
        out["hours"] = num(m.group(1))
    m = re.search(r"Weekly Estimated Wage:\s*\$\s*([\d.,]+)", block, re.I)
    if m:
        out["weekly_wage"] = num(m.group(1))
    m = re.search(r"Tips:\s*\$?\s*(.+)", block, re.I)
    if m:
        out["tips_text"] = m.group(1).strip()[:120]
    return out


def second_job_score(h):
    """İkinci iş puanı. Kurallar:
    - İşveren açıkça 'ikinci iş yok' diyorsa (CIEE alanı veya ilan metni) -> direkt 🔴
    - Yürüme mesafesinde hiçbir şey yoksa en fazla 🟡
    - 'Nearest Major City' işverenin beyanı, küçük kasaba da olabilir -> az ağırlık
    """
    score, why = 0, []
    field = h.get("second_job_field")
    negative = h.get("second_job_negative")
    positive = h.get("second_job_positive")
    # Eski kayıtlardan kalan alan (geçiş dönemi için)
    if field is None and positive is None and h.get("mentions_second_job"):
        positive = True

    if field == "no" or negative:
        reason = ("ilanda 'Second Job Availability: No'" if field == "no"
                  else "ilanda ikinci işe izin verilmediği yazıyor")
        return -10, "🔴 İkinci iş zor", [reason]

    city = h.get("city")
    if city:
        if city["near"]:
            score += 1
            why.append(f"şehir yakın ({city['name']}, <{city['miles']} mil)")
        else:
            score -= 2
            why.append(f"şehir uzak ({city['name']}, >{city['miles']} mil)")
    near = h.get("nearby")
    busy = False
    if near:
        total = near["food"] + near["hotels"] + near["shops"]
        desc = f"çevrede {near['food']} restoran/kafe, {near['hotels']} otel/motel, {near['shops']} dükkan"
        if total >= 60:
            score += 4
            busy = True
            why.append(desc + " (çok iş yeri)")
        elif total >= 25:
            score += 2
            busy = True
            why.append(desc)
        elif total >= 8:
            score += 1
            why.append(desc)
        else:
            score -= 1
            why.append(desc + " (az)")
    walk = set(h["community"]["walk_work"]) | set(h["community"]["walk_house"])
    if "Restaurants" in walk:
        score += 2
        why.append("yürüme mesafesinde restoranlar")
    if "Shopping Mall" in walk:
        score += 1
        why.append("yürüme mesafesinde AVM")
    if "Food Market" in walk:
        score += 1
    nothing_walkable = not walk and not busy   # harita kalabalık diyorsa işverenin eksik formuna takılma
    if nothing_walkable:
        score -= 1
        why.append("her şey araç gerektiriyor" if h["community"]["needs_car"]
                   else "yürüme mesafesinde bir şey yok")
    if field == "yes":
        score += 3
        why.append("ilanda ikinci iş mümkün yazıyor")
    elif positive:
        score += 3
        why.append("ilanda ikinci işten olumlu bahsediliyor")
    if h.get("flexible"):
        score += 1
        why.append("esnek saatler")
    if h.get("public_transport"):
        score += 1
        why.append("toplu taşıma/servis")
    if h.get("bikes"):
        score += 1
        why.append("bisiklet")
    if re.search(r"national park", f"{h['name']} {h['location']}", re.I):
        score -= 1
        why.append("milli park içinde")
    if nothing_walkable:
        score = min(score, 3)  # yürüyerek gidilecek yer yoksa en fazla 🟡
    label = "🟢 İkinci iş için uygun" if score >= 4 else "🟡 İkinci iş belki" if score >= 1 else "🔴 İkinci iş zor"
    return score, label, why


COASTAL_RE = re.compile(r"\b(beach\w*|ocean\w*|coast\w*|seaside|sea\s?shore|shore|boardwalk|island|"
                        r"gulf|atlantic|pacific|waterfront|bay)\b", re.I)
COASTAL_STATES = {"alabama", "alaska", "california", "connecticut", "delaware", "florida", "georgia", "hawaii",
                  "louisiana", "maine", "maryland", "massachusetts", "mississippi", "new hampshire",
                  "new jersey", "new york", "north carolina", "oregon", "rhode island", "south carolina",
                  "texas", "virginia", "washington"}


def is_coastal(h):
    """Okyanus/deniz kıyısında mı? (eyalet kıyıda olmalı + ilanda/isimde sahil kelimeleri)"""
    state = (h.get("location", "").split(",")[-1]).strip().lower()
    if state and state not in COASTAL_STATES:
        return False
    return bool(h.get("coastal_text") or COASTAL_RE.search(f"{h.get('name', '')} {h.get('location', '')}"))


def is_lively(h):
    """Canlı tatil yeri mi? Harita verisi yoksa yürüme mesafesindeki restoranlara bakılır."""
    near = h.get("nearby")
    if near:
        return near["food"] + near["hotels"] + near["shops"] >= LIVELY_MIN
    c = h.get("community") or {}
    return "Restaurants" in (c.get("walk_work") or []) + (c.get("walk_house") or [])


def auto_apply_match(job, h):
    """İstenen iş: deniz kenarında, canlı tatil yerinde, ikinci işe uygun housekeeping
    (ONLY_HOUSEKEEPING=false ise her pozisyon; EXCLUDE_KEYWORDS hariç).
    - Ünlü sahil (FAMOUS_PLACES): ilan 'ikinci iş yok' demiyorsa yeter -> harita beklemeden hemen başvurur.
    - Diğer yerler (ONLY_FAMOUS=false ise): haritada deniz kıyısı + canlı merkez + ikinci iş puanı 🟢 (≥4)."""
    if not is_target(job) or h.get("second_job_field") == "no" or h.get("second_job_negative"):
        return False
    if is_famous_place(h):
        return is_coastal(h)
    if ONLY_FAMOUS or not is_coastal(h):
        return False
    near = h.get("nearby")
    if near:
        if not near.get("coast"):
            return False      # göl/nehir kenarı (ya da eski kayıt: sonraki tam taramada yenilenir)
    elif not COASTAL_RE.search(f"{h.get('name', '')} {h.get('location', '')}"):
        return False          # harita yoksa işveren adı/konumu sahili açıkça göstermeli
    return is_lively(h) and second_job_score(h)[0] >= 4


def find_matches(h):
    """Kriterlere uyan pozisyonlar: önce housekeeping, sonra en çok kazandıran (başvuru ilkine yapılır)."""
    jobs = [j for j in h.get("jobs", []) if auto_apply_match(j, h)]
    return sorted(jobs, key=lambda j: (not is_housekeeping(j), -finance(j, h)["final"]))


def host_rank(h):
    """Birden fazla uygun ilan varsa başvuru sırası: housekeeping olan > ünlü sahil > ikinci iş puanı > kazanç."""
    best = max((finance(j, h)["final"] for j in h.get("jobs", [])), default=0)
    hk = any(is_housekeeping(j) for j in find_matches(h))
    return (not hk, not is_famous_place(h), -second_job_score(h)[0], -best)


def priority(h):
    """Aynı anda çok ilan düşerse önce bakılacaklar: ünlü sahil > sahil eyaleti > diğerleri."""
    state = (h.get("location", "").split(",")[-1]).strip().lower()
    if is_famous_place(h):
        return 0
    if COASTAL_RE.search(f"{h.get('name', '')} {h.get('location', '')}"):
        return 1
    return 2 if state in COASTAL_STATES else 3


def is_famous_place(h):
    s = f"{h.get('name', '')} {h.get('location', '')}".lower()
    # Kelime sınırı: "destin" -> "destination" ile karışmasın
    return any(all(re.search(rf"(?<![a-z]){re.escape(x.strip())}(?![a-z])", s) for x in p.split("|"))
               for p in FAMOUS_PLACES)


def is_housekeeping(job):
    return any(k in job["title"].lower() for k in TARGET_KEYWORDS)


def is_target(job):
    """Başvurulabilir pozisyon: housekeeping olmalı (ONLY_HOUSEKEEPING), EXCLUDE_KEYWORDS elenir."""
    if ONLY_HOUSEKEEPING and not is_housekeeping(job):
        return False
    return not any(k in job["title"].lower() for k in EXCLUDE_KEYWORDS)


def has_target(h):
    """Ayrıntıları okunmaya değer mi?"""
    if NOTIFY_MODE == "housekeeping" and any(is_housekeeping(j) for j in h.get("jobs", [])):
        return True
    return is_coastal(h) and any(is_target(j) for j in h.get("jobs", []))


def shown_jobs(jobs, h):
    """Mesajda/listede gösterilecek pozisyonlar (NOTIFY_MODE'a göre)."""
    if NOTIFY_MODE == "all":
        return list(jobs)
    if NOTIFY_MODE == "housekeeping":
        return [j for j in jobs if is_housekeeping(j)]
    return [j for j in jobs if auto_apply_match(j, h)]


def pick_positions(labels, job_title):
    """Başvuru penceresinde işaretlenecek kutuların sıraları: seçilen pozisyon (housekeeping ise benzerleri de)."""
    def n(x):
        return re.sub(r"[^a-z0-9]", "", x.lower())
    t = n(job_title)
    picked = [i for i, l in enumerate(labels) if n(l) == t]
    if not picked:
        picked = [i for i, l in enumerate(labels) if n(l) and (t in n(l) or n(l) in t)][:1]
    if is_housekeeping({"title": job_title}):
        picked += [i for i, l in enumerate(labels) if i not in picked and is_housekeeping({"title": l})]
    if not picked and len(labels) == 1 and is_target({"title": labels[0]}):
        picked = [0]
    return picked


def fill_letter(letter, host, town, job_title):
    """{host}, {town}, {job} doldurur. Mektupta sabit 'housekeeping position' yazıyorsa
    onu da başvurulan pozisyona çevirir (GitHub'daki mektupları değiştirmek gerekmez)."""
    job = re.sub(r"\([^)]*\)|\b20\d\d\b|\bsummer\b|\bpositions?\b", " ", job_title, flags=re.I)
    job = re.sub(r"\s+", " ", job).strip(" -–—,/") or "open"
    if not is_housekeeping({"title": job_title}):
        letter = re.sub(r"\bhousekeep(?:ing|er)(?=\s+(?:position|job|role)\b)", lambda m: job, letter, flags=re.I)
    return letter.replace("{host}", host).replace("{town}", town).replace("{job}", job)


# ------------------------------------------------------------------ Mesaj

def fmt_job(job, h):
    f = finance(job, h)
    icon = "🧹" if is_housekeeping(job) else "💼"
    lines = [f"{icon} <b>{esc(job['title'])}</b>"]
    wage = f"${job['wage']:.2f}/saat" if job["wage"] else "ücret yazmıyor"
    tips = " + bahşiş" if job.get("tips") else ""
    hrs = f"en az {f['hours']:.0f} saat/hafta" if f["hours_from_page"] else f"~{f['hours']:.0f} saat/hafta (varsayım)"
    lines.append(f"💵 {wage}{tips} · {hrs} → <b>~{money(f['weekly'])}/hafta</b>")
    if f["housing_w"]:
        util = f" (faturalar dahil)" if h.get("utilities_per_week") else ""
        lines.append(f"🏠 Housing {money(f['housing_w'])}/hafta{util}")
    elif h.get("housing_free"):
        lines.append("🏠 Housing ücretsiz")
    else:
        lines.append("🏠 Housing ücreti yazmıyor")
    lines.append(
        f"📊 {f['weeks']:.1f} hafta: {money(f['gross'])} − vergi {money(f['tax'])} − housing {money(f['housing'])}"
        f" − yaşam {money(f['living'])} − travel {money(TRAVEL_COST)} − program {money(PROGRAM_COST)}"
        f" = <b>{money(f['final'])}</b>")
    if f["gap"] <= 0:
        lines.append(f"✅ Hedefi ({money(GOAL)}) tek işle geçiyor (+{money(-f['gap'])})")
    else:
        total = f["hours"] + f["second_hours"]
        warn = " ⚠️ gerçekçi değil" if total > 70 else ""
        lines.append(f"❌ Hedefe {money(f['gap'])} eksik → haftada ~{f['second_hours']:.0f} saat ikinci iş "
                     f"(${SECOND_JOB_WAGE:.0f}/saat) lazım, toplam ~{total:.0f} saat/hafta{warn}")
    return "\n".join(lines)


def decision(h, jobs):
    """Bildirimin en üstündeki 3 satırlık hızlı karar."""
    if not jobs:
        return None
    rows = [(finance(j, h), j) for j in jobs]
    f, best = max(rows, key=lambda r: r[0]["final"])
    score = second_job_score(h)[0]
    final = f["final"]
    ok_dates, date_msg = date_fit(h)

    if final >= 0:
        icon, verdict = "✅", "Başvur"
    elif final >= -1000 or score >= 4:
        icon, verdict = "⚠️", "Düşün"
    else:
        icon, verdict = "❌", "Başvurma"
    if ok_dates is False and verdict == "Başvur":
        icon, verdict = "⚠️", "Düşün"

    sj = "🟢" if score >= 4 else "🟡" if score >= 1 else "🔴"
    bora = []
    if h.get("hire_groups"):
        bora.append("grup alıyor")
    if h.get("max_occupancy") == 1:
        bora.append("tek kişilik odalar")
    elif h.get("max_occupancy"):
        bora.append(f"odada en fazla {h['max_occupancy']} kişi")

    pros, cons = [], []
    if h.get("housing_free"):
        pros.append("housing ücretsiz")
    if h.get("meals"):
        pros.append("yemek veriliyor")
    if f["weekly"] >= 800:
        pros.append(f"haftalık ~{money(f['weekly'])}")
    if score >= 4:
        pros.append("ikinci iş mümkün")
    if ok_dates is False:
        cons.append("tarihler kısa")
    if score < 1:
        cons.append("ikinci iş yok")
    if h.get("no_cell"):
        cons.append("telefon çekmiyor")
    if h.get("labor_day_cut"):
        cons.append("Labor Day sonrası saat düşüyor")
    if f["housing_w"] >= 150:
        cons.append(f"housing pahalı ({money(f['housing_w'])}/hafta)")
    if f["weekly"] < 600:
        cons.append(f"haftalık düşük (~{money(f['weekly'])})")

    title = f" — {esc(best['title'])}" if len(jobs) > 1 else ""
    lines = [
        f"{icon} <b>{verdict}</b>{title}",
        f"Yıl sonu (program+travel düşülmüş): <b>{money(final)}</b> · İkinci iş: {sj} · "
        f"Bora: {esc(', '.join(bora)) or 'belirsiz'}",
        f"📅 {esc(date_msg)}",
    ]
    pc = []
    if pros:
        pc.append("👍 " + esc(", ".join(pros[:2])))
    if cons:
        pc.append("👎 " + esc(", ".join(cons[:2])))
    if pc:
        lines.append(" · ".join(pc))
    return "\n".join(lines)


def fmt_host(h, jobs=None, title=""):
    jobs = h.get("jobs", []) if jobs is None else jobs
    _, label, why = second_job_score(h)
    out = []
    if title:
        out.append(title)
    dec = decision(h, jobs)
    if dec:
        out[-1:] = [(out[-1] + "\n" + dec) if out else dec]
    out.append(f"🏢 <b>{esc(h['name'])}</b>\n📍 {esc(h['location'])}")
    out += [fmt_job(j, h) for j in jobs] or ["(pozisyon bilgisi yok)"]
    if h.get("date_notes"):
        out.append("📅 İlanda: " + " / ".join(f"<i>{esc(n)}</i>" for n in h["date_notes"]))
    extra = []
    if h.get("housing_required"):
        extra.append("verilen housing'de kalmak zorunlu")
    elif h.get("alt_housing_ok"):
        extra.append("başka yerde kalabilirsin")
    out.append(label + (f"\n<i>{esc(', '.join(why + extra))}</i>" if why or extra else ""))
    out.append(f'🔗 <a href="{esc(h["url"])}">İlanı aç</a>')
    return "\n\n".join(out[:2]) + "\n\n" + "\n\n".join(out[2:])


# ------------------------------------------------------------------ My Hosts ayrıştırma

def norm_host(s):
    s = re.sub(r"^\s*the\s+", "", (s or "").lower())
    return re.sub(r"[^a-z0-9]", "", s)


def same_host(a, b):
    a, b = norm_host(a), norm_host(b)
    return bool(a and b) and (a in b or b in a)


def was_applied(name, seen):
    """Bu işverene daha önce başvurulmuş mu? (aynı ad ya da biri diğerini içeriyor; çok kısa adlar hariç)"""
    a = norm_host(name)
    for x in map(norm_host, seen):
        if a and x and (a == x or (min(len(a), len(x)) >= 8 and (a in x or x in a))):
            return True
    return False


def parse_inactive(text):
    """My Hosts'ta INACTIVE APPLICATIONS altındaki (geri çekilen/reddedilen) işveren adları; bölüm kapalıysa boş."""
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    start = next((i for i, l in enumerate(lines) if re.search(r"INACTIVE APPLICATIONS", l, re.I)), None)
    out = []
    for l in lines[start + 1:] if start is not None else []:
        if re.search(r"CONTACT CIEE", l, re.I):
            break
        if "," not in l and len(l) >= 3:
            out.append(l)
    return out


def parse_my_hosts(text):
    """My Hosts sayfasında ACTIVE PLACEMENT APPLICATIONS altındaki işveren adları."""
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    start = next((i for i, l in enumerate(lines)
                  if re.match(r"^[-–—+\s]*ACTIVE PLACEMENT APPLICATIONS", l, re.I)), None)
    if start is None:
        return []
    names = []
    for l in lines[start + 1:]:
        if re.search(r"INACTIVE APPLICATIONS|CONTACT CIEE", l, re.I):
            break
        if "," in l or len(l) < 3 or l.lower() == "spotlight":
            continue  # "Seeley Lake, Montana" gibi konum satırları
        names.append(l)
    return names


def parse_placements(text):
    """Placements sayfasında Active sekmesindeki 'PRIMARY PLACEMENT: X' satırları."""
    out = []
    for m in re.finditer(r"(?:PRIMARY|SECONDARY|ALTERNATE)?\s*PLACEMENT:\s*([^\n]+)", text, re.I):
        n = m.group(1).strip()
        if n and not re.match(r"options?$", n, re.I):
            out.append(n)
    return out


# ------------------------------------------------------------------ Tarayıcı

class Scraper:
    def __init__(self, pw, username=None, password=None, session_file=None, cover_letter=None, key="me"):
        self.pw = pw
        self.username = username or USERNAME
        self.password = password or PASSWORD
        self.session_file = session_file or SESSION_FILE
        self.cover_letter = cover_letter or COVER_LETTER
        self.key = key
        self.shot_path = f"apply_{key}.png"
        self.pid = None                 # bu hesabın participant numarası (URL'lerde geçer)
        self.browser = self.ctx = self.page = None
        self.started = 0
        self.logins = 0
        self.last_note = ""
        self.last_positions = []
        self.last_inactive = []

    def start(self):
        self.close()
        self.browser = self.pw.chromium.launch(headless=HEADLESS, args=["--disable-dev-shm-usage"])
        kw = dict(viewport={"width": 1280, "height": 900},
                  user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"))
        if os.path.exists(self.session_file):
            kw["storage_state"] = self.session_file
        self.ctx = self.browser.new_context(**kw)
        self.ctx.route("**/*", lambda r: r.abort()
                       if r.request.resource_type in ("image", "media", "font") else r.continue_())
        self.page = self.ctx.new_page()
        self.started = time.time()

    def close(self):
        try:
            if self.ctx:
                self.ctx.storage_state(path=self.session_file)
        except Exception:
            pass
        try:
            if self.browser:
                self.browser.close()
        except Exception:
            pass
        self.browser = self.ctx = self.page = None

    def dismiss_banner(self):
        try:
            b = self.page.get_by_text("Agree and Dismiss", exact=False).first
            if b.is_visible(timeout=800):
                b.click()
        except Exception:
            pass

    def on_login_page(self):
        try:
            return "/login" in self.page.url or self.page.locator("input[type=password]").first.is_visible(timeout=1500)
        except Exception:
            return False

    def login(self):
        log("Giriş yapılıyor")
        p = self.page
        p.goto(LOGIN_URL, wait_until="domcontentloaded")
        self.dismiss_banner()
        pw = p.locator("input[type=password]").first
        pw.wait_for(state="visible", timeout=30_000)
        try:
            user = p.get_by_label(re.compile("user ?name", re.I)).first
            user.wait_for(state="visible", timeout=3_000)
        except PWTimeout:
            user = p.locator("input:not([type=password]):not([type=hidden]):not([type=checkbox])").first
        user.fill(self.username)
        pw.fill(self.password)
        try:
            p.get_by_role("button", name=re.compile(r"log ?in", re.I)).first.click()
        except Exception:
            pw.press("Enter")
        if not self.login_done():
            raise RuntimeError("CIEE sitesi yavaş: giriş tamamlanamadı, tekrar deneyeceğim.")
        self.logins += 1
        self.ctx.storage_state(path=self.session_file)

    def login_done(self):
        """Girişin bitmesini bekler. Site 'Logging in...'de takılırsa (oturum aslında açılmış olabilir)
        ana sayfayı yeniden açıp bakar; böylece şifre boşuna tekrar gönderilmez."""
        p = self.page
        ready = """() => /CIEE Connect/i.test(document.body.innerText)"""
        wrong = re.compile(r"(invalid|incorrect|wrong)[^.\n]{0,40}(user|password|login|credential)|"
                           r"(password|user ?name|credentials?)[^.\n]{0,30}(invalid|incorrect|not match)", re.I)
        for wait in (25_000, 30_000, 30_000):
            try:
                p.wait_for_function(ready, timeout=wait)
                return True
            except PWTimeout:
                pass
            try:
                if wrong.search(p.inner_text("body")):
                    raise RuntimeError("Giriş başarısız: site kullanıcı adı veya şifreyi kabul etmedi.")
                log("Giriş takıldı, ana sayfa yeniden açılıyor")
                p.goto(BASE + "/", wait_until="domcontentloaded")
            except PWTimeout:
                pass
        return False

    def go_home(self):
        p = self.page
        p.goto(BASE + "/", wait_until="domcontentloaded")
        try:
            p.wait_for_function("""() => document.querySelector('input[type=password]') ||
                                         /CIEE Connect/i.test(document.body.innerText)""", timeout=30_000)
        except PWTimeout:
            pass
        if self.on_login_page():
            self.login()
        self.dismiss_banner()

    def list_hosts(self):
        self.go_home()
        p = self.page
        p.get_by_role("button", name=re.compile("CIEE Connect", re.I)).first.click()
        # Sayfa ya ilan listesiyle ("Find a Host") ya da başvurularla ("My Hosts") açılır
        p.wait_for_function("""() => /\\(\\s*\\d+\\s+match/i.test(document.body.innerText) ||
                                     /My Hosts|Active Placement Applications/i.test(document.body.innerText)""",
                            timeout=45_000)
        time.sleep(1.5)
        self.ensure_find_mode()
        last = -1
        for _ in range(40):
            n = p.locator('a[href*="host-profile"]').count()
            if n == last:
                break
            last = n
            p.mouse.wheel(0, 20_000)
            time.sleep(1.0)
        m = re.search(r"\(\s*(\d+)\s+match", p.inner_text("body"), re.I)
        total = int(m.group(1)) if m else -1

        hosts = {}
        links = p.locator('a[href*="host-profile"]')
        for i in range(links.count()):
            a = links.nth(i)
            href = a.get_attribute("href") or ""
            mm = re.search(r"/host-profile/(\d+)", href)
            if not mm or mm.group(1) in hosts:
                continue
            lines = [l.strip() for l in a.inner_text().split("\n")
                     if l.strip() and l.strip().lower() != "spotlight"]
            path = href.split("?")[0]
            hosts[mm.group(1)] = {
                "name": lines[0].title() if lines else f"Host {mm.group(1)}",
                "location": lines[1] if len(lines) > 1 else "",
                "url": BASE + path if path.startswith("/") else path,
            }
        if total >= 0 and len(hosts) < total:
            log(f"Uyarı: {total} eşleşme var, {len(hosts)} işveren okunabildi")
        return hosts

    def ensure_find_mode(self):
        """Başvuru yaptıktan sonra Connect 'My Hosts' modunda açılabiliyor; 'Find a Host'a geç."""
        p = self.page
        if re.search(r"\(\s*\d+\s+match", p.inner_text("body"), re.I):
            return  # zaten ilan listesi açık
        log("Mod 'My Hosts', 'Find a Host'a geçiliyor")
        opened = False
        for sel in ('button:has-text("My Hosts")', 'button:has-text("SELECT A MODE")',
                    'button:has-text("Select a mode")'):
            loc = p.locator(sel).first
            try:
                if loc.count() and loc.is_visible(timeout=1000):
                    loc.click()
                    opened = True
                    break
            except Exception:
                continue
        if not opened:
            p.get_by_text("My Hosts", exact=True).first.click()
        time.sleep(0.8)
        p.get_by_text("Find a Host", exact=True).last.click()
        p.wait_for_function("() => /\\(\\s*\\d+\\s+match/i.test(document.body.innerText)", timeout=30_000)
        time.sleep(1.0)

    def host_details(self, url, with_jobs=True):
        p = self.page
        p.goto(url, wait_until="domcontentloaded")
        try:
            p.get_by_text("AVAILABLE JOB INFORMATION", exact=False).first.wait_for(timeout=30_000)
        except PWTimeout:
            if self.on_login_page():
                self.login()
                p.goto(url, wait_until="domcontentloaded")
                p.get_by_text("AVAILABLE JOB INFORMATION", exact=False).first.wait_for(timeout=30_000)
        time.sleep(0.8)
        info = parse_host_text(p.inner_text("body"))
        if with_jobs:
            self.job_details(info)
        return info

    def job_details(self, info, url=None):
        """Her pozisyona tıklayıp saat/haftalık ücret ayrıntısını okur (başvurudan SONRA yapılabilir)."""
        p = self.page
        if url and (p.url or "").split("#")[0] != url:
            p.goto(url, wait_until="domcontentloaded")
            p.get_by_text("AVAILABLE JOB INFORMATION", exact=False).first.wait_for(timeout=30_000)
            time.sleep(0.8)
        titles = [j["title"] for j in info["jobs"]]
        for i, job in enumerate(info["jobs"]):
            try:
                cands = p.get_by_text(job["title"], exact=True).all()
                target = next((c for c in reversed(cands) if c.is_visible()), None)
                if target is None:
                    raise RuntimeError("görünür pozisyon başlığı yok")
                target.click(timeout=5_000)
                time.sleep(1.2)
                nxt = titles[i + 1] if i + 1 < len(titles) else None
                job.update(parse_job_details(p.inner_text("body"), job["title"], nxt))
                job["detailed"] = True
            except Exception as e:
                log("Pozisyon ayrıntısı okunamadı:", type(e).__name__)

    # --- Hesap numarası ve My Hosts

    def ensure_started(self):
        if self.page is None:
            self.start()

    def get_pid(self):
        """Bu hesabın participant numarası. İlan linkleri buna göre yeniden yazılır
        (Ahmed'in linkini Bora'nın hesabında açmamak için)."""
        if self.pid:
            return self.pid
        self.ensure_started()
        p = self.page
        pat = re.compile(r"/participant/(\d+)(?:/|$|\?)")

        def found():
            m = pat.search(p.url or "")
            if not m:
                try:
                    hrefs = p.eval_on_selector_all("a[href*='/participant/']", "els => els.map(e => e.href)")
                    m = next((pat.search(h) for h in hrefs if pat.search(h)), None)
                except Exception:
                    m = None
            return m.group(1) if m else None

        steps = [self._pid_home, self._pid_connect,
                 lambda: self._pid_mode("My Hosts"), lambda: self._pid_mode("Find a Host")]
        pid = found()
        for step in steps:
            if pid:
                break
            try:
                step()
            except Exception as e:
                log("Hesap numarası adımı olmadı:", type(e).__name__)
            pid = found()
        if not pid:
            raise RuntimeError("Hesap numarası (participant) bulunamadı")
        self.pid = pid
        log(f"Hesap numarası bulundu ({self.key})")
        return pid

    def _pid_home(self):
        self.go_home()

    def _pid_connect(self):
        self.page.get_by_role("button", name=re.compile("CIEE Connect", re.I)).first.click(timeout=10_000)
        time.sleep(3)

    def _pid_mode(self, mode):
        """CIEE Connect'te 'SELECT A MODE' menüsünden mod seçer; seçince adres /participant/<no>/... olur."""
        p = self.page
        if "connect" not in (p.url or "").lower():
            self._pid_connect()
        sel = p.locator("select:visible")
        if sel.count():
            try:
                sel.first.select_option(label=mode)
            except Exception:
                sel.first.select_option(label=re.compile(mode, re.I))
        else:
            opened = False
            for loc in (p.locator('button:has-text("SELECT A MODE")'), p.locator('button:has-text("Select a mode")'),
                        p.get_by_text(re.compile(r"^\s*select a mode\s*$", re.I)),
                        p.locator('button:has-text("My Hosts")'), p.locator('button:has-text("Find a Host")')):
                try:
                    if loc.count() and loc.first.is_visible(timeout=1000):
                        loc.first.click()
                        opened = True
                        break
                except Exception:
                    continue
            if not opened:
                return
            time.sleep(0.8)
            p.get_by_text(mode, exact=True).last.click(timeout=5_000)
        try:
            p.wait_for_url(re.compile(r"/participant/\d+"), timeout=15_000)
        except Exception:
            time.sleep(3)

    def local_url(self, url):
        return re.sub(r"/participant/\d+/", f"/participant/{self.get_pid()}/", url)

    def open_inactive(self):
        """Kapalı duran INACTIVE APPLICATIONS bölümünü tıklayıp açar, içindeki işveren adlarını okur."""
        p = self.page
        heads = p.get_by_text(re.compile(r"INACTIVE APPLICATIONS", re.I))
        for i in reversed(range(min(heads.count(), 4))):
            try:
                if not heads.nth(i).is_visible():
                    continue
                heads.nth(i).click(timeout=3000)
                for _ in range(8):                 # kartlar sonradan yüklenebiliyor
                    time.sleep(0.5)
                    names = parse_inactive(p.inner_text("body"))
                    if names:
                        time.sleep(1)
                        return parse_inactive(p.inner_text("body")) or names
            except Exception as e:
                log("Inactive bölümü açılamadı:", type(e).__name__)
        log("Inactive bölümünde başvuru okunamadı (boş olabilir)")
        return []

    def active_apps(self):
        """My Hosts > ACTIVE PLACEMENT APPLICATIONS'taki işverenler (+ Placements sayfasındaki Active sekmesi).
        Boş liste = aktif başvuru yok."""
        self.ensure_started()
        pid = self.get_pid()
        p = self.page
        url = f"{BASE}/participant/{pid}/connect/my-hosts?mode=myhosts"
        wait_js = """() => document.querySelector('input[type=password]') ||
                           /INACTIVE APPLICATIONS|ACTIVE PLACEMENT APPLICATIONS/i.test(document.body.innerText)"""
        p.goto(url, wait_until="domcontentloaded")
        p.wait_for_function(wait_js, timeout=40_000)
        if self.on_login_page():
            self.login()
            p.goto(url, wait_until="domcontentloaded")
            p.wait_for_function(wait_js, timeout=40_000)
        time.sleep(2.5)  # kartlar sonradan yüklenebiliyor
        body = p.inner_text("body")
        names = parse_my_hosts(body)
        self.last_inactive = parse_inactive(body) or self.open_inactive()
        # İkinci kaynak: Placements sayfası (Active sekmesi, "PRIMARY PLACEMENT: X  Status: On Review")
        try:
            p.goto(f"{BASE}/participant/{pid}/placements", wait_until="domcontentloaded")
            p.get_by_text("PLACEMENT OPTIONS", exact=False).first.wait_for(timeout=20_000)
            time.sleep(1.5)
            for n in parse_placements(p.inner_text("body")):
                if not any(same_host(n, x) for x in names):
                    names.append(n)
        except Exception:
            pass
        return names

    # --- Başvuru

    def apply(self, url, job_title, host_name="", location=""):
        """CIEE başvuru akışı: 'Apply Now' -> 'APPLYING <işveren>' penceresi -> pozisyon kutucuğu +
        Personal Note (min 100 karakter) -> penceredeki 'Apply Now'.
        Dönüş: ("sent" | "fail", açıklama). "sent" = pencere hatasız kapandı; GERÇEK sonuç My Hosts'tan doğrulanır."""
        self.ensure_started()
        p = self.page
        url = self.local_url(url)
        if (p.url or "").split("#")[0] != url:      # zaten ilan sayfasındaysak tekrar yükleme (hız)
            p.goto(url, wait_until="domcontentloaded")
        try:
            p.get_by_text("AVAILABLE JOB INFORMATION", exact=False).first.wait_for(timeout=40_000)
        except PWTimeout:
            if self.on_login_page():
                self.login()
                p.goto(url, wait_until="domcontentloaded")
                p.get_by_text("AVAILABLE JOB INFORMATION", exact=False).first.wait_for(timeout=40_000)
            else:
                self.shot(self.shot_path)
                return "fail", "ilan sayfası açılmadı (ilan kalkmış olabilir)"
        time.sleep(0.6)
        self.dismiss_banner()
        self.last_note, self.last_positions = "", []

        apply_re = re.compile(r"^\s*apply\s*now\s*$", re.I)
        btn = None
        for loc in (p.get_by_role("button", name=apply_re), p.get_by_role("link", name=apply_re),
                    p.get_by_text(apply_re)):
            try:
                if loc.count() and loc.first.is_visible(timeout=1000):
                    btn = loc.first
                    break
            except Exception:
                continue
        if btn is None:
            self.shot(self.shot_path)
            return "fail", "'Apply Now' butonu yok (ilan dolmuş olabilir)"
        btn.click()

        # Ya başvuru penceresi ya da "This job is no longer available" hatası gelir
        try:
            p.wait_for_function("""() => /no longer available/i.test(document.body.innerText) ||
                [...document.querySelectorAll('*')].some(e => e.childElementCount === 0 &&
                    /^\\s*applying\\s*$/i.test(e.textContent) && e.offsetParent !== null)""", timeout=15_000)
        except PWTimeout:
            self.shot(self.shot_path)
            return "fail", "başvuru penceresi açılmadı"
        if re.search(r"no longer available", p.inner_text("body"), re.I):
            self.shot(self.shot_path)
            return "fail", FULL_MSG
        time.sleep(0.6)
        modal = p.locator(".modal-dialog:visible, .modal-content:visible, [role=dialog]:visible").last
        if not modal.count():
            modal = p.locator("body")
        if re.search(r"withdraw|already applied|active application|replace your", modal.inner_text(), re.I):
            self.shot(self.shot_path)
            self._cancel(modal)
            return "fail", "pencerede başka bir başvurunun geri çekileceğine dair uyarı var, dokunmadım"

        # Pozisyon kutucukları: sadece seçilen pozisyon
        checked, labels = [], []
        boxes = modal.locator("input[type=checkbox]")
        for i in range(boxes.count()):
            try:
                labels.append(boxes.nth(i).evaluate(
                    "e => ((e.closest('label') || e.parentElement || e).innerText || '').trim()"))
            except Exception:
                labels.append("")
        for i in pick_positions(labels, job_title):
            cb = boxes.nth(i)
            try:
                if not cb.is_checked():
                    try:
                        cb.check(timeout=3000)
                    except Exception:
                        cb.evaluate("e => e.click()")
                if cb.is_checked():
                    checked.append(labels[i])
            except Exception:
                continue
        if not checked:
            self.shot(self.shot_path)
            self._cancel(modal)
            return "fail", f"pencerede pozisyon kutusu bulunamadı ({job_title})"

        # Personal Note: fill + gerçek tuş vuruşu (sitenin doğrulaması tuş olaylarını dinliyor olabilir)
        town = (location.split(",")[0] or location).strip() or "your area"
        greet = re.sub(r"^\s*the\s+", "", host_name or "", flags=re.I).strip() or "Hiring"
        note = fill_letter(self.cover_letter, greet, town, job_title)
        self.last_note, self.last_positions = note, checked
        ta = modal.locator("textarea").first
        if not ta.count():
            self.shot(self.shot_path)
            self._cancel(modal)
            return "fail", "Personal Note kutusu bulunamadı"
        ta.click()
        ta.fill(note)
        ta.press("End")
        ta.type(" ")
        ta.press("Backspace")
        ta.evaluate("e => { e.dispatchEvent(new Event('input', {bubbles:true}));"
                    " e.dispatchEvent(new Event('change', {bubbles:true})); e.blur(); }")
        time.sleep(0.5)

        # Penceredeki Apply Now: aktifleşmesini bekle
        submit = modal.get_by_role("button", name=apply_re).last
        if not submit.count():
            self.shot(self.shot_path)
            self._cancel(modal)
            return "fail", "penceredeki 'Apply Now' bulunamadı"
        for _ in range(20):
            try:
                if submit.is_enabled():
                    break
            except Exception:
                pass
            time.sleep(0.25)
        else:
            self.shot(self.shot_path)
            self._cancel(modal)
            return "fail", "penceredeki 'Apply Now' pasif kaldı (form kabul etmedi)"
        submit.click()

        for i in range(25):
            time.sleep(1)
            try:
                still_open = p.get_by_text(re.compile(r"^\s*applying\s*$", re.I)).first.is_visible(timeout=300)
            except Exception:
                still_open = False
            if not still_open:
                time.sleep(1.5)
                self.shot(self.shot_path)
                return "sent", f"işaretlenen: {', '.join(checked)}"
            if i >= 3:
                try:
                    if re.search(r"is required|minimum \d+ characters|at least \d+ selection", modal.inner_text(), re.I):
                        self.shot(self.shot_path)
                        self._cancel(modal)
                        return "fail", "form kabul edilmedi (zorunlu alan uyarısı)"
                except Exception:
                    pass
        self.shot(self.shot_path)
        self._cancel(modal)
        return "fail", "Apply Now'a basıldı ama pencere kapanmadı"

    def _cancel(self, modal):
        try:
            modal.get_by_role("button", name=re.compile(r"^\s*cancel\s*$", re.I)).first.click(timeout=2000)
        except Exception:
            pass

    def shot(self, path):
        try:
            self.page.screenshot(path=path, full_page=False)
        except Exception:
            pass

    def debug_dump(self):
        try:
            self.page.screenshot(path="debug.png", full_page=False)
        except Exception:
            pass


# ------------------------------------------------------------------ Bot

class Bot:
    def __init__(self, scraper):
        self.s = scraper
        self.extra = {}                                 # ek hesapların tarayıcıları (buddy, friend)
        self.pool = ThreadPoolExecutor(max_workers=1)   # harita sorguları arka planda (OSM: sırayla)
        self.slow_pool = ThreadPoolExecutor(max_workers=1)   # eski ilanların haritası (yenileri bekletmesin)
        self.futs = {}
        self.state = load_state()
        self.state.setdefault("hosts", {})
        self.errors_in_row = self.state.get("errors_in_row", 0)

    def check(self):
        first_run = not self.state.get("initialized")
        old = self.state["hosts"]
        listed = self.s.list_hosts()
        do_full = first_run or time.time() - self.state.get("last_full", 0) > FULL_REFRESH_MIN * 60

        # 1) Önce YENİ işverenler (ünlü sahiller önce): sayfayı oku -> uygunsa HEMEN başvur ->
        #    sonra pozisyon ayrıntıları + harita -> bildir
        hosts = {}
        waiting = self.buddy_targets(max_age=None)      # Bora'nın beklediği işyeri en önce
        new_ids = sorted((hid for hid in listed if hid not in old),
                         key=lambda i: (not was_applied(listed[i].get("name"), waiting), priority(listed[i])))
        for hid in new_ids:                       # listeden kalkıp tekrar düşen ilan: deneme haklarını sıfırla
            for a in self.state.get("acc", {}).values():
                if hid not in a.get("applied", {}):
                    a.get("tries", {}).pop(hid, None)
                    a.get("fail", {}).pop(hid, None)
        for hid in new_ids:                       # harita sorgularını şimdiden arka planda başlat (sadece sahiller)
            if NOTIFY_MODE == "all" or priority(listed[hid]) <= 2:
                self.nearby_start(listed[hid]["location"])
        for hid in new_ids:
            h = listed[hid]
            h.update(self.s.host_details(h["url"], with_jobs=False))
            pre = {}
            if not first_run:
                if not ONLY_FAMOUS and is_coastal(h) and not is_famous_place(h):   # ünlü olmayan sahilde 🟢 puanı için harita lazım
                    h["nearby"] = self.nearby_get(h["location"], timeout=15)
                pre[hid] = self.fast_apply(hid, h)
            if NOTIFY_MODE == "all" or has_target(h):
                try:
                    self.s.job_details(h, self.s.local_url(h["url"]))
                except Exception as e:
                    log("Pozisyon ayrıntıları alınamadı:", type(e).__name__)
                h["nearby"] = self.nearby_get(h["location"], timeout=30)
            hosts[hid] = h
            if not first_run:
                self.notify_changes(old, {hid: h}, pre)

        # 2) Sonra eski işverenler (tam taramada yeni pozisyon var mı diye tekrar okunur)
        refreshed, detail_left = {}, DETAILS_PER_SCAN
        for hid, h in listed.items():
            if hid in hosts:
                continue
            if not do_full:
                merged = dict(old[hid])
                merged.update(h)
                merged["nearby"] = self.nearby_ready(merged.get("location")) or merged.get("nearby")
                hosts[hid] = merged
            else:
                self.poll_commands()          # tarama sürerken de Telegram komutlarına cevap ver
                h.update(self.s.host_details(h["url"], with_jobs=False))
                if NOTIFY_MODE == "all" or has_target(h):
                    # Ayrıntısı daha önce okunmuş pozisyonları tekrar okuma; kalanları taramalara yay (hız)
                    known = {j["title"]: j for j in old[hid].get("jobs", []) if j.get("detailed") or j.get("hours")}
                    h["jobs"] = [{**known.get(j["title"], {}), **j} for j in h["jobs"]]
                    if detail_left > 0 and any(j["title"] not in known for j in h["jobs"]):
                        detail_left -= 1
                        try:
                            self.s.job_details(h, self.s.local_url(h["url"]))
                        except Exception as e:
                            log("Pozisyon ayrıntıları alınamadı:", type(e).__name__)
                    self.nearby_start(h["location"], self.slow_pool)
                    h["nearby"] = self.nearby_ready(h["location"]) or old[hid].get("nearby")
                hosts[hid] = refreshed[hid] = h
                time.sleep(random.uniform(0.3, 0.8))
        if do_full:
            self.state["last_full"] = time.time()

        if first_run:
            self.announce_start(hosts)
        else:
            if refreshed:
                self.notify_changes(old, refreshed)
            self.retry_applies(hosts)

        if self.state.get("last_error_sent"):
            tg_send("✅ Bot tekrar düzgün çalışıyor.")
        for k in ("last_error", "last_error_sent"):
            self.state.pop(k, None)
        self.state.update(hosts=hosts, initialized=True, errors_in_row=0,
                          last_success=datetime.now(TR).isoformat(timespec="seconds"))
        self.errors_in_row = 0
        save_state(self.state)
        log(f"Kontrol tamam: {len(hosts)} işveren{' (tam tarama)' if do_full else ''}")

    def nearby_ready(self, location):
        """Harita verisi hazırsa döndürür, hiç beklemez."""
        cache = self.state.setdefault("nearby_cache", {})
        fut = self.futs.get(location)
        if fut is not None and fut.done():
            self.futs.pop(location, None)
            if fut.exception() is None and fut.result():
                cache[location] = fut.result()
        res = cache.get(location)
        return res if res and "coast" in res else None

    def nearby_start(self, location, pool=None):
        cache = self.state.setdefault("nearby_cache", {})
        if location and "coast" not in cache.get(location, {}) and location not in self.futs:
            self.futs[location] = (pool or self.pool).submit(nearby_places, location)

    def nearby_get(self, location, timeout=30):
        cache = self.state.setdefault("nearby_cache", {})
        if "coast" in cache.get(location, {}):   # eski kayıtlarda deniz bilgisi yok: yeniden çek
            return cache[location]
        fut = self.futs.get(location)
        if fut is None:
            return self.nearby(location)
        try:
            res = fut.result(timeout=timeout)
        except FutTimeout:
            return None
        except Exception:
            res = None
        self.futs.pop(location, None)
        if res is not None:
            cache[location] = res
        return res

    def fast_apply(self, hid, h):
        """Yeni ilan için bildirimden ÖNCE başvuru. Dönüş: (satırlar, ekran görüntüleri) ya da None."""
        matches = find_matches(h)
        if not matches and not was_applied(h.get("name"), self.buddy_targets(max_age=None)):
            return None
        if not AUTO_APPLY or self.state.get("auto_apply_off"):
            return ["Kriterlerine uyuyor ama otomatik başvuru kapalı → <b>HEMEN ELLE BAŞVUR!</b>"], []
        lines, shots, _ = self.apply_all(hid, h, matches)
        if not matches and not lines:
            return None
        return lines, shots

    def nearby(self, location):
        """Harita verisini konum başına bir kez çeker, sonra hatırlar."""
        cache = self.state.setdefault("nearby_cache", {})
        if "coast" in cache.get(location, {}):   # eski kayıtlarda deniz bilgisi yok: yeniden çek
            return cache[location]
        res = nearby_places(location)
        if res is not None:
            cache[location] = res
        return res

    # ------------------------------------------------------------ Hesaplar ve aktif başvuru takibi

    def accounts(self):
        """Başvuru yapan hesaplar (APPLY_ACCOUNTS): sıra Ahmed, Bora, arkadaş. Her hesap birbirinden bağımsız."""
        accs = []
        if "me" in APPLY_ACCOUNTS:
            accs.append(("me", "Sen", self.s))
        extras = [("buddy", BUDDY_NAME, BUDDY_USERNAME, BUDDY_PASSWORD, BUDDY_SESSION_FILE, BUDDY_COVER_LETTER),
                  ("friend", FRIEND_NAME, FRIEND_USERNAME, FRIEND_PASSWORD, FRIEND_SESSION_FILE, FRIEND_COVER_LETTER)]
        for key, who, user, pw, sess, letter in extras:
            if key in APPLY_ACCOUNTS and user and pw and letter:
                if key not in self.extra:
                    self.extra[key] = Scraper(self.s.pw, user, pw, sess, letter, key=key)
                accs.append((key, who, self.extra[key]))
        return accs

    def close_extra(self):
        for sc in self.extra.values():
            sc.close()

    def acc(self, key):
        a = self.state.setdefault("acc", {}).setdefault(key, {})
        for k in ("applied", "fail", "tries"):
            a.setdefault(k, {})
        return a

    def active(self, key, sc, force=False):
        """Hesabın aktif başvuruları (işveren adları). ACTIVE_CHECK_MIN dakika önbellekli.
        Kontrol edilemezse None (bilinmiyor)."""
        a = self.acc(key)
        cached = a.get("active")
        if not force and cached and time.time() - cached.get("time", 0) < ACTIVE_CHECK_MIN * 60:
            return cached["names"]
        try:
            names = sc.active_apps()
        except Exception as e:
            log(f"Aktif başvuru kontrolü olmadı ({key}):", type(e).__name__)
            a["active_err"] = f"{type(e).__name__}: {str(e).splitlines()[0][:150] if str(e) else ''}"
            sc.shot(f"active_{key}.png")
            save_state(self.state)
            try:
                sc.start()      # bozuk oturumu tazele
            except Exception:
                pass
            return cached["names"] if cached else None
        a["active"] = {"names": names, "time": time.time()}
        # Elle yapılanlar dahil görülen her başvuru kalıcı hatırlanır: geri çekilirse tekrar başvurulmaz
        seen = a.setdefault("seen", [])
        for n in names + list(sc.last_inactive):
            if n not in seen:
                seen.append(n)
        for v in a["applied"].values():
            # Geri çekilen/reddedilen başvuru aktif sayılmaz; kaydı kalır, yani aynı ilana tekrar başvurulmaz
            v["status"] = "ok" if any(same_host(v.get("name", ""), n) for n in names) else "ended"
        a.pop("active_err", None)
        save_state(self.state)
        log(f"Aktif başvuru ({key}):", len(names))
        return names

    def refresh_active(self):
        for key, _, sc in self.accounts():
            self.active(key, sc, force=True)

    def buddy_targets(self, max_age=ACTIVE_CHECK_MIN * 60):
        """Ahmed'in aktif başvurusu olup Bora'nın hiç başvurmadığı işyerleri. Doluysa Bora sadece bunlara başvurur.
        max_age: Ahmed'in My Hosts bilgisi bu kadar saniyeden eskiyse yeniden bak (None = hiç bakma, hafızadaki)."""
        if not BUDDY_FOLLOW or not any(k == "buddy" for k, _, _ in self.accounts()):
            return []
        c = self.acc("me").get("active")
        if max_age is not None and (not c or time.time() - c.get("time", 0) >= max_age):
            names = self.active("me", self.s, force=True)
        else:
            names = c["names"] if c else []
        b = self.acc("buddy")
        past = (b.get("seen", []) + (b.get("active") or {}).get("names", [])
                + [v.get("name", "") for v in b["applied"].values()])
        return [n for n in names or [] if not was_applied(n, past)]

    def follow_job(self, h):
        """Bora'nın beklediği işyerinde başvuracağı pozisyon: Ahmed'inkiyle aynı; bilinmiyorsa/yoksa en uygunu."""
        jobs = h.get("jobs", [])
        mine = [v.get("job") for v in self.acc("me")["applied"].values()
                if v.get("status") == "ok" and was_applied(h.get("name"), [v.get("name", "")])]
        same = [j for j in jobs if j["title"] in mine]
        if same:
            return same[0]
        ok = [j for j in jobs if not any(k in j["title"].lower() for k in EXCLUDE_KEYWORDS)]
        return min(ok, default=None, key=lambda j: (
            not (BUDDY_FOLLOW_JOB and BUDDY_FOLLOW_JOB in j["title"].lower()),
            not is_housekeeping(j), -finance(j, h)["final"]))

    def job_for(self, key, h, matches, targets):
        """Bu hesap bu ilanda hangi pozisyona başvursun? Dönüş: (pozisyon ya da None, bekleme kuralıyla mı)"""
        if key == "buddy" and targets:
            return (self.follow_job(h), True) if was_applied(h.get("name"), targets) else (None, False)
        return (matches[0] if matches else None), False

    def ok_count(self, key):
        return sum(1 for v in self.acc(key)["applied"].values() if v.get("status") == "ok")

    def pre_check(self, key, who, h, hid, sc, follow=False):
        """Başvurmadan önceki kontroller. None = başvur; değilse (durum, satır)."""
        a = self.acc(key)
        w = esc(who)
        if hid in a["applied"] or a["tries"].get(hid, 0) >= APPLY_TRY_MAX:
            return "done", ""
        if key == "buddy" and not follow and BUDDY_ONLY and not any(b in h.get("name", "").lower() for b in BUDDY_ONLY):
            return "done", ""     # Bora sadece BUDDY_ONLY listesindeki işverenlere başvurur (sessizce geç)
        if key == "friend" and FRIEND_ONLY and not any(b in h.get("name", "").lower() for b in FRIEND_ONLY):
            return "done", ""
        if key in ("me", "buddy") and not follow and any(b in h.get("name", "").lower() for b in SKIP_HOSTS):
            return "done", ""     # başvurusu geri çekilen işveren: tekrar başvurma
        if "seen" not in a and (self.active(key, sc, force=True) is None or "seen" not in a):
            return "skip", ""     # geçmiş başvurular henüz okunamadı: geri çekilene yanlışlıkla başvurma, sonra dene
        cached = a.get("active")
        past = a["seen"] + [v.get("name", "") for v in a["applied"].values()]
        if was_applied(h["name"], past) and not (
                cached and any(same_host(h["name"], n) for n in cached["names"])):
            return "done", ""     # daha önce başvurulmuş, artık aktif değil (geri çekildi/reddedildi)
        if cached and not cached["names"]:
            names = []        # son kontrolde aktif başvuru yoktu: hız için tekrar bakmadan dene
        else:
            # aktif başvuru görünüyor: az önce geri çekilmiş olabilir, 2 dk'dan eskiyse yeniden bak
            names = self.active(key, sc, force=bool(cached) and time.time() - cached.get("time", 0) > 120)
        if names:
            if any(same_host(h["name"], n) for n in names):
                a["applied"][hid] = {"name": h["name"], "job": "?", "status": "ok",
                                     "time": datetime.now(TR).isoformat(timespec="seconds")}
                save_state(self.state)
                return "done", f"✅ <b>{w}</b>: bu ilana zaten aktif başvurun var"
            return "skip", f"⏭ <b>{w}</b>: aktif başvurun var ({esc(names[0])}), atladım"
        return None

    def submit(self, key, sc, hid, h, job, follow=False):
        a = self.acc(key)
        a["tries"][hid] = a["tries"].get(hid, 0) + 1
        t = time.time()
        try:
            status, info = sc.apply(h["url"], job["title"], h.get("name", ""), h.get("location", ""))
        except Exception as e:
            status, info = "fail", f"hata: {type(e).__name__}"
            sc.shot(sc.shot_path)
            try:
                sc.start()
            except Exception:
                pass
        log(f"Başvuru ({key}): {status} {info} ({time.time() - t:.0f} sn)")
        if status == "fail" and info == FULL_MSG:
            a["tries"][hid] = max(0, a["tries"][hid] - 1)   # ilan dolu: hak yeme, tekrar düşerse dene
        elif follow and status == "fail" and "Apply Now' butonu yok" in info:
            a["tries"][hid] = max(0, a["tries"][hid] - 1)   # beklenen işyeri: yer açılana kadar denemeye devam
        if status == "fail" and "Apply Now' butonu yok" in info:
            self.active(key, sc, force=True)   # elle başvurmuş olabilirsin: önbelleği tazele
        return status, info

    def finish(self, key, who, sc, hid, h, job, status, info):
        """Gönderilen başvuruyu My Hosts'ta doğrular, Telegram satırını hazırlar."""
        a = self.acc(key)
        w = esc(who)
        ok = False
        if status == "sent":
            for i in range(3):
                names = self.active(key, sc, force=True)
                if names and any(same_host(h["name"], n) for n in names):
                    ok = True
                    break
                if i < 2:
                    time.sleep(4)
        shot = sc.shot_path if os.path.exists(sc.shot_path) else None
        if ok:
            a["applied"][hid] = {"name": h["name"], "job": job["title"], "status": "ok",
                                 "time": datetime.now(TR).isoformat(timespec="seconds")}
            a["fail"].pop(hid, None)
            save_state(self.state)
            note = sc.last_note
            pos = ", ".join(sc.last_positions or [])
            line = (f"✅ <b>{w}: BAŞVURU YAPILDI</b> ({esc(job['title'])}) – My Hosts'ta Active görünüyor"
                    + (f"\n📝 Yazılan (pozisyon: {esc(pos)})\n<blockquote expandable>{esc(note)}</blockquote>"
                       if note else ""))
            return "ok", line, shot
        a["fail"][hid] = time.time()
        save_state(self.state)
        left = APPLY_TRY_MAX - a["tries"].get(hid, 0)
        if status == "sent":
            info = "pencere kapandı ama My Hosts'ta Active görünmüyor"
        if info == FULL_MSG:
            more = " İlan tekrar açılırsa yine deneyeceğim."
        else:
            more = (f" {APPLY_RETRY_MIN} dk sonra tekrar deneyeceğim ({left} hak kaldı)." if left > 0
                    else " Artık denemiyorum.")
        line = f"❌ <b>{w}: başvuru olmadı</b> – {esc(info)}.{more} <b>Uygunsa HEMEN ELLE BAŞVUR!</b>"
        return "fail", line, shot

    def try_apply(self, key, who, sc, hid, h, job, follow=False):
        """Tek hesap: kontrol -> başvur -> doğrula. Dönüş: (durum, satır, ekran görüntüsü)"""
        r = self.pre_check(key, who, h, hid, sc, follow)
        if r:
            return r[0], r[1], None
        status, info = self.submit(key, sc, hid, h, job, follow)
        return self.finish(key, who, sc, hid, h, job, status, info)

    def apply_all(self, hid, h, jobs, loud=True):
        """Hız için: önce sırayla iki hesapla da başvuruyu GÖNDERİR (Ahmed, sonra Bora),
        doğrulamayı (My Hosts) ikisi de gönderildikten sonra yapar.
        Son bilinen durumda aktif başvurusu olan hesap EN SONA alınır: onun My Hosts kontrolü
        (önbellek eskiyse ~10 sn) diğer hesabın başvurusunu geciktirmesin."""
        targets = self.buddy_targets(max_age=None)
        lines, shots, results, sent = [], [], {}, []
        accs = sorted(self.accounts(), key=lambda x: bool((self.acc(x[0]).get("active") or {}).get("names")))
        for key, who, sc in accs:
            job, follow = self.job_for(key, h, jobs, targets)
            if job is None and key == "buddy" and targets and jobs:
                targets = self.buddy_targets(max_age=120)      # Ahmed az önce geri çekmiş olabilir
                job, follow = self.job_for(key, h, jobs, targets)
                if job is None:
                    lines.append(f"⏳ <b>{esc(who)}</b>: sadece {esc(', '.join(targets))} ilanını bekliyor, atladım")
            if job is None:
                continue
            r = self.pre_check(key, who, h, hid, sc, follow)
            if r:
                results[key] = r[0]
                if r[1]:
                    lines.append(r[1])
                continue
            status, info = self.submit(key, sc, hid, h, job, follow)
            sent.append((key, who, sc, job, status, info))
        for key, who, sc, job, status, info in sent:
            st, line, shot = self.finish(key, who, sc, hid, h, job, status, info)
            results[key] = st
            lines.append(line)
            if shot:
                shots.append((shot, f"{who}: başvuru sonrası sayfa"))
        return lines, shots, results

    def send_shots(self, shots):
        for path, cap in shots:
            if os.path.exists(path):
                tg_photo(path, cap)
                os.remove(path)

    def notify_changes(self, old, hosts, pre=None):
        for hid, h in hosts.items():
            prev = old.get(hid)
            prev_titles = {j["title"] for j in prev["jobs"]} if prev else set()
            new_jobs = [j for j in h.get("jobs", []) if j["title"] not in prev_titles]
            if prev is not None and not new_jobs:
                continue
            all_new = new_jobs if prev is not None else h.get("jobs", [])
            applied_now = bool(pre and pre.get(hid))
            if not applied_now:
                if NOTIFY_MODE == "housekeeping" and not any(is_housekeeping(j) for j in all_new):
                    continue          # housekeeping yok: mesaj atma
                if NOTIFY_MODE == "apply" and not [j for j in all_new if auto_apply_match(j, h)]:
                    continue          # kriterlere uymuyor: mesaj atma
            score = second_job_score(h)[0]
            fits = any(auto_apply_match(j, h) for j in all_new)
            if fits and score >= 4:
                head = "🔥🔥 <b>SAHİL TATİL YERİ + İKİNCİ İŞE UYGUN!</b>"
            elif fits:
                head = "🏖 <b>Sahil tatil yerinde yeni ilan!</b>"
            elif prev is None:
                head = "🆕 <b>Yeni işveren!</b>"
            else:
                head = "➕ <b>Yeni pozisyon!</b>"
            shots = []
            matches = [j for j in find_matches(h) if j in new_jobs]
            if pre is not None and hid in pre:
                if pre[hid]:
                    lines, shots = pre[hid]
                    head = "🤖 " + "\n🤖 ".join(lines) + "\n" + head
            elif matches:
                if not AUTO_APPLY or self.state.get("auto_apply_off"):
                    head = "🤖 Kriterlerine uyuyor ama otomatik başvuru kapalı → <b>HEMEN ELLE BAŞVUR!</b>\n" + head
                else:
                    lines, shots, _ = self.apply_all(hid, h, matches)
                    if lines:
                        head = "🤖 " + "\n🤖 ".join(lines) + "\n" + head
            tg_send(fmt_host(h, shown_jobs(all_new, h) or all_new, head))
            self.send_shots(shots)

    def retry_applies(self, hosts):
        """Listede duran ama henüz başvurulamamış uygun ilanlara sessizce tekrar dener.
        Aktif başvurusu olan hesap önbellekten pas geçilir (her döngüde siteye yük bindirmez)."""
        if not AUTO_APPLY or self.state.get("auto_apply_off"):
            return
        targets = self.buddy_targets()
        if targets != self.state.get("buddy_waiting", []):
            self.state["buddy_waiting"] = targets
            if targets:
                tg_send(f"⏳ <b>{esc(BUDDY_NAME)}</b> artık sadece şu işyerine başvuracak, ilan gelene kadar bekliyor: "
                        f"<b>{esc(', '.join(targets))}</b>")
            else:
                tg_send(f"▶️ <b>{esc(BUDDY_NAME)}</b> için bekleme bitti.")
        for hid, h in sorted(hosts.items(), key=lambda x: (not was_applied(x[1].get("name"), targets), host_rank(x[1]))):
            matches = find_matches(h)
            if not matches and not was_applied(h.get("name"), targets):
                continue
            lines, shots = [], []
            for key, who, sc in self.accounts():
                job, follow = self.job_for(key, h, matches, targets)
                if job is None:
                    continue
                a = self.acc(key)
                if hid in a["applied"] or a["tries"].get(hid, 0) >= APPLY_TRY_MAX:
                    continue
                if time.time() - a["fail"].get(hid, 0) < APPLY_RETRY_MIN * 60:
                    continue
                cached = a.get("active")
                if (cached and cached["names"] and time.time() - cached.get("time", 0) < ACTIVE_CHECK_MIN * 60):
                    continue  # aktif başvurusu var, önbellek tazelenene kadar bekle
                st, line, shot = self.try_apply(key, who, sc, hid, h, job, follow)
                last_try = a["tries"].get(hid, 0) >= APPLY_TRY_MAX
                if st == "ok" or (st == "fail" and last_try):
                    lines.append(line)
                    if shot:
                        shots.append((shot, f"{who}: başvuru sonrası sayfa"))
                elif shot and os.path.exists(shot):
                    os.remove(shot)
            if lines:
                tg_send(fmt_host(h, matches or h["jobs"], "🤖 <b>Tekrar deneme sonucu</b>\n🤖 " + "\n🤖 ".join(lines)))
                self.send_shots(shots)

    def status_lines(self):
        out = []
        for key, who, _ in self.accounts():
            a = self.acc(key)
            c = a.get("active")
            if c is None:
                act = "henüz kontrol edilmedi"
            elif c["names"]:
                act = "Active: " + ", ".join(c["names"])
            else:
                act = "aktif başvuru yok"
            when = datetime.fromtimestamp(c["time"], TR).strftime("%H:%M") if c else "-"
            out.append(f"👤 {esc(who)}: {esc(act)} (kontrol {when}) · aktif otomatik {self.ok_count(key)}"
                       + (f" · sadece: {esc(', '.join(BUDDY_ONLY))}" if key == "buddy" and BUDDY_ONLY else "")
                       + (f" · sadece: {esc(', '.join(FRIEND_ONLY))}" if key == "friend" and FRIEND_ONLY else ""))
        if not out:
            out.append("⚠️ Başvuru yapan hesap yok (APPLY_ACCOUNTS / hesap bilgilerini kontrol et)")
        waiting = self.buddy_targets(max_age=None)
        if waiting:
            out.append(f"⏳ {esc(BUDDY_NAME)} sadece şunu bekliyor: {esc(', '.join(waiting))}")
        for key, who, _ in self.accounts():
            a = self.acc(key)
            past = [n for n in a.get("seen", []) if n not in (a.get("active") or {}).get("names", [])]
            if past:
                out.append(f"🚫 {esc(who)} tekrar başvurmayacak: {esc(', '.join(past[-15:]))}")
            if a.get("active_err"):
                out.append(f"   ⚠️ {esc(who)} son kontrol hatası: <code>{esc(a['active_err'])}</code>")
        return "\n" + "\n".join(out)

    def announce_start(self, hosts):
        n_jobs = sum(len(h.get("jobs", [])) for h in hosts.values())
        tg_send(f"✅ <b>CIEE botu çalışıyor!</b>\nŞu an {len(hosts)} işveren, {n_jobs} pozisyon var.\n"
                f"Hesap varsayımları: {fmt_d(WORK_START)}–{fmt_d(WORK_END)} "
                f"(~{WORK_WEEKS:.0f} hafta çalışma + {TRAVEL_DAYS} gün travel), yaşam {money(LIVING_PER_WEEK)}/hafta, "
                f"travel {money(TRAVEL_COST)}, program {money(PROGRAM_COST)}, hedef {money(GOAL)}.\n"
                f"Komutlar: /durum /aktif /liste /hepsi")
        for h in hosts.values():
            jobs = shown_jobs(h.get("jobs", []), h)
            if jobs:
                tg_send(fmt_host(h, jobs))

    def handle_error(self, e):
        self.errors_in_row += 1
        err = f"{type(e).__name__}: {str(e)[:300]}"
        log("HATA:", type(e).__name__)  # loglar herkese açık olabilir: ayrıntı sadece Telegram'a
        self.s.debug_dump()
        now = time.time()
        if (self.errors_in_row >= ERROR_NOTIFY_AFTER or "Giriş başarısız" in err) and (
                self.state.get("last_error") != err or now - self.state.get("last_error_sent", 0) > ERROR_REPEAT_HOURS * 3600):
            tg_send(f"⚠️ <b>CIEE botu hata verdi</b> ({self.errors_in_row}. kez üst üste)\n<code>{esc(err)}</code>")
            tg_photo("debug.png", "Botun hata anında gördüğü sayfa")
            self.state["last_error_sent"] = now
            self.state["last_error"] = err
        self.state["errors_in_row"] = self.errors_in_row
        save_state(self.state)

    # --- Telegram komutları
    def handle_command(self, text, chat_id):
        cmd = text.strip().split()[0].split("@")[0].lower()
        hosts = self.state.get("hosts", {})
        if cmd == "/durum":
            n_jobs = sum(len(h.get("jobs", [])) for h in hosts.values())
            tg_send(f"🤖 Son başarılı kontrol: {esc(self.state.get('last_success', '-'))}\n"
                    f"İşveren: {len(hosts)} · Pozisyon: {n_jobs}\n"
                    f"Otomatik başvuru: {'kapalı' if (self.state.get('auto_apply_off') or not AUTO_APPLY) else 'açık'}"
                    + self.status_lines()
                    + (f"\n⚠️ Son hata: <code>{esc(self.state['last_error'])}</code>"
                       if self.state.get("last_error") else ""), chat_id=chat_id)
        elif cmd == "/liste":
            rows = [(finance(j, h)["final"], j, h) for h in hosts.values() for j in shown_jobs(h.get("jobs", []), h)]
            if not rows:
                tg_send("Şu an kriterlerine uyan pozisyon yok.", chat_id=chat_id)
                return
            rows.sort(key=lambda r: -r[0])
            lines = ["📋 <b>Kriterlerine uyan pozisyonlar</b> (4 ay sonu tahmini, en iyiden)\n"
                     if NOTIFY_MODE != "all" else "📋 <b>Tüm pozisyonlar</b> (4 ay sonu tahmini, en iyiden)\n"]
            for final, j, h in rows[:40]:
                mark = "🧹" if is_housekeeping(j) else "💼"
                ok = "✅" if final >= GOAL else "❌"
                lines.append(f"{ok} {mark} {esc(j['title'])} — {esc(h['name'])}, {esc(h['location'])}: "
                             f"<b>{money(final)}</b>")
            tg_send("\n".join(lines), chat_id=chat_id)
        elif cmd == "/aktif":
            tg_send("🔎 My Hosts kontrol ediliyor...", chat_id=chat_id)
            for key, _, _ in self.accounts():
                if os.path.exists(f"active_{key}.png"):
                    os.remove(f"active_{key}.png")
            self.refresh_active()
            tg_send("📋 <b>Aktif başvurular</b>" + self.status_lines(), chat_id=chat_id)
            for key, who, _ in self.accounts():
                p = f"active_{key}.png"
                if os.path.exists(p):
                    tg_photo(p, f"{who}: My Hosts kontrolünde botun gördüğü sayfa")
                    os.remove(p)
        elif cmd == "/otomatik_kapat":
            self.state["auto_apply_off"] = True
            save_state(self.state)
            tg_send("🤖 Otomatik başvuru kapatıldı. Açmak için /otomatik_ac", chat_id=chat_id)
        elif cmd == "/otomatik_ac":
            self.state.pop("auto_apply_off", None)
            save_state(self.state)
            tg_send("🤖 Otomatik başvuru açık." + self.status_lines(), chat_id=chat_id)
        elif cmd == "/hepsi":
            for h in hosts.values():
                jobs = shown_jobs(h.get("jobs", []), h)
                if jobs:
                    tg_send(fmt_host(h, jobs), chat_id=chat_id)
            if not hosts:
                tg_send("Henüz veri yok.", chat_id=chat_id)
        elif cmd in ("/start", "/yardim", "/help"):
            tg_send("/durum – bot çalışıyor mu\n/liste – kriterlerine uyan pozisyonlar, 4 ay sonu tahminine göre\n"
                    "/hepsi – uyan ilanlar ayrıntılı\n/otomatik_kapat, /otomatik_ac – otomatik başvuru\n"
                    "/aktif – başvuru yapan hesapların My Hosts'unu şimdi kontrol et",
                    chat_id=chat_id)

    def poll_commands(self, timeout=0):
        if not TG_TOKEN:
            return
        data = tg("getUpdates", offset=self.state.get("tg_offset", 0) + 1, timeout=timeout,
                  allowed_updates=["message"])
        if not data or not data.get("ok"):
            return
        for u in data.get("result", []):
            self.state["tg_offset"] = u["update_id"]
            msg = u.get("message") or {}
            chat_id = str(msg.get("chat", {}).get("id", ""))
            text = msg.get("text", "")
            if chat_id == str(TG_CHAT) and text.startswith("/"):
                try:
                    self.handle_command(text, chat_id)
                except Exception as e:
                    log("Komut hatası:", type(e).__name__)
        save_state(self.state)

    def heartbeat(self):
        now = datetime.now(TR)
        today = now.strftime("%Y-%m-%d")
        if now.hour >= HEARTBEAT_HOUR and self.state.get("heartbeat") != today and self.state.get("initialized"):
            hosts = self.state["hosts"]
            n = sum(len(h.get("jobs", [])) for h in hosts.values())
            tg_send(f"☀️ Günaydın! Bot çalışıyor: {len(hosts)} işveren, {n} pozisyon. Sıralama için /liste")
            self.state["heartbeat"] = today
            save_state(self.state)


# ------------------------------------------------------------------ Giriş noktaları

def run_once():
    with sync_playwright() as pw:
        s = Scraper(pw)
        bot = Bot(s)
        bot.poll_commands()
        s.start()
        try:
            bot.check()
            bot.refresh_active()
            bot.heartbeat()
        except Exception as e:
            bot.handle_error(e)
        finally:
            s.close()
            bot.close_extra()
        bot.poll_commands()


def run_loop():
    log(f"Sürekli mod: ~{CHECK_INTERVAL}s aralıkla")
    deadline = time.time() + MAX_RUNTIME_MIN * 60 if MAX_RUNTIME_MIN else None
    with sync_playwright() as pw:
        s = Scraper(pw)
        bot = Bot(s)
        s.start()
        active_checked = False
        while deadline is None or time.time() < deadline:
            try:
                if time.time() - s.started > 6 * 3600 or (bot.errors_in_row and bot.errors_in_row % 3 == 0):
                    s.start()
                    bot.close_extra()
                bot.poll_commands()         # /otomatik_kapat başvurudan ÖNCE işlensin
                bot.check()
                if not active_checked:      # açılışta bir kez iki hesabın My Hosts'una bak
                    bot.refresh_active()
                    active_checked = True
                bot.heartbeat()
                wait = CHECK_INTERVAL * random.uniform(0.75, 1.25)
            except KeyboardInterrupt:
                break
            except Exception as e:
                bot.handle_error(e)
                # Site çöktüğünde (ilanlar ilk açıldığında sık olur) hemen tekrar dene:
                # ilk FAST_RETRY_COUNT hata 10 sn arayla, sonra en fazla SLOW_RETRY_SEC (60 sn) arayla
                if bot.errors_in_row <= FAST_RETRY_COUNT:
                    wait = FAST_RETRY_SEC
                else:
                    wait = SLOW_RETRY_SEC
            end = time.time() + wait
            if deadline:
                end = min(end, deadline)
            while time.time() < end:
                bot.poll_commands(timeout=int(max(1, min(50, end - time.time()))))
        s.close()
        bot.close_extra()
        bot.pool.shutdown(wait=False, cancel_futures=True)
        bot.slow_pool.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__":
    if not USERNAME or not PASSWORD:
        sys.exit("CIEE_USERNAME ve CIEE_PASSWORD gerekli")
    run_loop() if "--loop" in sys.argv else run_once()