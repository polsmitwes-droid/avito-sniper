import hashlib, html, json, os, re, time, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path

MOBILE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9"
}

EXCLUDED_URL_PARTS = (
    "/predlozheniya_uslug", "/uslugi", "/zhivotnye", "/sobaki", "/koshki",
    "/ptitsy", "/akvarium", "/drugie_zhivotnye", "/tovary_dlya_zhivotnyh",
    "/rabota", "/vakansii", "/rezume"
)

EXCLUDED_WORDS_RE = re.compile(
    r"(?:котят|щенк|кошк|кота\b|\bкот\b|собак|в добрые руки|вязк|грызун|хомяк|попуга|кролик|"
    r"услуг|мастер на час|грузоперевоз|ремонт квартир|наращиван|маникюр|педикюр|репетитор|"
    r"аренда|прокат|обучение|курсы|требуется|ваканси)",
    re.I
)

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
    txt = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    return re.sub(r"\s+", " ", txt).strip()

def is_excluded(url: str, text: str) -> bool:
    low_url = url.lower()
    if any(part in low_url for part in EXCLUDED_URL_PARTS):
        return True
    return bool(EXCLUDED_WORDS_RE.search(text))

def accept_item(task: dict, url: str, full_text: str, price: int | None) -> bool:
    if task.get("exclude_services_animals") and is_excluded(url, full_text):
        return False
    max_p = int(task.get("max_price", 999999))
    if task.get("sort") == "price_asc":
        return price is not None and 0 < price <= max_p
    return price is None or price <= max_p

def fetch_avito_direct(task: dict) -> list[dict]:
    city = task.get("city_slug", "all")
    q = urllib.parse.quote(task["query"])
    sort_code = "1" if task.get("sort") == "price_asc" else "104"
    url = f"https://m.avito.ru/{city}?q={q}&s={sort_code}"
    req = urllib.request.Request(url, headers=MOBILE_HEADERS)
    with urllib.request.urlopen(req, timeout=12) as resp:
        if resp.getcode() != 200:
            return []
        page = resp.read(500_000).decode("utf-8", errors="ignore")

    items = []
    seen = set()
    # Извлекаем карточки из JSON-состояния Avito ("urlPath":"/...", "title":"...", "value":123)
    for m in re.finditer(r'"urlPath"\s*:\s*"(/[^"]+_\d{6,15})"', page):
        path = m.group(1).encode("utf-8").decode("unicode_escape", errors="ignore")
        link = "https://www.avito.ru" + path.split("?")[0]
        if link in seen:
            continue
        chunk = page[max(0, m.start() - 400):min(len(page), m.end() + 700)]
        t_m = re.search(r'"title"\s*:\s*"([^"]{4,120})"', chunk)
        p_m = re.search(r'"value"\s*:\s*(\d{1,7})', chunk)
        title = t_m.group(1).encode("utf-8").decode("unicode_escape", errors="ignore") if t_m else path.split("/")[-1]
        price = int(p_m.group(1)) if p_m else parse_price(title)
        if not accept_item(task, link, title, price):
            continue
        seen.add(link)
        items.append({
            "id": hashlib.md5(link.encode()).hexdigest()[:12],
            "category": task["name"],
            "title": clean_text(title)[:95],
            "price": price,
            "url": link,
            "source": "Avito Direct"
        })
    return items[:20]

def fetch_web_index(task: dict) -> list[dict]:
    city = task.get("city_slug", "all")
    site_prefix = "site:avito.ru" if city == "all" else f"site:avito.ru/{city}"
    q = urllib.parse.quote(f'{site_prefix} {task["query"]}')
    engines = [
        ("Mail.ru", f"https://go.mail.ru/search?q={q}"),
        ("Bing", f"https://www.bing.com/search?q={q}")
    ]
    items = []
    seen = set()
    for eng_name, url in engines:
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
                "Accept-Language": "ru-RU,ru;q=0.9"
            })
            with urllib.request.urlopen(req, timeout=15) as resp:
                page = resp.read(450_000).decode("utf-8", errors="ignore")

            for m in re.finditer(r'href="(https?://(?:www\.|m\.)?avito\.ru/[^"&?]+_\d{6,15})[^"]*"[^>]*>(.*?)</a>', page, re.S):
                link = m.group(1).replace("m.avito.ru", "www.avito.ru")
                if link in seen:
                    continue
                raw_title = clean_text(m.group(2))
                if len(raw_title) < 5 or "avito.ru" in raw_title.lower():
                    continue
                ctx = clean_text(page[m.end():min(len(page), m.end() + 450)])
                full_text = f"{raw_title} {ctx}"
                price = parse_price(full_text)
                if not accept_item(task, link, full_text, price):
                    continue
                seen.add(link)
                items.append({
                    "id": hashlib.md5(link.encode()).hexdigest()[:12],
                    "category": task["name"],
                    "title": re.sub(r"\s*[—|-]\s*купить на Авито.*$", "", raw_title, flags=re.I)[:95],
                    "price": price,
                    "url": link,
                    "source": eng_name
                })
            if items:
                break
        except Exception as e:
            print(f"[{eng_name} WARN] {e}")
    return items[:20]

def main() -> None:
    tasks = json.loads(Path("searches.json").read_text(encoding="utf-8"))
    seen_file = Path("seen.json")
    deals_file = Path("deals.json")

    seen = set(json.loads(seen_file.read_text(encoding="utf-8"))) if seen_file.exists() else set()
    old_deals = json.loads(deals_file.read_text(encoding="utf-8")).get("items", []) if deals_file.exists() else []

    fresh = []
    mode_used = "Direct"
    for task in tasks:
        found = []
        try:
            found = fetch_avito_direct(task)
        except Exception as e:
            print(f"[Direct WARN] {e}")
        if not found:
            mode_used = "Index (Mail/Bing)"
            found = fetch_web_index(task)
            time.sleep(1.0)

        if task.get("sort") == "price_asc":
            found.sort(key=lambda x: x["price"] if x["price"] is not None else 999999)

        print(f"[{task['name']}] найдено: {len(found)}")
        for it in found:
            if it["id"] not in seen:
                seen.add(it["id"])
                it["found_at"] = datetime.now(timezone.utc).strftime("%d.%m %H:%M")
                fresh.append(it)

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
        "mode": mode_used,
        "new_count": len(fresh),
        "total_saved": len(sorted_items),
        "items": sorted_items
    }
    deals_file.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"ИТОГО новых: {len(fresh)} | Режим: {mode_used} | Всего: {len(sorted_items)}")

    if fresh:
        lines = [f"🛍 <b>Avito Sniper · Новые лоты (+{len(fresh)}):</b>"]
        for d in fresh[:6]:
            p_str = "<b>Бесплатно</b>" if d["price"] == 0 else (f"<b>{d['price']} ₽</b>" if d["price"] else "даром / в лоте")
            lines.append(f"\n• [{d['category']}] {d['title']}\n💰 {p_str} · <a href=\"{d['url']}\">Открыть лот</a>")
        send_tg("\n".join(lines))

if __name__ == "__main__":
    main()
