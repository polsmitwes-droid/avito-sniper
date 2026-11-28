import hashlib, html, json, os, re, time, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path

try:
    from curl_cffi import requests as cffi_requests
    HAS_CFFI = True
except Exception:
    HAS_CFFI = False

EXCLUDED_URL_PARTS = (
    "/predlozheniya_uslug", "/uslugi", "/zhivotnye", "/sobaki", "/koshki",
    "/ptitsy", "/akvarium", "/drugie_zhivotnye", "/tovary_dlya_zhivotnyh",
    "/rabota", "/vakansii", "/rezume", "/promo", "/company", "/brands", "/journal"
)

EXCLUDED_WORDS_RE = re.compile(
    r"(?:котят|щенк|кошк|кота\b|\bкот\b|собак|в добрые руки|вязк|грызун|хомяк|попуга|кролик|"
    r"услуг|мастер на час|грузоперевоз|ремонт квартир|наращиван|маникюр|педикюр|репетитор|"
    r"аренда|прокат|обучение|курсы|требуется|ваканси)",
    re.I
)

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"

def http_get(url: str, headers: dict | None = None, timeout: int = 15) -> str:
    hdrs = {"User-Agent": UA, "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8"}
    if headers:
        hdrs.update(headers)
    if HAS_CFFI:
        r = cffi_requests.get(url, headers=hdrs, impersonate="chrome", timeout=timeout)
        r.raise_for_status()
        return r.text
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(700_000).decode("utf-8", errors="ignore")

