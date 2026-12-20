import argparse
import hashlib
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import feedparser
import requests
from bs4 import BeautifulSoup
from PIL import Image

CONFIG_PATH = Path("scripts/sources_config.json")
MANIFEST_PATH = Path("data/manifest.json")
CAPTURES_DIR = Path("data/captures")

MAX_ITEMS_PER_SOURCE = 10
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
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
html, body {
    overflow: auto !important;
}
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


def clean_text(raw: str, max_len: int = 200) -> str:
    if not raw:
        return ""
    soup = BeautifulSoup(raw, "html.parser")
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()
    return text[:max_len] + ("…" if len(text) > max_len else "")


def extract_image(entry) -> str:
    for key in ("media_content", "media_thumbnail"):
        media = entry.get(key)
        if media and isinstance(media, list):
            for m in media:
                url = m.get("url", "")
                if url.startswith("http"):
                    return url
    for enc in entry.get("enclosures", []):
        if enc.get("type", "").startswith("image/") and enc.get("href", "").startswith("http"):
            return enc["href"]
    raw = ""
    if entry.get("content"):
        raw = entry["content"][0].get("value", "")
    elif entry.get("summary"):
        raw = entry["summary"]
    if raw:
        soup = BeautifulSoup(raw, "html.parser")
        img = soup.find("img", src=True)
        if img and img["src"].startswith("http"):
            return img["src"]
    return ""


def extract_audio(entry) -> str:
    for enc in entry.get("enclosures", []):
        if enc.get("type", "").startswith("audio/") and enc.get("href", "").startswith("http"):
            return enc["href"]
    for link in entry.get("links", []):
        if link.get("type", "").startswith("audio/") and link.get("href", "").startswith("http"):
            return link["href"]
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
                title = (entry.get("title") or "").strip()
                link = (entry.get("link") or src["homepage"]).strip()
                if not title:
                    continue
                published = entry.get("published") or entry.get("updated") or ""
                author = entry.get("author") or src["name"]
                items.append(
                    {
                        "id": stable_id(src["id"], link + title),
                        "title": title,
                        "link": link,
                        "author": author,
                        "published": published,
                        "excerpt": clean_text(entry.get("summary", "")),
                        "image": extract_image(entry),
                        "audio": extract_audio(entry) if src.get("type") == "podcast" else "",
                    }
                )
            if items:
                return items
        except Exception as exc:
            last_err = exc
    raise RuntimeError(str(last_err or "Empty RSS feed"))


def capture_screenshots(sources: dict) -> dict:
    """Capture above-the-fold WebP screenshots for visual sources with anti-bot detection."""
    status_map = {}
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("[INFO] Playwright not installed; skipping live screenshots.")
        return status_map

    CAPTURES_DIR.mkdir(parents=True, exist_ok=True)
    visual_sources = [s for s in sources.values() if s.get("type") == "article"]

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )

        for src in visual_sources:
            sid = src["id"]
            vp_mode = src.get("viewport", "desktop")
            if vp_mode == "mobile":
                vp = {"width": 412, "height": 740}
                ua = (
                    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
                    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1"
                )
                target_w = 560
            elif vp_mode == "tablet":
                vp = {"width": 900, "height": 680}
                ua = HEADERS["User-Agent"]
                target_w = 820
            else:
                vp = {"width": 1280, "height": 800}
                ua = HEADERS["User-Agent"]
                target_w = 960

            out_file = CAPTURES_DIR / f"{sid}.webp"
            context = None
            try:
                context = browser.new_context(
                    viewport=vp,
                    user_agent=ua,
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
                page.goto(src["homepage"], wait_until="domcontentloaded", timeout=22000)
                page.wait_for_timeout(2400)

                title_lower = (page.title() or "").lower()
                body_sample = (page.inner_text("body")[:600] if page.locator("body").count() else "").lower()
                combined = f"{title_lower} {body_sample}"
                if any(phrase in combined for phrase in BLOCK_PHRASES) or len(body_sample.strip()) < 60:
                    raise ValueError("Anti-bot or empty gate detected")

                page.add_style_tag(content=CONSENT_HIDE_CSS)
                page.wait_for_timeout(400)

                png_bytes = page.screenshot(type="png", full_page=False)
                img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
                if img.width > target_w:
                    ratio = target_w / img.width
                    img = img.resize((target_w, int(img.height * ratio)), Image.LANCZOS)
                img.save(out_file, format="WEBP", quality=76, method=5)
                status_map[sid] = f"./data/captures/{sid}.webp"
                print(f"[CAPTURE OK] {src['name']} -> {out_file} ({out_file.stat().st_size // 1024} KB)")
            except Exception as exc:
                if out_file.exists():
                    status_map[sid] = f"./data/captures/{sid}.webp"
                    print(f"[CAPTURE KEEP PREV] {src['name']} ({exc})")
                else:
                    status_map[sid] = ""
                    print(f"[CAPTURE SKIP] {src['name']} ({exc})")
            finally:
                if context:
                    context.close()

        browser.close()
    return status_map


def main():
    parser = argparse.ArgumentParser(description="Build DollarNewsstand daily snapshot.")
    parser.add_argument("--skip-screenshots", action="store_true", help="Only fetch RSS feeds without Playwright")
    args = parser.parse_args()

    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    prev = load_previous_manifest()
    prev_sources = prev.get("sources", {})

    capture_map = {}
    if not args.skip_screenshots:
        capture_map = capture_screenshots(cfg["sources"])
    else:
        for sid in cfg["sources"]:
            f = CAPTURES_DIR / f"{sid}.webp"
            if f.exists():
                capture_map[sid] = f"./data/captures/{sid}.webp"

    out_sources = {}
    for sid, src in cfg["sources"].items():
        prev_entry = prev_sources.get(sid, {})
        try:
            items = fetch_rss_items(src)
            print(f"[RSS OK] {src['name']}: {len(items)} items")
        except Exception as exc:
            items = prev_entry.get("items", [])
            print(f"[RSS WARN] {src['name']} failed ({exc}); kept {len(items)} cached items")

        out_sources[sid] = {
            **src,
            "capture": capture_map.get(sid, prev_entry.get("capture", "")),
            "items": items,
        }

    manifest = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "meta": cfg["meta"],
        "tiers": cfg["tiers"],
        "sources": out_sources,
    }

    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Snapshot manifest written to {MANIFEST_PATH}")


if __name__ == "__main__":
    main()
