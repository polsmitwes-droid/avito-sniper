import base64, hashlib, html, json, os, re, time, urllib.parse, urllib.request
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

def decode_bing_href(href: str) -> str:
    href = html.unescape(href)
    m_bing = re.search(r"[?&]u=a1([A-Za-z0-9_-]+)", href)
    if m_bing:
        b64 = m_bing.group(1) + "=" * (-len(m_bing.group(1)) % 4)
        try:
            return base64.urlsafe_b64decode(b64).decode("utf-8", errors="ignore")
        except Exception:
            return ""
    return href

def parse_bing_page(page: str, task: dict) -> list[dict]:
    items = []
    seen = set()

    # 1. Разбор стандартных карточек выдачи Bing (<li class="b_algo">)
    for block in re.findall(r'<li[^>]+class="[^"]*b_algo[^"]*"[^>]*>(.*?)</li>', page, re.S):
        link = ""
        m_a = re.search(r'<h2[^>]*>.*?<a\b[^>]*href=(["\'])(.*?)\1[^>]*>(.*?)</a>', block, re.S)
        raw_title = clean_text(m_a.group(3)) if m_a else ""
        if m_a:
            cand = decode_bing_href(m_a.group(2))
            if "avito.ru/" in cand:
                link = cand
        if not link:
            m_cite = re.search(r'<cite[^>]*>(.*?)</cite>', block, re.S)
            if m_cite:
                c_txt = clean_text(m_cite.group(1)).replace(" › ", "/")
                if "avito.ru/" in c_txt:
                    link = c_txt if c_txt.startswith("http") else "https://" + c_txt

        link = link.split("?")[0].rstrip("/").replace("m.avito.ru", "www.avito.ru")
        if "avito.ru/" not in link or link in seen:
            continue
        path_parts = [p for p in urllib.parse.urlparse(link).path.split("/") if p]
        if len(path_parts) < 2:
            continue

        full_text = clean_text(block)
        price = parse_price(full_text)
        if not accept_item(task, link, full_text, price):
            continue

        seen.add(link)
        title = re.sub(r"\s*[—|-]\s*(?:купить на Авито|Авито).*$", "", raw_title or full_text, flags=re.I)
        items.append({
            "id": hashlib.md5(link.encode()).hexdigest()[:12],
            "category": task["name"],
            "title": title[:95],
            "price": price,
            "url": link,
            "source": "Bing"
        })

    # 2. Резервный поиск любых прямых URL avito.ru в теле ответа
    if not items:
        for m in re.finditer(r'https?://(?:www\.|m\.)?avito\.ru/[a-zA-Z0-9_./-]+_\d{6,15}', page):
            link = m.group(0).replace("m.avito.ru", "www.avito.ru")
            if link in seen:
                continue
            ctx = clean_text(page[max(0, m.start() - 250):min(len(page), m.end() + 350)])
            price = parse_price(ctx)
            if not accept_item(task, link, ctx, price):
                continue
            seen.add(link)
            slug_title = link.split("/")[-1].rsplit("_", 1)[0].replace("_", " ").capitalize()
            items.append({
                "id": hashlib.md5(link.encode()).hexdigest()[:12],
                "category": task["name"],
                "title": slug_title[:95],
                "price": price,
                "url": link,
                "source": "Bing Raw"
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
        algo_cnt = len(re.findall(r'b_algo', page))
        avito_cnt = len(re.findall(r'avito\.ru', page, re.I))
        print(f"  [DEBUG] html={len(page)}b, b_algo={algo_cnt}, упоминаний avito.ru={avito_cnt}")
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
