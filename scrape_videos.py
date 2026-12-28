import json
import os
import re
import time
from urllib.parse import urljoin, urlparse
from playwright.sync_api import sync_playwright

BASE_URL = "https://speedporn.net/category/gay-porn-movies/"
START_PAGE = 1     # First listing page to scan (inclusive)
END_PAGE = 58      # Last listing page to scan (inclusive)
OUTPUT_FILE = "videos.json"
SAVE_EVERY = 15    # Checkpoint videos.json every N videos
MAX_PER_RUN = 1000  # Cap individual video pages fetched per run

CARD_SELECTOR = "article, .video-block, .thumb-block, .loop-video, .video-item, .post"
DURATION_SELECTOR = ".duration, .time, .video-duration, .length, span[class*='dur']"
TAG_SELECTOR = "a[rel='tag'], .tags a, .video-tags a, a[href*='/tag/'], a[href*='/genres/']"
STUDIO_SELECTOR = "a[href*='/studio/'], a[href*='/studios/'], .video-studio a, .studio a"
ACTOR_SELECTOR = (
    "a[href*='/actor/'], a[href*='/actors/'], "
    "a[href*='/pornstar/'], a[href*='/pornstars/'], "
    "a[href*='/model/'], a[href*='/models/'], "
    "a[href*='/cast/'], .actors a, .video-actors a, .pornstars a"
)


def parse_duration_to_seconds(text: str) -> int:
    if not text:
        return 0
    parts = re.findall(r"\d+", text)
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    if len(parts) == 2:
        return int(parts[0]) * 60 + int(parts[1])
    if len(parts) == 1:
        return int(parts[0])
    return 0


def looks_like_bad_title(t: str) -> bool:
    """Detects titles that are just year/duration digits like '202619:00'."""
    if not t:
        return True
    cleaned = re.sub(r"[\s:0-9]", "", t)
    return len(cleaned) < 2


def load_existing(path: str) -> dict:
    if not os.path.exists(path):
        print(f"No existing {path} found. Starting fresh.")
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            items = json.load(f)
        if not isinstance(items, list):
            return {}
        existing = {item["url"]: item for item in items if isinstance(item, dict) and item.get("url")}
        print(f"Loaded {len(existing)} existing videos from {path}.")
        return existing
    except Exception as e:
        print(f"Could not read existing {path} ({e}). Starting fresh.")
        return {}


def save_progress(videos: dict):
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(list(videos.values()), f, indent=2)


