"""
auto_news_fetcher.py — MBC Live News Seeder
"""

import os
import re
import sys
import time
import requests
from datetime import datetime
from pathlib import Path
from dotenv import load_dotenv

# Load env before importing application
_base = Path(__file__).resolve().parent
for _env_name in [".env", "_env"]:
    _env_path = _base / _env_name
    if _env_path.exists():
        load_dotenv(dotenv_path=str(_env_path), override=True)
        break
else:
    load_dotenv()

# Import Flask app (this corrupts sys.modules['argparse'] on Python 3.14)
from application import app, db, Post, Category

# Force-reload argparse after application import has corrupted it
if "argparse" in sys.modules:
    del sys.modules["argparse"]
import importlib
argparse = importlib.import_module("argparse")

NEWSDATA_KEY = os.environ.get("NEWSDATA_KEY", "")
NEWSDATA_URL = "https://newsdata.io/api/1/news"

CATEGORY_MAP = {
    "top":           "world-news",
    "world":         "world-news",
    "business":      "economy",
    "technology":    "world-news",
    "science":       "world-news",
    "politics":      "politics",
    "sports":        "sports",
    "health":        "world-news",
    "entertainment": "arts-entertainment",
    "crime":         "world-news",
    "environment":   "environment",
}

FETCH_CATEGORIES = ["top", "business", "politics", "sports", "environment"]
FALLBACK_CATEGORY_NAME = "World News"
FALLBACK_CATEGORY_SLUG = "world-news"
MAX_PER_CATEGORY = 5

import re as _re

_JUNK_PATTERNS = [
    r'\bcoupon code',
    r'\bpromo code',
    r'\bvoucher code',
    r'\b\d+%\s*off\b',
    r'\bcoupons? and deals?\b',
    r'\bcoupons? for \w+\b',
    r'\bdeals? for \w+\b',
    r'\bfull service coupon',
    r'\bdiscount code',
    r'\bsponsored content\b',
    r'\bpress release\b',
    r'\bnewswire\b',
    r'\bglobenewswire\b',
    r'\bprnewswire\b',
    r'\bbusiness wire\b',
    r'\bcheck how .+ supports\b',
    r'\bdigestive health\b.*\bworldwide\b',
    r'\bweight loss\b.*\bsupplement\b',
    r'\bketo\b.*\bgummies\b',
]

def _is_junk_title(title: str) -> bool:
    t = title.lower()
    return any(_re.search(p, t) for p in _JUNK_PATTERNS)

def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")

def ensure_category(slug: str, name: str) -> Category:
    cat = Category.query.filter_by(slug=slug).first()
    if not cat:
        cat = Category(name=name, slug=slug)
        db.session.add(cat)
        db.session.commit()
        print(f"  [+] Created category: {name} ({slug})")
    return cat