def send_tg(text: str) -> None:
    tok = os.environ.get("TG_BOT_TOKEN", "").strip()
    cid = os.environ.get("TG_CHAT_ID", "").strip()
    if not tok or not cid:
        return
    data = urllib.parse.urlencode({
        "chat_id": cid,
        "text": text[:4000],
        "parse_mode": "HTML",
        "disable_web_page_preview": "false"
    }).encode()
    try:
        urllib.request.urlopen(urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendMessage", data=data), timeout=15)
    except Exception as e:
        print(f"[TG ERR] {e}")

def parse_price(text: str) -> int | None:
    cleaned = re.sub(r"бесплатн\w*\s+доставк\w*", "", text, flags=re.I)
    m = re.search(r"(\d[\d\s\u00a0]{0,8})\s*(?:₽|руб|р\.)", cleaned, re.I)
    if m:
        digits = re.sub(r"\D", "", m.group(1))
        if digits:
            return int(digits)
    if re.search(r"\b(?:бесплатно|даром)\b", cleaned, re.I):
        return 0
    return None

def clean_text(raw: str) -> str:
    txt = html.unescape(re.sub(r"<[^>]+>", " ", raw or ""))
    return re.sub(r"\s+", " ", txt).strip()

def accept_item(task: dict, url: str, full_text: str, price: int | None) -> bool:
    low_url = url.lower()
    if any(part in low_url for part in EXCLUDED_URL_PARTS):
        return False
    if task.get("exclude_services_animals") and EXCLUDED_WORDS_RE.search(full_text):
        return False
    max_p = int(task.get("max_price", 999999))
    if price is not None:
        if task.get("sort") == "price_asc":
            return 0 < price <= max_p
        return price <= max_p
    return True

def fetch_qwant_api(task: dict) -> list[dict]:
    q = urllib.parse.quote(f'site:avito.ru {task["query"]}')
    url = f"https://api.qwant.com/v3/search/web?q={q}&count=25&locale=ru_RU&offset=0&device=desktop"
    raw = http_get(url, {"Accept": "application/json", "Origin": "https://www.qwant.com", "Referer": "https://www.qwant.com/"})
    data = json.loads(raw)
    rows = data.get("data", {}).get("result", {}).get("items", {}).get("mainline", [])
    items = []
    seen = set()
    for group in rows:
        if group.get("type") != "web":
            continue
        for it in group.get("items", []):
            link = (it.get("url") or "").split("?")[0].rstrip("/").replace("m.avito.ru", "www.avito.ru")
            if "avito.ru/" not in link or link in seen:
                continue
            parts = [p for p in urllib.parse.urlparse(link).path.split("/") if p]
            if len(parts) < 2:
                continue
            title = clean_text(it.get("title", ""))
            desc = clean_text(it.get("desc", ""))
            full_text = f"{title} {desc}"
            price = parse_price(full_text)
            if not accept_item(task, link, full_text, price):
                continue
            seen.add(link)
            clean_t = re.sub(r"\s*[—|-]\s*(?:купить на Авито|Авито).*$", "", title, flags=re.I)
            items.append({
                "id": hashlib.md5(link.encode()).hexdigest()[:12],
                "category": task["name"],
                "title": clean_t[:95],
                "price": price,
                "url": link,
                "source": "Qwant API"
            })
    return items[:25]

def fetch_startpage(task: dict) -> list[dict]:
    q = urllib.parse.quote(f'site:avito.ru {task["query"]}')
    url = f"https://www.startpage.com/sp/search?query={q}&language=russian"
    page = http_get(url, {"Accept": "text/html,application/xhtml+xml"})
    norm = urllib.parse.unquote(html.unescape(page)).replace("\\/", "/")
    items = []
    seen = set()
    for m in re.finditer(r'https?://(?:www\.|m\.)?avito\.ru/([^\s"\'<>\\?#]+_\d{6,15})', norm):
        link = f"https://www.avito.ru/{m.group(1)}".replace("m.avito.ru", "www.avito.ru")
        if link in seen:
            continue
        ctx = clean_text(norm[max(0, m.start() - 250):min(len(norm), m.end() + 450)])
        ru_phrases = [p.strip() for p in re.findall(r'[А-ЯЁ][А-Яа-яЁё0-9\s,."«»()\-]{6,90}', ctx) if "avito" not in p.lower() and "startpage" not in p.lower()]
        slug_title = link.split("/")[-1].rsplit("_", 1)[0].replace("_", " ").capitalize()
        title = ru_phrases[0] if ru_phrases else slug_title
        full_text = f"{title} {ctx}"
        price = parse_price(full_text)
        if not accept_item(task, link, full_text, price):
            continue
        seen.add(link)
        items.append({
            "id": hashlib.md5(link.encode()).hexdigest()[:12],
            "category": task["name"],
            "title": title[:95],
            "price": price,
            "url": link,
            "source": "Startpage"
        })
    return items[:25]

def main() -> None:
    print(f"TLS Chrome mode: {HAS_CFFI}")
    tasks = json.loads(Path("searches.json").read_text(encoding="utf-8"))
    seen_file = Path("seen.json")
    deals_file = Path("deals.json")

    seen = set(json.loads(seen_file.read_text(encoding="utf-8"))) if seen_file.exists() else set()
    old_deals = json.loads(deals_file.read_text(encoding="utf-8")).get("items", []) if deals_file.exists() else []

    fresh = []
    used_sources = set()
    for task in tasks:
        found = []
        try:
            found = fetch_qwant_api(task)
            if found:
                used_sources.add("Qwant API")
        except Exception as e:
            print(f"  [Qwant WARN] {task['name']}: {e}")

        if not found:
            try:
                found = fetch_startpage(task)
                if found:
                    used_sources.add("Startpage")
            except Exception as e:
                print(f"  [Startpage WARN] {task['name']}: {e}")

        if task.get("sort") == "price_asc":
            found.sort(key=lambda x: x["price"] if x["price"] is not None else 999999)

        print(f"[{task['name']}] найдено: {len(found)}")
        for it in found:
            if it["id"] not in seen:
                seen.add(it["id"])
                it["found_at"] = datetime.now(timezone.utc).strftime("%d.%m %H:%M")
                fresh.append(it)
        time.sleep(1.0)

    all_items = (fresh + old_deals)[:120]
    cheap_bundles = sorted(
        [x for x in all_items if "Пакет вещей" in x.get("category", "")],
        key=lambda x: x["price"] if x["price"] is not None else 999999
    )
    free_items = [x for x in all_items if "Пакет вещей" not in x.get("category", "")]
    sorted_items = cheap_bundles + free_items

    seen_file.write_text(json.dumps(list(seen)[-2500:], indent=2), encoding="utf-8")
    out = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "mode": ", ".join(sorted(used_sources)) or "Qwant + Startpage",
        "new_count": len(fresh),
        "total_saved": len(sorted_items),
        "items": sorted_items
    }
    deals_file.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"ИТОГО новых: {len(fresh)} | Всего: {len(sorted_items)}")

    if fresh:
        lines = [f"🛍 <b>Avito Sniper · Новые лоты (+{len(fresh)}):</b>"]
        for d in fresh[:6]:
            p_str = "<b>Бесплатно</b>" if d["price"] == 0 else (f"<b>{d['price']} ₽</b>" if d


 cd ~/avito_sniper
rm -f seen.json deals.json
git fetch origin && git reset --hard origin/main
pip install -q curl_cffi || true

cat << 'EOF' > sniper.py
import hashlib, html, json, os, re, time, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path

try:
    from curl_cffi import requests as cffi_requests
    HAS_CFFI = True
except Exception:
    HAS_CFFI = False

EXCLUDED_URL_PARTS = (
    "/predlozheniya_uslug", "/uslugi", "/zhivotnye", "/sobaki", "/koshki",
    "/ptitsy", "/akvarium", "/drugie_zhivotnye", "/tovary_dlya_zhivotnyh",
    "/rabota", "/vakansii", "/rezume", "/promo", "/company", "/brands", "/journal"
)

EXCLUDED_WORDS_RE = re.compile(
    r"(?:котят|щенк|кошк|кота\b|\bкот\b|собак|в добрые руки|вязк|грызун|хомяк|попуга|кролик|"
    r"услуг|мастер на час|грузоперевоз|ремонт квартир|наращиван|маникюр|педикюр|репетитор|"
    r"аренда|прокат|обучение|курсы|требуется|ваканси)",
    re.I
)

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"

def http_get(url: str, headers: dict | None = None, timeout: int = 15) -> str:
    hdrs = {"User-Agent": UA, "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8"}
    if headers:
        hdrs.update(headers)
    if HAS_CFFI:
        r = cffi_requests.get(url, headers=hdrs, impersonate="chrome", timeout=timeout)
        r.raise_for_status()
        return r.text
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(700_000).decode("utf-8", errors="ignore")

def send_tg(text: str) -> None:
    tok = os.environ.get("TG_BOT_TOKEN", "").strip()
    cid = os.environ.get("TG_CHAT_ID", "").strip()
    if not tok or not cid:
        return
    data = urllib.parse.urlencode({
        "chat_id": cid,
        "text": text[:4000],
        "parse_mode": "HTML",
        "disable_web_page_preview": "false"
    }).encode()
    try:
        urllib.request.urlopen(urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendMessage", data=data), timeout=15)
    except Exception as e:
        print(f"[TG ERR] {e}")

def parse_price(text: str) -> int | None:
    cleaned = re.sub(r"бесплатн\w*\s+доставк\w*", "", text, flags=re.I)
    m = re.search(r"(\d[\d\s\u00a0]{0,8})\s*(?:₽|руб|р\.)", cleaned, re.I)
    if m:
        digits = re.sub(r"\D", "", m.group(1))
        if digits:
            return int(digits)
    if re.search(r"\b(?:бесплатно|даром)\b", cleaned, re.I):
        return 0
    return None

def clean_text(raw: str) -> str:
    txt = html.unescape(re.sub(r"<[^>]+>", " ", raw or ""))
    return re.sub(r"\s+", " ", txt).strip()

def accept_item(task: dict, url: str, full_text: str, price: int | None) -> bool:
    low_url = url.lower()
    if any(part in low_url for part in EXCLUDED_URL_PARTS):
        return False
    if task.get("exclude_services_animals") and EXCLUDED_WORDS_RE.search(full_text):
        return False
    max_p = int(task.get("max_price", 999999))
    if price is not None:
        if task.get("sort") == "price_asc":
            return 0 < price <= max_p
        return price <= max_p
    return True

def fetch_qwant_api(task: dict) -> list[dict]:
    q = urllib.parse.quote(f'site:avito.ru {task["query"]}')
    url = f"https://api.qwant.com/v3/search/web?q={q}&count=25&locale=ru_RU&offset=0&device=desktop"
    raw = http_get(url, {"Accept": "application/json", "Origin": "https://www.qwant.com", "Referer": "https://www.qwant.com/"})
    data = json.loads(raw)
    rows = data.get("data", {}).get("result", {}).get("items", {}).get("mainline", [])
    items = []
    seen = set()
    for group in rows:
        if group.get("type") != "web":
            continue
        for it in group.get("items", []):
            link = (it.get("url") or "").split("?")[0].rstrip("/").replace("m.avito.ru", "www.avito.ru")
            if "avito.ru/" not in link or link in seen:
                continue
            parts = [p for p in urllib.parse.urlparse(link).path.split("/") if p]
            if len(parts) < 2:
                continue
            title = clean_text(it.get("title", ""))
            desc = clean_text(it.get("desc", ""))
            full_text = f"{title} {desc}"
            price = parse_price(full_text)
            if not accept_item(task, link, full_text, price):
                continue
            seen.add(link)
            clean_t = re.sub(r"\s*[—|-]\s*(?:купить на Авито|Авито).*$", "", title, flags=re.I)
            items.append({
                "id": hashlib.md5(link.encode()).hexdigest()[:12],
                "category": task["name"],
                "title": clean_t[:95],
                "price": price,
                "url": link,
                "source": "Qwant API"
            })
    return items[:25]

def fetch_startpage(task: dict) -> list[dict]:
    q = urllib.parse.quote(f'site:avito.ru {task["query"]}')
    url = f"https://www.startpage.com/sp/search?query={q}&language=russian"
    page = http_get(url, {"Accept": "text/html,application/xhtml+xml"})
    norm = urllib.parse.unquote(html.unescape(page)).replace("\\/", "/")
    items = []
    seen = set()
    for m in re.finditer(r'https?://(?:www\.|m\.)?avito\.ru/([^\s"\'<>\\?#]+_\d{6,15})', norm):
        link = f"https://www.avito.ru/{m.group(1)}".replace("m.avito.ru", "www.avito.ru")
        if link in seen:
            continue
        ctx = clean_text(norm[max(0, m.start() - 250):min(len(norm), m.end() + 450)])
        ru_phrases = [p.strip() for p in re.findall(r'[А-ЯЁ][А-Яа-яЁё0-9\s,."«»()\-]{6,90}', ctx) if "avito" not in p.lower() and "startpage" not in p.lower()]
        slug_title = link.split("/")[-1].rsplit("_", 1)[0].replace("_", " ").capitalize()
        title = ru_phrases[0] if ru_phrases else slug_title
        full_text = f"{title} {ctx}"
        price = parse_price(full_text)
        if not accept_item(task, link, full_text, price):
            continue
        seen.add(link)
        items.append({
            "id": hashlib.md5(link.encode()).hexdigest()[:12],
            "category": task["name"],
            "title": title[:95],
            "price": price,
            "url": link,
            "source": "Startpage"
        })
    return items[:25]

def main() -> None:
    print(f"TLS Chrome mode: {HAS_CFFI}")
    tasks = json.loads(Path("searches.json").read_text(encoding="utf-8"))
    seen_file = Path("seen.json")
    deals_file = Path("deals.json")

    seen = set(json.loads(seen_file.read_text(encoding="utf-8"))) if seen_file.exists() else set()
    old_deals = json.loads(deals_file.read_text(encoding="utf-8")).get("items", []) if deals_file.exists() else []

    fresh = []
    used_sources = set()
    for task in tasks:
        found = []
        try:
            found = fetch_qwant_api(task)
            if found:
                used_sources.add("Qwant API")
        except Exception as e:
            print(f"  [Qwant WARN] {task['name']}: {e}")

        if not found:
            try:
                found = fetch_startpage(task)
                if found:
                    used_sources.add("Startpage")
            except Exception as e:
                print(f"  [Startpage WARN] {task['name']}: {e}")

        if task.get("sort") == "price_asc":
            found.sort(key=lambda x: x["price"] if x["price"] is not None else 999999)

        print(f"[{task['name']}] найдено: {len(found)}")
        for it in found:
            if it["id"] not in seen:
                seen.add(it["id"])
                it["found_at"] = datetime.now(timezone.utc).strftime("%d.%m %H:%M")
                fresh.append(it)
        time.sleep(1.0)

    all_items = (fresh + old_deals)[:120]
    cheap_bundles = sorted(
        [x for x in all_items if "Пакет вещей" in x.get("category", "")],
        key=lambda x: x["price"] if x["price"] is not None else 999999
    )
    free_items = [x for x in all_items if "Пакет вещей" not in x.get("category", "")]
    sorted_items = cheap_bundles + free_items

    seen_file.write_text(json.dumps(list(seen)[-2500:], indent=2), encoding="utf-8")
    out = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "mode": ", ".join(sorted(used_sources)) or "Qwant + Startpage",
        "new_count": len(fresh),
        "total_saved": len(sorted_items),
        "items": sorted_items
    }
    deals_file.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"ИТОГО новых: {len(fresh)} | Всего: {len(sorted_items)}")

    if fresh:
        lines = [f"🛍 <b>Avito Sniper · Новые лоты (+{len(fresh)}):</b>"]
        for d in fresh[:6]:
            p_str = "<b>Бесплатно</b>" if d["price"] == 0 else (f"<b>{d['price']} ₽</b>" if d["price"] else "даром / в лоте")
            lines.append(f"\n• [{d['category']}] {d['title']}\n💰 {p_str} · <a href=\"{d['url']}\">Открыть лот</a>")
        send_tg("\n".join(lines))

if __name__ == "__main__":
    main()
