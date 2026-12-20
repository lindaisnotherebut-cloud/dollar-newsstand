import argparse
import concurrent.futures
import hashlib
import html
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

import feedparser
import requests
from bs4 import BeautifulSoup
from PIL import Image

CONFIG_PATH = Path("scripts/sources_config.json")
MANIFEST_PATH = Path("data/manifest.json")
HEROES_DIR = Path("data/heroes")

MAX_ITEMS_PER_SOURCE = 10
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

BLOCK_PHRASES = (
    "just a moment",
    "attention required",
    "access denied",
    "verify you are human",
    "enable javascript and cookies",
    "please verify you are a human",
    "robot or human",
    "perimeterx",
    "datadome",
    "pardon our interruption",
    "403 forbidden",
)

BAD_IMG_PATTERNS = (
    "pixel", "tracker", "beacon", "spacer", "1x1", "favicon",
    "logo-small", "sprite", "doubleclick", "scorecardresearch",
    "gravatar", "feedburner", "statcounter",
)

CONSENT_HIDE_CSS = """
[id*="cookie" i], [class*="cookie" i],
[id*="consent" i], [class*="consent" i],
[id*="onetrust" i], [class*="onetrust" i],
[id*="sp_message" i], [class*="sp_message" i],
[class*="gdpr" i], [id*="gdpr" i],
[class*="paywall-banner" i], [class*="newsletter-modal" i],
[aria-label*="cookie" i], [role="dialog"][aria-modal="true"] {
    display: none !important;
    visibility: hidden !important;
    opacity: 0 !important;
    pointer-events: none !important;
}
html, body { overflow: auto !important; }
"""


def stable_id(source_id: str, link: str) -> str:
    return f"{source_id}_{hashlib.md5(link.encode('utf-8')).hexdigest()[:10]}"


def load_previous_manifest() -> dict:
    if MANIFEST_PATH.exists():
        try:
            return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def unescape_deep(text: str) -> str:
    """Fix double-escaped HTML entities like PB&amp;amp;J -> PB&J."""
    if not text:
        return ""
    prev = None
    cur = text
    for _ in range(3):
        if cur == prev:
            break
        prev = cur
        cur = html.unescape(cur)
    return re.sub(r"\s+", " ", cur).strip()


def clean_text(raw: str, max_len: int = 200) -> str:
    if not raw:
        return ""
    soup = BeautifulSoup(raw, "html.parser")
    text = unescape_deep(soup.get_text(" ", strip=True))
    return text[:max_len] + ("…" if len(text) > max_len else "")


def is_usable_img_url(url: str) -> bool:
    if not url or not url.startswith("http"):
        return False
    low = url.lower()
    if any(bad in low for bad in BAD_IMG_PATTERNS):
        return False
    if low.endswith(".svg") or low.endswith(".ico"):
        return False
    return True


def extract_rss_image(entry) -> str:
    # 1. media:content / media:thumbnail (prefer largest width)
    candidates = []
    for key in ("media_content", "media_thumbnail"):
        media = entry.get(key)
        if media and isinstance(media, list):
            for m in media:
                url = m.get("url", "")
                if is_usable_img_url(url):
                    try:
                        w = int(m.get("width") or 0)
                    except (ValueError, TypeError):
                        w = 0
                    candidates.append((w, url))
    if candidates:
        candidates.sort(key=lambda x: x[0], reverse=True)
        return candidates[0][1]

    # 2. enclosures
    for enc in entry.get("enclosures", []):
        href = enc.get("href", "") or enc.get("url", "")
        if enc.get("type", "").startswith("image/") and is_usable_img_url(href):
            return href

    # 3. links with image type
    for lnk in entry.get("links", []):
        href = lnk.get("href", "")
        if lnk.get("type", "").startswith("image/") and is_usable_img_url(href):
            return href

    # 4. inline <img> inside content / summary
    raw = ""
    if entry.get("content"):
        raw = entry["content"][0].get("value", "")
    elif entry.get("summary"):
        raw = entry["summary"]
    if raw:
        soup = BeautifulSoup(raw, "html.parser")
        for img in soup.find_all("img", src=True):
            src = img["src"].strip()
            if is_usable_img_url(src):
                return src
    return ""


def extract_audio(entry) -> str:
    for enc in entry.get("enclosures", []):
        href = enc.get("href", "") or enc.get("url", "")
        if enc.get("type", "").startswith("audio/") and href.startswith("http"):
            return href
    for link in entry.get("links", []):
        href = link.get("href", "")
        if link.get("type", "").startswith("audio/") and href.startswith("http"):
            return href
    return ""


