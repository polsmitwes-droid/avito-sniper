import hashlib, json, os, re, time, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path

try:
    from ddgs import DDGS
except ImportError:
    from duckduckgo_search import DDGS

BAD_URLS = (
    "/predlozheniya_uslug", "/uslugi", "/zhivotnye", "/sobaki",
    "/koshki", "/ptitsy", "/akvarium", "/drugie_zhivotnye",
    "/tovary_dlya_zhivotnyh", "/rabota", "/vakansii", "/rezume",
    "/promo", "/company", "/brands", "/journal", "/support",
    "/help", "/faq", "/articles", "/info", "/safety", "/legal"
)

BAD_WORDS = re.compile(
    r"(?:котят|щенк|кошк|кота\b|\bкот\b|собак|в добрые руки|вязк|"
    r"грызун|хомяк|попуга|кролик|услуг|мастер на час|грузоперевоз|"
    r"ремонт квартир|наращиван|маникюр|педикюр|репетитор|аренда|"
    r"прокат|обучение|курсы|требуется|ваканси|частые вопросы|служба поддержки)",
    re.I
)

FALLBACK_QUERIES = {
    "пакет вещей": [
        'site:www.avito.ru "пакет вещей"',
        'www.avito.ru "пакет вещей" одежда',
        'site:www.avito.ru "пакет одежды"'
    ],
    "бесплатно": [
        'site:www.avito.ru бесплатно',
        'site:www.avito.ru "отдам бесплатно"'
    ],
    "даром": [
        'site:www.avito.ru даром',
        'site:www.avito.ru "отдам даром"'
    ]
}

ITEM_URL_RE = re.compile(r"^https://www\.avito\.ru/[^/]+/[^/]+/[^/]+_\d{7,15}$")

def send_tg(text: str) -> None:
    tok = os.environ.get("TG_BOT_TOKEN", "").strip()
    cid = os.environ.get("TG_CHAT_ID", "").strip()
    if not tok or not cid:
        return
    data = urllib.parse.urlencode({
        "chat_id": cid, "text": text[:4000], "parse_mode": "HTML"
    }).encode()
    try:
        u = f"https://api.telegram.org/bot{tok}/sendMessage"
        urllib.request.urlopen(urllib.request.Request(u, data=data), timeout=15)
    except Exception as e:
        print(f"[TG ERR] {e}")

def parse_price(text: str) -> int | None:
    clean = re.sub(r"бесплатн\w*\s+доставк\w*", "", text, flags=re.I)
    m = re.search(r"(\d[\d\s\u00a0]{0,8})\s*(?:₽|руб|р\.)", clean, re.I)
    if m:
        digits = re.sub(r"\D", "", m.group(1))
        if digits:
            return int(digits)
    if re.search(r"\b(?:бесплатно|даром)\b", clean, re.I):
        return 0
    return None

def accept(task: dict, url: str, text: str, price: int | None) -> bool:
    if not ITEM_URL_RE.match(url):
        return False
    if any(p in url.lower() for p in BAD_URLS):
        return False
    if task.get("exclude_services_animals") and BAD_WORDS.search(text):
        return False
    max_p = int(task.get("max_price", 999999))
    if price is not None:
        return (0 < price <= max_p) if task.get("sort") == "price_asc" else (price <= max_p)
    return True

def run_ddgs_query(query: str) -> list[dict]:
    try:
        return list(DDGS().text(query, region="ru-ru", max_results=30))
    except Exception as e:
        print(f"  [DDGS] '{query}' -> {e}")
        return []

def search_task(task: dict) -> list[dict]:
    base_q = task["query"].strip().lower()
    queries = FALLBACK_QUERIES.get(base_q, [f'site:www.avito.ru {task["query"]}'])

    raw = []
    for q in queries:
        raw = run_ddgs_query(q)
        print(f"  [DDGS] '{q}' -> сырых: {len(raw)}")
        if raw:
            break
        time.sleep(3.5)

    items, seen = [], set()
    for r in raw:
        link = (r.get("href") or "").split("?")[0].rstrip("/")
        link = link.replace("http://", "https://").replace("://m.avito.ru", "://www.avito.ru")
        if link in seen:
            continue
        title = re.sub(r"\s*[—|-]\s*(?:купить на Авито|Авито).*$", "", r.get("title", ""), flags=re.I).strip()
        full = f"{title} {r.get('body', '')}"
        price = parse_price(full)
        if not accept(task, link, full, price):
            print("    [SKIP]", link)
            continue
        seen.add(link)
        slug = link.split("/")[-1].rsplit("_", 1)[0].replace("_", " ").capitalize()
        items.append({
            "id": hashlib.md5(link.encode()).hexdigest()[:12],
            "category": task["name"],
            "title": (title or slug)[:95],
            "price": price,
            "url": link,
            "source": "DDGS"
        })
    return items

def main() -> None:
    tasks = json.loads(Path("searches.json").read_text(encoding="utf-8"))
    seen_f, deals_f = Path("seen.json"), Path("deals.json")
    seen = set(json.loads(seen_f.read_text(encoding="utf-8"))) if seen_f.exists() else set()
    old = json.loads(deals_f.read_text(encoding="utf-8")).get("items", []) if deals_f.exists() else []
    old = [x for x in old if ITEM_URL_RE.match(x.get("url", ""))]

    fresh = []
    for t in tasks:
        found = search_task(t)
        if t.get("sort") == "price_asc":
            found.sort(key=lambda x: x["price"] if x["price"] is not None else 999999)
        print(f"[{t['name']}] прошло фильтр: {len(found)}")
        for it in found:
            if it["id"] not in seen:
                seen.add(it["id"])
                it["found_at"] = datetime.now(timezone.utc).strftime("%d.%m %H:%M")
                fresh.append(it)
        time.sleep(3.5)

    merged = (fresh + old)[:120]
    cheap = sorted([x for x in merged if "Пакет вещей" in x.get("category", "")],
                   key=lambda x: x["price"] if x["price"] is not None else 999999)
    rest = [x for x in merged if "Пакет вещей" not in x.get("category", "")]
    final = cheap + rest

    seen_f.write_text(json.dumps(list(seen)[-2500:], indent=2), encoding="utf-8")
    out = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "mode": "DDGS Metasearch",
        "new_count": len(fresh),
        "total_saved": len(final),
        "items": final
    }
    deals_f.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"ИТОГО новых: {len(fresh)} | Всего: {len(final)}")

    if fresh:
        lines = [f"<b>Avito Sniper (+{len(fresh)}):</b>"]
        for d in fresh[:6]:
            pr = d.get("price")
            p_str = "<b>Бесплатно</b>" if pr == 0 else (f"<b>{pr} руб.</b>" if pr else "даром / в лоте")
            lines.append(f"\n• [{d['category']}] {d['title']}\n{p_str} · <a href=\"{d['url']}\">Открыть</a>")
        send_tg("\n".join(lines))

if __name__ == "__main__":
    main()
