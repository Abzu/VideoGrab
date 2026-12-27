import json
import re
import time
from urllib.parse import urljoin
from playwright.sync_api import sync_playwright

# --- CONFIGURE THESE ---
BASE_URL = "https://speedporn.net"
START_PAGES = 5  # Number of listing pages to crawl
OUTPUT_FILE = "videos.json"

# Inspect a video card on the site and adjust if needed
CARD_SELECTOR = "article, .video-block, .thumb-block, .loop-video"
LINK_SELECTOR = "a"
IMG_SELECTOR = "img"
DURATION_SELECTOR = ".duration, .time, .video-duration"

# On each individual video page, where are the tags?
TAG_SELECTOR = "a[rel='tag'], .tags a, .video-tags a, a[href*='/tag/']"
# ------------------------


def parse_duration_to_seconds(text: str) -> int:
    """Converts 'MM:SS' or 'HH:MM:SS' into total seconds."""
    if not text:
        return 0
    parts = re.findall(r"\d+", text)
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    elif len(parts) == 2:
        return int(parts[0]) * 60 + int(parts[1])
    elif len(parts) == 1:
        return int(parts[0])
    return 0


def scrape():
    videos = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
        )
        page = context.new_page()

        # Block heavy assets so crawling is fast
        page.route("**/*.{mp4,webm,woff,woff2,css}", lambda route: route.abort())

        # Step 1: Collect video links from listing pages
        for page_num in range(1, START_PAGES + 1):
            url = BASE_URL if page_num == 1 else f"{BASE_URL}/page/{page_num}/"
            print(f"Scanning listing page {page_num}: {url}")
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                time.sleep(1.5)
            except Exception as e:
                print(f"  Failed to load {url}: {e}")
                continue

            cards = page.locator(CARD_SELECTOR).all()
            for card in cards:
                link_el = card.locator(LINK_SELECTOR).first
                if not link_el.count():
                    continue
                href = link_el.get_attribute("href")
                if not href or href in videos:
                    continue
                full_url = urljoin(BASE_URL, href)
                title = (
                    link_el.get_attribute("title")
                    or link_el.inner_text().strip()
                    or "Untitled"
                )

                # Thumbnail
                thumb = ""
                img_el = card.locator(IMG_SELECTOR).first
                if img_el.count():
                    thumb = (
                        img_el.get_attribute("data-src")
                        or img_el.get_attribute("src")
                        or ""
                    )

                # Duration
                dur_text = ""
                dur_el = card.locator(DURATION_SELECTOR).first
                if dur_el.count():
                    dur_text = dur_el.inner_text().strip()

                videos[full_url] = {
                    "title": title,
                    "url": full_url,
                    "thumbnail": thumb,
                    "duration_text": dur_text,
                    "duration_sec": parse_duration_to_seconds(dur_text),
                    "tags": [],
                }

        print(f"Found {len(videos)} unique videos. Fetching tags...")

        # Step 2: Visit each video page to grab its full tag list
        for idx, (vid_url, data) in enumerate(videos.items(), 1):
            try:
                page.goto(vid_url, wait_until="domcontentloaded", timeout=20000)
                # Grab tags
                tag_els = page.locator(TAG_SELECTOR).all()
                tags = sorted(
                    list({el.inner_text().strip().lower() for el in tag_els if el.inner_text().strip()})
                )
                data["tags"] = tags

                # Fallback duration from JSON-LD if missing on the listing card
                if data["duration_sec"] == 0:
                    ld_scripts = page.locator("script[type='application/ld+json']").all()
                    for s in ld_scripts:
                        try:
                            ld = json.loads(s.inner_text())
                            if isinstance(ld, dict) and "duration" in ld:
                                # Parses ISO 8601 like PT12M34S
                                m = re.match(
                                    r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?",
                                    str(ld["duration"]),
                                )
                                if m:
                                    h, mi, se = (int(x or 0) for x in m.groups())
                                    data["duration_sec"] = h * 3600 + mi * 60 + se
                                    data["duration_text"] = (
                                        f"{h}:{mi:02d}:{se:02d}" if h else f"{mi}:{se:02d}"
                                    )
                        except Exception:
                            pass

                print(f"  [{idx}/{len(videos)}] {data['title'][:45]} — {len(tags)} tags")
                time.sleep(0.5)  # Be polite to the server
            except Exception as e:
                print(f"  [{idx}/{len(videos)}] Error on {vid_url}: {e}")

        browser.close()

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(list(videos.values()), f, indent=2)
    print(f"Saved {len(videos)} videos to {OUTPUT_FILE}")


if __name__ == "__main__":
    scrape()