def fetch_og_image(url: str) -> str:
    """Fetch og:image / twitter:image from an article or homepage URL."""
    if not url or not url.startswith("http"):
        return ""
    try:
        resp = requests.get(url, headers=HEADERS, timeout=12, allow_redirects=True)
        if resp.status_code >= 400:
            return ""
        # Only parse head/top portion for speed
        snippet = resp.text[:45000]
        soup = BeautifulSoup(snippet, "html.parser")
        meta_queries = [
            ("meta", {"property": "og:image"}),
            ("meta", {"property": "og:image:secure_url"}),
            ("meta", {"name": "twitter:image"}),
            ("meta", {"name": "twitter:image:src"}),
            ("meta", {"itemprop": "image"}),
        ]
        for tag, attrs in meta_queries:
            node = soup.find(tag, attrs=attrs)
            if node and node.get("content"):
                img_url = urljoin(resp.url, node["content"].strip())
                if is_usable_img_url(img_url):
                    return img_url
    except Exception:
        pass
    return ""


def download_and_cache_hero(sid: str, image_url: str, referer: str = "") -> str:
    """Download remote news photo and save locally as compressed WebP to prevent hotlink failures."""
    if not is_usable_img_url(image_url):
        return ""
    HEROES_DIR.mkdir(parents=True, exist_ok=True)
    out_file = HEROES_DIR / f"{sid}.webp"
    try:
        req_headers = dict(HEADERS)
        if referer:
            req_headers["Referer"] = referer
        resp = requests.get(image_url, headers=req_headers, timeout=15, allow_redirects=True)
        resp.raise_for_status()
        img = Image.open(io.BytesIO(resp.content)).convert("RGB")
        # Reject tiny tracking pixels or narrow banners
        if img.width < 220 or img.height < 120:
            return ""
        target_w = 880
        if img.width > target_w:
            ratio = target_w / img.width
            img = img.resize((target_w, int(img.height * ratio)), Image.LANCZOS)
        img.save(out_file, format="WEBP", quality=78, method=5)
        return f"./data/heroes/{sid}.webp"
    except Exception:
        return ""


def fetch_rss_items(src: dict) -> list:
    urls = [src["rss"]]
    if src.get("fallback_rss"):
        urls.append(src["fallback_rss"])

    last_err = None
    for url in urls:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=20)
            resp.raise_for_status()
            parsed = feedparser.parse(resp.content)
            items = []
            for entry in parsed.entries[:MAX_ITEMS_PER_SOURCE]:
                title = unescape_deep(entry.get("title") or "")
                # Clean Google News trailing " - Publication" suffix
                if "news.google.com" in url and " - " in title:
                    title = title.rsplit(" - ", 1)[0].strip()
                link = (entry.get("link") or src["homepage"]).strip()
                if not title:
                    continue
                published = entry.get("published") or entry.get("updated") or ""
                author = unescape_deep(entry.get("author") or src["name"])
                items.append(
                    {
                        "id": stable_id(src["id"], link + title),
                        "title": title,
                        "link": link,
                        "author": author,
                        "published": published,
                        "excerpt": clean_text(entry.get("summary", "")),
                        "image": extract_rss_image(entry),
                        "audio": extract_audio(entry) if src.get("type") == "podcast" else "",
                    }
                )
            if items:
                return items
        except Exception as exc:
            last_err = exc
    raise RuntimeError(str(last_err or "Empty RSS feed"))


def resolve_hero_for_source(src: dict, items: list) -> str:
    """Try RSS lead images -> article og:image -> homepage og:image, and cache locally as WebP."""
    sid = src["id"]
    homepage = src["homepage"]

    # 1. Try existing RSS images from top 5 items
    for it in items[:5]:
        if it.get("image"):
            cached = download_and_cache_hero(sid, it["image"], referer=homepage)
            if cached:
                return cached

    # 2. Scrape og:image from top 3 article URLs (skip google news redirect links if needed)
    for it in items[:3]:
        link = it.get("link", "")
        if link and "news.google.com" not in link:
            og = fetch_og_image(link)
            if og:
                cached = download_and_cache_hero(sid, og, referer=link)
                if cached:
                    if not it.get("image"):
                        it["image"] = og
                    return cached

    # 3. Scrape og:image from publication homepage
    home_og = fetch_og_image(homepage)
    if home_og:
        cached = download_and_cache_hero(sid, home_og, referer=homepage)
        if cached:
            return cached

    return ""


