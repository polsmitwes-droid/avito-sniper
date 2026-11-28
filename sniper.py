import base64, hashlib, html, json, os, re, time, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path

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

def fetch_avito_api(task: dict) -> list[dict]:
    q = urllib.parse.quote(task["query"])
    sort_code = "1" if task.get("sort") == "price_asc" else "104"
    url = f"https://m.avito.ru/web/1/main/items?q={q}&s={sort_code}&limit=20"
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Chrome/126.0 Mobile Safari/537.36",
        "Accept": "application/json",
        "X-Source": "client"
    })
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))

    items = []
    for it in data.get("items", []):
        path = it.get("urlPath") or ""
        if not path:
            continue
        link = "https://www.avito.ru" + path.split("?")[0]
        title = clean_text(it.get("title", ""))
        price_obj = it.get("priceDetailed") or {}
        price = price_obj.get("value") if isinstance(price_obj.get("value"), int) else parse_price(title)
        if not accept_item(task, link, title, price):
            continue
        items.append({
            "id": hashlib.md5(link.encode()).hexdigest()[:12],
            "category": task["name"],
            "title": title[:95],
            "price": price,
            "url": link,
            "source": "Avito API"
        })
    return items[:20]

def decode_url(href: str) -> str:
    href = html.unescape(href)
    m_bing = re.search(r"[?&]u=a1([A-Za-z0-9_-]+)", href)
    if m_bing:
        b64 = m_bing.group(1) + "=" * (-len(m_bing.group(1)) % 4)
        try:
            return base64.urlsafe_b64decode(b64).decode("utf-8", errors="ignore")
        except Exception:
            return ""
    return href

def fetch_search_engines(task: dict) -> list[dict]:
    city = task.get("city_slug", "all")
    site_prefix = "site:avito.ru" if city == "all" else f"site:avito.ru/{city}"
    q = urllib.parse.quote(f'{site_prefix} {task["query"]}')
    sources = [
        ("Brave", f"https://search.brave.com/search?q={q}&source=web"),
        ("Bing", f"https://www.bing.com/search?q={q}&count=30")
    ]
    items = []
    seen = set()
    for src_name, search_url in sources:
        try:
            req = urllib.request.Request(search_url, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8"
            })
            with urllib.request.urlopen(req, timeout=15) as resp:
                page = resp.read(600_000).decode("utf-8", errors="ignore")

            for m in re.finditer(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.S):
                real_url = decode_url(m.group(1)).split("?")[0].rstrip("/")
                real_url = real_url.replace("m.avito.ru", "www.avito.ru")
                if "avito.ru/" not in real_url or not re.search(r"_\d{6,15}$", real_url):
                    continue
                if real_url in seen:
                    continue

                raw_title = clean_text(m.group(2))
                if len(raw_title) < 5 or "avito.ru" in raw_title.lower():
                    continue

                ctx = clean_text(page[m.end():min(len(page), m.end() + 500)])
                full_text = f"{raw_title} {ctx}"
                price = parse_price(full_text)
                if not accept_item(task, real_url, full_text, price):
                    continue

                seen.add(real_url)
                clean_t = re.sub(r"\s*[—|-]\s*(?:купить на Авито|Авито).*$", "", raw_title, flags=re.I)
                items.append({
                    "id": hashlib.md5(real_url.encode()).hexdigest()[:12],
                    "category": task["name"],
                    "title": clean_t[:95],
                    "price": price,
                    "url": real_url,
                    "source": src_name
                })
            if len(items) >= 5:
                break
        except Exception as e:
            print(f"[{src_name} WARN] {e}")
    return items[:20]

def main() -> None:
    tasks = json.loads(Path("searches.json").read_text(encoding="utf-8"))
    seen_file = Path("seen.json")
    deals_file = Path("deals.json")

    seen = set(json.loads(seen_file.read_text(encoding="utf-8"))) if seen_file.exists() else set()
    old_deals = json.loads(deals_file.read_text(encoding="utf-8")).get("items", []) if deals_file.exists() else []

    fresh = []
    mode_used = "Avito API"
    for task in tasks:
        found = []
        try:
            found = fetch_avito_api(task)
        except Exception:
            found = []
        if not found:
            mode_used = "Search Index (Brave/Bing)"
            found = fetch_search_engines(task)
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
