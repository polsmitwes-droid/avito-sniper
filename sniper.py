import hashlib, html, json, os, re, time, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path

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
    if re.search(r"\b(?:бесплатно|даром|отдам)\b", text, re.I):
        return 0
    m = re.search(r"(\d[\d\s\u00a0]{0,8})\s*(?:₽|руб|р\.)", text, re.I)
    if not m:
        return None
    digits = re.sub(r"\D", "", m.group(1))
    return int(digits) if digits else None

def clean_text(raw: str) -> str:
    txt = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    return re.sub(r"\s+", " ", txt).strip()

def fetch_ddg_index(task: dict) -> list[dict]:
    city_word = "" if task.get("city_slug") == "all" else "Иваново"
    q = urllib.parse.quote(f'site:avito.ru {task["query"]} {city_word}'.strip())
    url = f"https://html.duckduckgo.com/html/?q={q}"
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
        "Accept-Language": "ru-RU,ru;q=0.9"
    })
    with urllib.request.urlopen(req, timeout=15) as resp:
        page = resp.read().decode("utf-8", errors="ignore")

    items = []
    seen_urls = set()
    # Разбиваем выдачу на карточки результатов независимо от порядка атрибутов
    blocks = re.split(r'<div[^>]+class="[^"]*result__body[^"]*"', page)[1:]
    for blk in blocks:
        m_url = re.search(r'uddg=(https?%3A%2F%2F[^&"\']+)', blk)
        if not m_url:
            m_url = re.search(r'href="(https?://(?:www\.|m\.)?avito\.ru/[^"]+)"', blk)
            link = m_url.group(1) if m_url else ""
        else:
            link = urllib.parse.unquote(m_url.group(1))

        link = link.split("?")[0].rstrip("/")
        if "avito.ru/" not in link or not re.search(r"_\d{6,15}$", link):
            continue
        if link in seen_urls:
            continue

        m_title = re.search(r'class="result__a"[^>]*>(.*?)</a>', blk, re.S)
        m_snip = re.search(r'class="result__snippet"[^>]*>(.*?)</(?:a|div)>', blk, re.S)
        title = clean_text(m_title.group(1)) if m_title else link.split("/")[-1]
        snip = clean_text(m_snip.group(1)) if m_snip else ""

        price = parse_price(f"{title} {snip}")
        if price is not None and price > int(task.get("max_price", 999999)):
            continue

        seen_urls.add(link)
        items.append({
            "id": hashlib.md5(link.encode()).hexdigest()[:12],
            "category": task["name"],
            "title": re.sub(r"\s*[—|-]\s*купить на Авито.*$", "", title, flags=re.I)[:95],
            "price": price,
            "url": link,
            "source": "Avito Index"
        })
    return items[:12]

def main() -> None:
    tasks = json.loads(Path("searches.json").read_text(encoding="utf-8"))
    seen_file = Path("seen.json")
    deals_file = Path("deals.json")

    seen = set(json.loads(seen_file.read_text(encoding="utf-8"))) if seen_file.exists() else set()
    old_deals = json.loads(deals_file.read_text(encoding="utf-8")).get("items", []) if deals_file.exists() else []

    fresh = []
    for task in tasks:
        try:
            found = fetch_ddg_index(task)
            print(f"[{task['name']}] найдено: {len(found)}")
            for it in found:
                if it["id"] not in seen:
                    seen.add(it["id"])
                    it["found_at"] = datetime.now(timezone.utc).strftime("%d.%m %H:%M")
                    fresh.append(it)
            time.sleep(1.2)
        except Exception as e:
            print(f"[WARN] {task['name']}: {e}")

    all_items = (fresh + old_deals)[:100]
    seen_file.write_text(json.dumps(list(seen)[-2000:], indent=2), encoding="utf-8")

    out = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "mode": "Search Index",
        "new_count": len(fresh),
        "total_saved": len(all_items),
        "items": all_items
    }
    deals_file.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"ИТОГО новых: {len(fresh)} | Всего в deals.json: {len(all_items)}")

    if fresh:
        lines = [f"🛍 <b>Avito Sniper · Новые лоты (+{len(fresh)}):</b>"]
        for d in fresh[:5]:
            p_str = "<b>Бесплатно</b>" if d["price"] == 0 else (f"<b>{d['price']} ₽</b>" if d["price"] else "даром / в лоте")
            lines.append(f"\n• [{d['category']}] {d['title']}\n💰 {p_str} · <a href=\"{d['url']}\">Открыть лот</a>")
        send_tg("\n".join(lines))

if __name__ == "__main__":
    main()