def scrape():
    if START_PAGE < 1 or END_PAGE < START_PAGE:
        raise ValueError(f"Invalid page range: START_PAGE={START_PAGE}, END_PAGE={END_PAGE}")

    videos = load_existing(OUTPUT_FILE)
    base_netloc = urlparse(BASE_URL).netloc
    new_urls = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        )
        page = context.new_page()

        # Block third-party domains, images, video, fonts, and CSS so pages don't hang
        def route_handler(route):
            req_url = route.request.url
            req_type = route.request.resource_type
            if req_type in ("image", "media", "font", "stylesheet"):
                return route.abort()
            if base_netloc not in req_url:
                return route.abort()
            return route.continue_()

        page.route("**/*", route_handler)

        # Step 1: Collect video links from the defined listing page range
        print(f"Scanning listing pages {START_PAGE} through {END_PAGE}...")
        for page_num in range(START_PAGE, END_PAGE + 1):
            url = BASE_URL if page_num == 1 else f"{BASE_URL}/page/{page_num}/"
            print(f"\n--- Scanning page {page_num} ({START_PAGE}–{END_PAGE}): {url} ---")
            try:
                resp = page.goto(url, wait_until="domcontentloaded", timeout=20000)
                time.sleep(1.0)
                status = resp.status if resp else "None"
                title = page.title()
                print(f"HTTP Status: {status} | Title: {title!r}")
                if any(k in title.lower() for k in ("just a moment", "attention required", "cloudflare", "access denied", "forbidden")):
                    print("BLOCKED: Site returned a bot-protection / challenge page.")
                    break
            except Exception as e:
                print(f"Failed to load {url}: {e}")
                continue

            cards = page.locator(CARD_SELECTOR).all()
            print(f"Cards matched: {len(cards)}")
            for card in cards:
                link_el = card.locator("a").first
                if not link_el.count():
                    continue
                href = link_el.get_attribute("href")
                if not href:
                    continue
                full_url = urljoin(BASE_URL, href)
                if full_url in videos:
                    continue

                img_el = card.locator("img").first
                thumb = ""
                img_alt = ""
                if img_el.count():
                    thumb = img_el.get_attribute("data-src") or img_el.get_attribute("src") or ""
                    img_alt = (img_el.get_attribute("alt") or "").strip()

                vid_title = (
                    (link_el.get_attribute("title") or "").strip()
                    or img_alt
                    or link_el.inner_text().strip()
                    or "Untitled"
                )
                dur_text = ""
                dur_el = card.locator(DURATION_SELECTOR).first
                if dur_el.count():
                    dur_text = dur_el.inner_text().strip()

                videos[full_url] = {
                    "title": vid_title,
                    "url": full_url,
                    "thumbnail": thumb,
                    "duration_text": dur_text,
                    "duration_sec": parse_duration_to_seconds(dur_text),
                    "studio": "",
                    "actors": [],
                    "tags": [],
                }
                new_urls.append(full_url)

        save_progress(videos)

        # Step 2: Queue new videos + any existing videos missing details or with bad titles
        to_fetch = list(new_urls)
        for u, v in videos.items():
            if u not in to_fetch and (
                not v.get("tags")
                or "studio" not in v
                or "actors" not in v
                or looks_like_bad_title(v.get("title", ""))
            ):
                to_fetch.append(u)

        total_pending = len(to_fetch)
        to_fetch = to_fetch[:MAX_PER_RUN]
        remaining = max(0, total_pending - len(to_fetch))

        print(
            f"\nNew videos found: {len(new_urls)} | "
            f"Pending details: {total_pending} | "
            f"Fetching this run: {len(to_fetch)} ({remaining} left for next run)"
        )

        consecutive_errors = 0
        for idx, vid_url in enumerate(to_fetch, 1):
            data = videos[vid_url]
            try:
                page.goto(vid_url, wait_until="domcontentloaded", timeout=15000)

                if looks_like_bad_title(data.get("title", "")):
                    h1 = page.locator("h1").first
                    if h1.count():
                        h1_text = h1.inner_text().strip()
                        if h1_text:
                            data["title"] = h1_text

                tag_els = page.locator(TAG_SELECTOR).all()
                tags = sorted(list({el.inner_text().strip().lower() for el in tag_els if el.inner_text().strip()}))
                data["tags"] = tags

                studio_el = page.locator(STUDIO_SELECTOR).first
                data["studio"] = studio_el.inner_text().strip() if studio_el.count() else ""

                actor_els = page.locator(ACTOR_SELECTOR).all()
                actors = sorted(list({el.inner_text().strip() for el in actor_els if el.inner_text().strip()}))
                data["actors"] = actors

                if data.get("duration_sec", 0) == 0:
                    ld_scripts = page.locator("script[type='application/ld+json']").all()
                    for s in ld_scripts:
                        try:
                            ld = json.loads(s.inner_text())
                            if isinstance(ld, dict) and "duration" in ld:
                                m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", str(ld["duration"]))
                                if m:
                                    h, mi, se = (int(x or 0) for x in m.groups())
                                    data["duration_sec"] = h * 3600 + mi * 60 + se
                                    data["duration_text"] = f"{h}:{mi:02d}:{se:02d}" if h else f"{mi}:{se:02d}"
                        except Exception:
                            pass

                consecutive_errors = 0
                print(
                    f"  [{idx}/{len(to_fetch)}] {data['title'][:36]} — "
                    f"{len(tags)} tags | {len(actors)} actors | {data['studio'] or 'No studio'}"
                )
                time.sleep(0.75)
            except Exception as e:
                consecutive_errors += 1
                print(f"  [{idx}/{len(to_fetch)}] Error on {vid_url}: {e}")
                time.sleep(2.0)
                if consecutive_errors >= 5:
                    print("  Multiple timeouts in a row — pausing 15s and saving progress...")
                    save_progress(videos)
                    time.sleep(15)
                    consecutive_errors = 0

            if idx % SAVE_EVERY == 0:
                save_progress(videos)

        browser.close()

    save_progress(videos)
    print(f"\nSaved {len(videos)} total videos to {OUTPUT_FILE} ({remaining} still pending).")


if __name__ == "__main__":
    scrape()
