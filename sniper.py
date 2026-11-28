import hashlib, json, os, re, time, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8"
}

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
    if re.search(r"\b(?:бесплатно|даром)\b", text, re.I):
        return 0
    m = re.search(r"(\d[\d\s]{0,8})\s*(?:₽|руб)", text, re.I)
    if not m:
        return None
    digits = re.sub(r"\D", "", m.group(1))
    return int(digits) if digits else None

def fetch_avito_direct(task: dict) -> list[dict]:
    city = task.get("city_slug", "all")
    q = urllib.parse.quote(task["query"])
    url = f"https://m.avito.ru/{city}?q={q}&s=104"
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=12) as resp:
        if resp.getcode() != 200:
            return []
        html = resp.read(350_000).decode("utf-8", errors="ignore")

    items = []
    # Извлекаем карточки объявлений из разметки мобильной выдачи
    blocks = re.findall(r'href="(/[^"]+_\d{7,12})"[^>]*>(.*?)</a>', html, re.S)
    seen_urls = set()
    for href, inner in blocks:
        full_url = "https://www.avito.ru" + href.split("?")[0]
        if full_url in seen_urls:
            continue
        clean = re.sub(r"<[^>]+>", " ", inner)
        clean = re.sub(r"\s+", " ", clean).strip()
        if len(clean) < 6:
            continue
        price = parse_price(clean)
        if price is not None and price > int(task.get("max_price", 999999)):
            continue
        seen_urls.add(full_url)
        items.append({
            "id": hashlib.md5(full_url.encode()).hexdigest()[:12],
            "category": task["name"],
            "title": clean[:95],
            "price": price,
            "url": full_url,
            "source": "Avito Direct"
        })
    return items[:12]

def fetch_avito_fallback(task: dict) -> list[dict]:
    q = urllib.parse.quote(f'site:avito.ru {task["query"]} купить')
    url = f"https://html.duckduckgo.com/html/?q={q}"
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/126.0 Safari/537.36"
    })
    with urllib.request.urlopen(req, timeout=15) as resp:
        html = resp.read().decode("utf-8", errors="ignore")

    snippets = re.findall(r'class="result__a"[^>]*href="[^"]*uddg=(https?%3A%2F%2F[^&"\']+)[^"]*"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</a>', html, re.S)
    items = []
    for enc_url, raw_title, raw_snip in snippets:
        link = urllib.parse.unquote(enc_url).split("?")[0]
        if "avito.ru/" not in link or not re.search(r"_\d{7,12}$", link):
            continue
        title = re.sub(r"<[^>]+>", " ", raw_title)
        snip = re.sub(r"<[^>]+>", " ", raw_snip)
        combined = re.sub(r"\s+", " ", f"{title} — {snip}").strip()
        price = parse_price(combined)
        if price is not None and price > int(task.get("max_price", 999999)):
            continue
        items.append({
            "id": hashlib.md5(link.encode()).hexdigest()[:12],
            "category": task["name"],
            "title": re.sub(r"\s+", " ", title).strip()[:95],
            "price": price,
            "url": link,
            "source": "Avito Index"
        })
    return items[:10]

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
        except Exception:
            found = []
        if not found:
            mode_used = "Index Fallback"
            try:
                found = fetch_avito_fallback(task)
                time.sleep(1.0)
            except Exception as e:
                print(f"[WARN] {task['name']}: {e}")

        for it in found:
            if it["id"] not in seen:
                seen.add(it["id"])
                it["found_at"] = datetime.now(timezone.utc).strftime("%d.%m %H:%M")
                fresh.append(it)

    all_items = (fresh + old_deals)[:80]
    seen_list = list(seen)[-1500:]
    seen_file.write_text(json.dumps(seen_list, indent=2), encoding="utf-8")

    out = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "mode": mode_used,
        "new_count": len(fresh),
        "total_saved": len(all_items),
        "items": all_items
    }
    deals_file.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Avito Sniper ({mode_used}) | New: {len(fresh)} | Total saved: {len(all_items)}")

    if fresh:
        lines = [f"🛍 <b>Avito Sniper · Новые лоты (+{len(fresh)}):</b>"]
        for d in fresh[:5]:
            p_str = "<b>Бесплатно</b>" if d["price"] == 0 else (f"<b>{d['price']} ₽</b>" if d["price"] else "даром / в лоте")
            lines.append(f"\n• [{d['category']}] {d['title']}\n💰 {p_str} · <a href=\"{d['url']}\">Открыть лот</a>")
        send_tg("\n".join(lines))

if __name__ == "__main__":
    main()
