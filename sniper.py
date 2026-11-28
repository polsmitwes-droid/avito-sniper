import hashlib, html, json, os, re, time, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path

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

def fetch_avito_mobile_api(task: dict) -> list[dict]:
    params = {
        "key": "af0deccbgcgidddjgnvljitntccdduijhdinfgjgfjir",
        "query": task["query"],
        "sort": "1" if task.get("sort") == "price_asc" else "104",
        "page": "1",
        "limit": "30"
    }
    if int(task.get("max_price", 0)) > 0:
        params["priceMax"] = str(task["max_price"])
    url = "https://m.avito.ru/api/11/items?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={
        "User-Agent": "AVITO 165.0 (Android 14; Pixel 8)",
        "Accept": "application/json"
    })
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))

    raw_items = data.get("result", {}).get("items", [])
    items = []
    for entry in raw_items:
        val = entry.get("value") if isinstance(entry.get("value"), dict) else entry
        uri = val.get("uri_mweb") or val.get("uri") or ""
        if not uri:
            continue
        link = "https://www.avito.ru" + uri.split("?")[0]
        title = clean_text(val.get("title", ""))
        price_str = str(val.get("price", ""))
        price = 0 if "бесплатно" in price_str.lower() else parse_price(f"{price_str} ₽")
        if not title or not accept_item(task, link, title, price):
            continue
        items.append({
            "id": hashlib.md5(link.encode()).hexdigest()[:12],
            "category": task["name"],
            "title": title[:95],
            "price": price,
            "url": link,
            "source": "Avito Mobile API"
        })
    return items[:25]

def fetch_yahoo_index(task: dict) -> list[dict]:
    q_enc = urllib.parse.quote(f'site:avito.ru "{task["query"]}"')
    url = f"https://search.yahoo.com/search?p={q_enc}&n=30"
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/127.0 Safari/537.36",
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8"
    })
    with urllib.request.urlopen(req, timeout=15) as resp:
        page = resp.read(700_000).decode("utf-8", errors="ignore")

    norm = urllib.parse.unquote(html.unescape(page))
    items = []
    seen = set()
    for m in re.finditer(r'<a\b[^>]*href="([^"]*avito\.ru/[^"]+)"[^>]*>(.*?)</a>', norm, re.S):
        raw_href = m.group(1)
        m_ru = re.search(r'(https?://(?:www\.|m\.)?avito\.ru/[^&"\'?]+)', raw_href)
        if not m_ru:
            continue
        link = m_ru.group(1).rstrip("/").replace("m.avito.ru", "www.avito.ru")
        parts = [p for p in urllib.parse.urlparse(link).path.split("/") if p]
        if len(parts) < 2 or link in seen:
            continue

        title = clean_text(m.group(2))
        if len(title) < 5 or "avito.ru" in title.lower():
            continue

        ctx = clean_text(norm[m.end():min(len(norm), m.end() + 450)])
        full_text = f"{title} {ctx}"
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
            "source": "Yahoo Index"
        })
    return items[:25]

def main() -> None:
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
            found = fetch_avito_mobile_api(task)
            if found:
                used_sources.add("Avito API")
        except Exception as e:
            print(f"  [API WARN] {task['name']}: {e}")

        if not found:
            try:
                found = fetch_yahoo_index(task)
                if found:
                    used_sources.add("Yahoo Index")
            except Exception as e:
                print(f"  [Yahoo WARN] {task['name']}: {e}")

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
        "mode": ", ".join(sorted(used_sources)) or "API + Yahoo",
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