def fetch_articles(category: str, language: str = "en") -> list:
    params = {"apikey": NEWSDATA_KEY, "category": category, "language": language}
    try:
        resp = requests.get(NEWSDATA_URL, params=params, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        if data.get("status") != "success":
            print(f"  [!] NewsData error for '{category}': {data.get('message', 'unknown')}")
            return []
        return data.get("results", [])
    except requests.RequestException as e:
        print(f"  [!] Network error fetching '{category}': {e}")
        return []

def _scrape_full_text(url: str) -> str:
    if not url:
        return ""
    try:
        import trafilatura
        downloaded = trafilatura.fetch_url(url)
        if not downloaded:
            return ""
        text = trafilatura.extract(downloaded, include_comments=False,
                                   include_tables=False, favor_precision=True)
        if text and len(text.strip()) > 200:
            paras = [p.strip() for p in text.split("\n")
                     if p.strip() and len(p.strip()) > 30]
            return "\n\n".join(paras[:15])
    except Exception:
        pass
    return ""

def build_content(article: dict) -> str:
    orig_url    = (article.get("link") or "").strip()
    source_name = (article.get("source_id") or "the original source").strip()
    body = _scrape_full_text(orig_url)
    if not body:
        raw = article.get("content") or article.get("description") or ""
        body = re.sub(r"\s*Only available in paid plans.*$", "",
                      raw, flags=re.IGNORECASE | re.DOTALL).strip()
        if not body or len(body) < 30:
            body = (article.get("description") or "").strip()
    parts = []
    if body:
        parts.append(body)
    if orig_url:
        parts.append(f"[Read full article on {source_name}]({orig_url})")
    return "\n\n".join(parts) if parts else "No content available."

def seed_articles(language: str = "en") -> int:
    if not NEWSDATA_KEY:
        print("[ERROR] NEWSDATA_KEY is not set. Add it to your .env and retry.")
        return 0
    inserted = 0
    with app.app_context():
        for nd_cat in FETCH_CATEGORIES:
            print(f"\n[→] Fetching category: {nd_cat}")
            articles = fetch_articles(nd_cat, language)
            mbc_slug = CATEGORY_MAP.get(nd_cat, FALLBACK_CATEGORY_SLUG)
            mbc_cat  = Category.query.filter_by(slug=mbc_slug).first()
            if not mbc_cat:
                mbc_cat = ensure_category(FALLBACK_CATEGORY_SLUG, FALLBACK_CATEGORY_NAME)
            count = 0
            for art in articles[:MAX_PER_CATEGORY]:
                title = (art.get("title") or "").strip()
                if not title:
                    continue
                if _is_junk_title(title):
                    print(f"  [x] Junk title, skipping: {title[:60]}")
                    continue
                base_slug = slugify(title)
                if Post.query.filter(Post.slug.like(f"{base_slug}%")).first():
                    print(f"  [=] Already exists, skipping: {title[:60]}")
                    continue
                slug, n = base_slug, 1
                while Post.query.filter_by(slug=slug).first():
                    slug = f"{base_slug}-{n}"
                    n += 1
                content      = build_content(art)
                excerpt      = (art.get("description") or "")[:300] or None
                featured_img = art.get("image_url") or None
                pub_date_str = art.get("pubDate") or ""
                try:
                    created_at = datetime.strptime(pub_date_str, "%Y-%m-%d %H:%M:%S")
                except Exception:
                    created_at = datetime.utcnow()
                post = Post(
                    title=title, slug=slug, content=content, excerpt=excerpt,
                    featured_image=featured_img, category_id=mbc_cat.id,
                    author_name=art.get("source_id") or "MBC News Desk",
                    status="published", is_breaking=(nd_cat == "top"),
                    created_at=created_at,
                )
                db.session.add(post)
                count += 1
                inserted += 1
                print(f"  [+] {title[:70]}")
            if count:
                db.session.commit()
                print(f"  Saved {count} new article(s) under '{mbc_cat.name}'")
            else:
                print(f"  No new articles for '{nd_cat}'")
    return inserted

def run_loop(interval_minutes: int = 10):
    print(f"[MBC Auto-Fetcher] Starting loop — every {interval_minutes} min. Ctrl+C to stop.\n")
    while True:
        print(f"\n{'='*60}")
        print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC] Fetching live news…")
        n = seed_articles()
        print(f"[Done] {n} new article(s) inserted.")
        print(f"Next refresh in {interval_minutes} minute(s)…")
        time.sleep(interval_minutes * 60)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="MBC NewsData.io auto-seeder")
    parser.add_argument("--loop",     action="store_true", help="Run continuously")
    parser.add_argument("--interval", type=int, default=10, help="Loop interval in minutes")
    parser.add_argument("--language", type=str, default="en", help="NewsData language code")
    args = parser.parse_args()
    if args.loop:
        run_loop(args.interval)
    else:
        print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC] Running one-shot seed…")
        n = seed_articles(args.language)
        print(f"\n[Done] {n} new article(s) inserted into MBC database.")