def capture_missing_heroes_with_playwright(sources: dict, hero_map: dict) -> dict:
    """Use headless Chromium ONLY for sources whose hero photo could not be fetched via RSS/OG."""
    missing = [
        s for sid, s in sources.items()
        if s.get("type") == "article" and not hero_map.get(sid)
    ]
    if not missing:
        return hero_map

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print(f"[INFO] Playwright unavailable; {len(missing)} sources without cached hero.")
        return hero_map

    HEROES_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[PLAYWRIGHT] Capturing visual fallback for {len(missing)} sources...")

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
        for src in missing:
            sid = src["id"]
            out_file = HEROES_DIR / f"{sid}.webp"
            context = None
            try:
                context = browser.new_context(
                    viewport={"width": 1200, "height": 720},
                    user_agent=HEADERS["User-Agent"],
                    locale="en-US",
                    timezone_id="America/New_York",
                    ignore_https_errors=True,
                )
                page = context.new_page()
                page.route(
                    "**/*",
                    lambda route: route.abort()
                    if route.request.resource_type in ("media", "websocket")
                    else route.continue_(),
                )
                page.goto(src["homepage"], wait_until="domcontentloaded", timeout=20000)
                page.wait_for_timeout(2200)

                title_lower = (page.title() or "").lower()
                body_sample = (page.inner_text("body")[:500] if page.locator("body").count() else "").lower()
                if any(ph in f"{title_lower} {body_sample}" for ph in BLOCK_PHRASES) or len(body_sample.strip()) < 50:
                    raise ValueError("Anti-bot gate detected")

                # First try extracting a real large lead photo from the rendered DOM
                lead_img_url = page.evaluate("""() => {
                    const imgs = Array.from(document.querySelectorAll('img'));
                    let best = null, bestArea = 0;
                    for (const img of imgs) {
                        const r = img.getBoundingClientRect();
                        const area = r.width * r.height;
                        if (r.width >= 300 && r.height >= 180 && r.top < 1100 && area > bestArea && img.currentSrc && img.currentSrc.startsWith('http')) {
                            bestArea = area;
                            best = img.currentSrc;
                        }
                    }
                    return best || '';
                }""")
                if lead_img_url:
                    cached = download_and_cache_hero(sid, lead_img_url, referer=src["homepage"])
                    if cached:
                        hero_map[sid] = cached
                        print(f"[PW DOM PHOTO OK] {src['name']}")
                        continue

                # Otherwise capture clean top viewport crop
                page.add_style_tag(content=CONSENT_HIDE_CSS)
                page.wait_for_timeout(300)
                png_bytes = page.screenshot(type="png", full_page=False)
                img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
                img = img.resize((880, int(img.height * 880 / img.width)), Image.LANCZOS)
                img.save(out_file, format="WEBP", quality=76, method=5)
                hero_map[sid] = f"./data/heroes/{sid}.webp"
                print(f"[PW CAPTURE OK] {src['name']}")
            except Exception as exc:
                print(f"[PW SKIP] {src['name']} ({exc})")
            finally:
                if context:
                    context.close()
        browser.close()

    return hero_map


def process_single_source(sid: str, src: dict, prev_entry: dict):
    try:
        items = fetch_rss_items(src)
        status = f"[RSS OK] {src['name']}: {len(items)} items"
    except Exception as exc:
        items = prev_entry.get("items", [])
        status = f"[RSS WARN] {src['name']} failed ({exc}); kept {len(items)} cached"

    hero = ""
    if src.get("type") == "article":
        hero = resolve_hero_for_source(src, items)
        if not hero:
            # Keep previous cached hero if file exists
            prev_hero = prev_entry.get("hero_image", "")
            if prev_hero and Path(prev_hero.lstrip("./")).exists():
                hero = prev_hero
    return sid, items, hero, status


def main():
    parser = argparse.ArgumentParser(description="Build DollarNewsstand daily snapshot.")
    parser.add_argument("--skip-playwright", action="store_true", help="Skip Playwright fallback capture")
    args = parser.parse_args()

    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    prev = load_previous_manifest()
    prev_sources = prev.get("sources", {})

    items_map = {}
    hero_map = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futures = [
            pool.submit(process_single_source, sid, src, prev_sources.get(sid, {}))
            for sid, src in cfg["sources"].items()
        ]
        for fut in concurrent.futures.as_completed(futures):
            sid, items, hero, status = fut.result()
            items_map[sid] = items
            hero_map[sid] = hero
            print(f"{status} | hero={'OK' if hero else 'NONE'}")

    if not args.skip_playwright:
        hero_map = capture_missing_heroes_with_playwright(cfg["sources"], hero_map)

    out_sources = {}
    for sid, src in cfg["sources"].items():
        out_sources[sid] = {
            **src,
            "hero_image": hero_map.get(sid, ""),
            "items": items_map.get(sid, []),
        }

    manifest = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "meta": cfg["meta"],
        "tiers": cfg["tiers"],
        "sources": out_sources,
    }

    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    hero_ok = sum(1 for sid, s in out_sources.items() if s.get("type") == "article" and s.get("hero_image"))
    total_visual = sum(1 for s in out_sources.values() if s.get("type") == "article")
    print(f"Done: {hero_ok}/{total_visual} visual sources have cached hero images.")


if __name__ == "__main__":
    main()
