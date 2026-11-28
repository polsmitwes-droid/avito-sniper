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

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36"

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
        return price is None or (0 < price <= max_p)
    return price is None or price <= max_p

def decode_any_url(href: str) -> str:
    href = html.unescape(href)
    m_ddg = re.search(r"uddg=(https?%3A%2F%2F[^&\"']+)", href)
    if m_ddg:
        return urllib.parse.unquote(m_ddg.group(1))
    m_bing = re.search(r"[?&]u=a1([A-Za-z0-9_-]+)", href)
    if m_bing:
        b64 = m_bing.group(1) + "=" * (-len(m_bing.group(1)) % 4)
        try:
            return base64.urlsafe_b64decode(b64).decode("utf-8", errors="ignore")
        except Exception:
            return ""
    return href

def extract_from_html(page: str, task: dict, source_name: str) -> list[dict]:
    items = []
    seen = set()
    for m in re.finditer(r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', page, re.S):
        real_url = decode_any_url(m.group(1)).split("?")[0].rstrip("/")
        real_url = real_url.replace("m.avito.ru", "www.avito.ru")
        if "avito.ru/" not in real_url or any(x in real_url for x in ("/promo", "/company", "/brands", "/journal")):
            continue
        if len(urllib.parse.urlparse(real_url).path.strip("/").split("/")) < 2:
            continue
        if real_url in seen:
            continue

        raw_title = clean_text(m.group(2))
        if len(raw_title) < 5 or "avito.ru" in raw_title.lower():
            continue

        ctx = clean_text(page[m.end():min(len(page), m.end() + 550)])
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
            "source": source_name
        })
    return items[:25]

def query_engines(task: dict) -> tuple[list[dict], str]:
    city = task.get("city_slug", "all")
    site_prefix = "site:avito.ru" if city == "all" else f"site:avito.ru/{city}"
    q_str = f'{site_prefix} {task["query"]}'
    q_enc = urllib.parse.quote(q_str)

    engines = [
        ("DDG Lite", "https://lite.duckduckgo.com/lite/", urllib.parse.urlencode({"q": q_str}).encode()),
        ("Rambler", f"https://nova.rambler.ru/search?query={q_enc}", None),
        ("Bing", f"https://www.bing.com/search?q={q_enc}", None)
    ]

    for name, url, body in engines:
        try:
            headers = {"User-Agent": UA, "Accept-Language": "ru-RU,ru;q=0.9"}
            if body:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
                headers["Referer"] = "https://lite.duckduckgo.com/"
            req = urllib.request.Request(url, data=body, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                page = resp.read(600_000).decode("utf-8", errors="ignore")
            found = extract_from_html(page, task, name)
            print(f"  -> {name}: html={len(page)}b, найдено={len(found)}")
            if found:
                return found, name
        except Exception as e:
            print(f"  -> {name} ERR: {e}")
    return [], "None"

def main() -> None:
    tasks = json.loads(Path("searches.json").read_text(encoding="utf-8"))
    seen_file = Path("seen.json")
    deals_file = Path("deals.json")

    seen = set(json.loads(seen_file.read_text(encoding="utf-8"))) if seen_file.exists() else set()
    old_deals = json.loads(deals_file.read_text(encoding="utf-8")).get("items", []) if deals_file.exists() else []

    fresh = []
    used_sources = set()
    for task in tasks:
        print(f"Поиск: {task['name']}")
        found, src = query_engines(task)
        if src != "None":
            used_sources.add(src)
        if task.get("sort") == "price_asc":
            found.sort(key=lambda x: x["price"] if x["price"] is not None else 999999)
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
        "mode": ", ".join(sorted(used_sources)) or "Search Index",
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
