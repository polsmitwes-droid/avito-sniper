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

def humanize_slug(url: str) -> str:
    slug = urllib.parse.urlparse(url).path.rstrip("/").split("/")[-1]
    slug = re.sub(r"_\d{6,15}$", "", slug)
    return slug.replace("_", " ").replace("-", " ").strip().capitalize()

def parse_bing_page(page: str, task: dict) -> list[dict]:
    # Разэкранируем JSON-слэши и URL-кодирование, чтобы видеть все ссылки avito.ru
    norm = html.unescape(page).replace("\\/", "/")
    norm = urllib.parse.unquote(norm)

    items = []
    seen = set()

    for m in re.finditer(r'https?://(?:www\.|m\.)?avito\.ru/([^\s"\'<>\\?#]+)', norm):
        path = m.group(1).rstrip("/")
        link = f"https://www.avito.ru/{path}"
        parts = [p for p in path.split("/") if p]
        if len(parts) < 2 or link in seen:
            continue

        # Берем окно вокруг найденной ссылки для извлечения заголовка и цены
        window = norm[max(0, m.start() - 300):min(len(norm), m.end() + 450)]
        ctx_clean = clean_text(window)

        # Пробуем вытащить читаемый русский заголовок рядом со ссылкой
        ru_phrases = re.findall(r'[А-ЯЁ][А-Яа-яЁё0-9\s,."«»()\-]{6,90}', ctx_clean)
        ru_phrases = [p.strip() for p in ru_phrases if "avito" not in p.lower() and "bing" not in p.lower() and "поиск" not in p.lower()]
        title = ru_phrases[0] if ru_phrases else humanize_slug(link)
        if len(title) < 4:
            title = humanize_slug(link)

        full_text = f"{title} {ctx_clean}"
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
            "source": "Bing Index"
        })

    return items[:25]

def fetch_task(task: dict) -> list[dict]:
    city = task.get("city_slug", "all")
    site_prefix = "site:avito.ru" if city == "all" else f"site:avito.ru/{city}"
    q_enc = urllib.parse.quote(f'{site_prefix} {task["query"]}')
    url = f"https://www.bing.com/search?q={q_enc}&count=30"
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8"
    })
    with urllib.request.urlopen(req, timeout=15) as resp:
        page = resp.read(700_000).decode("utf-8", errors="ignore")

    found = parse_bing_page(page, task)
    if not found:
        sample = re.findall(r'.{0,40}avito\.ru.{0,60}', html.unescape(page).replace("\\/", "/"), re.I)[:2]
        print(f"  [DEBUG] html={len(page)}b, sample={sample}")
    return found

def main() -> None:
    tasks = json.loads(Path("searches.json").read_text(encoding="utf-8"))
    seen_file = Path("seen.json")
    deals_file = Path("deals.json")

    seen = set(json.loads(seen_file.read_text(encoding="utf-8"))) if seen_file.exists() else set()
    old_deals = json.loads(deals_file.read_text(encoding="utf-8")).get("items", []) if deals_file.exists() else []

    fresh = []
    for task in tasks:
        try:
            found = fetch_task(task)
            if task.get("sort") == "price_asc":
                found.sort(key=lambda x: x["price"] if x["price"] is not None else 999999)
            print(f"[{task['name']}] найдено: {len(found)}")
            for it in found:
                if it["id"] not in seen:
                    seen.add(it["id"])
                    it["found_at"] = datetime.now(timezone.utc).strftime("%d.%m %H:%M")
                    fresh.append(it)
            time.sleep(1.0)
        except Exception as e:
            print(f"[WARN] {task['name']}: {e}")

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
        "mode": "Bing Index",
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
