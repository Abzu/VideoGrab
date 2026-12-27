import json
import re
import time
from urllib.parse import urljoin, urlparse
from playwright.sync_api import sync_playwright

BASE_URL = "https://speedporn.net"
START_PAGES = 30
OUTPUT_FILE = "videos.json"

# Standard selectors (kept first)
CARD_SELECTOR = "article, .video-block, .thumb-block, .loop-video, .video-item, .post"
DURATION_SELECTOR = ".duration, .time, .video-duration, .length, span[class*='dur']"
TAG_SELECTOR = "a[rel='tag'], .tags a, .video-tags a, a[href*='/tag/'], a[href*='/genres/']"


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


def looks_like_video_url(href: str, base_netloc: str) -> bool:
    """Fallback heuristic if standard card selectors find nothing."""
    if not href:
        return False
    parsed = urlparse(urljoin(BASE_URL, href))
    if parsed.netloc and base_netloc not in parsed.netloc:
        return False
    path = parsed.path.lower()
    ignore = (
        "/page/", "/tag/", "/tags/", "/category/", "/categories/",
        "/genres/", "/actor/", "/actors/", "/studio/", "/studios/",
        "/wp-", "/login", "/register", "/search", "/about", "/contact",
        "/dmca", "/privacy", "/terms", "/feed",
    )
    if path in ("", "/") or any(bad in path for bad in ignore):
        return False
    return len(path.strip("/")) > 5


def scrape():
    videos = {}
    base_netloc = urlparse(BASE_URL).netloc

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        )
        page = context.new_page()
        page.route("**/*.{mp4,webm,woff,woff2,css}", lambda route: route.abort())

        for page_num in range(1, START_PAGES + 1):
            url = BASE_URL if page_num == 1 else f"{BASE_URL}/page/{page_num}/"
            print(f"\n--- Scanning page {page_num}: {url} ---")
            try:
                resp = page.goto(url, wait_until="domcontentloaded", timeout=30000)
                time.sleep(2.5)
                status = resp.status if resp else "None"
                title = page.title()
                html_len = len(page.content())
                print(f"HTTP Status: {status} | Title: {title!r} | HTML length: {html_len}")

                # Check for common bot/challenge pages
                if any(k in title.lower() for k in ("just a moment", "attention required", "cloudflare", "access denied", "forbidden")):
                    print("BLOCKED: Site returned a bot-protection / challenge page to GitHub's IP.")
                    break
            except Exception as e:
                print(f"Failed to load {url}: {e}")
                continue

            cards = page.locator(CARD_SELECTOR).all()
            print(f"Cards matched by CARD_SELECTOR: {len(cards)}")

            if cards:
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
                    vid_title = (
                        link_el.get_attribute("title")
                        or link_el.inner_text().strip()
                        or "Untitled"
                    )
                    thumb = ""
                    img_el = card.locator("img").first
                    if img_el.count():
                        thumb = img_el.get_attribute("data-src") or img_el.get_attribute("src") or ""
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
                        "tags": [],
                    }
            else:
                # Diagnostic fallback: scan all anchors with images inside
                print("No cards matched standard selectors. Trying fallback link scan...")
                anchors = page.locator("a:has(img)").all()
                print(f"Found {len(anchors)} image links on page.")
                for a in anchors[:5]:
                    print(f"  Sample href: {a.get_attribute('href')} | title: {a.get_attribute('title')!r}")
                for a in anchors:
                    href = a.get_attribute("href")
                    if not looks_like_video_url(href, base_netloc):
                        continue
                    full_url = urljoin(BASE_URL, href)
                    if full_url in videos:
                        continue
                    img = a.locator("img").first
                    vid_title = (
                        a.get_attribute("title")
                        or img.get_attribute("alt")
                        or a.inner_text().strip()
                        or "Untitled"
                    )
                    thumb = img.get_attribute("data-src") or img.get_attribute("src") or ""
                    videos[full_url] = {
                        "title": vid_title,
                        "url": full_url,
                        "thumbnail": thumb,
                        "duration_text": "",
                        "duration_sec": 0,
                        "tags": [],
                    }

        print(f"\nTotal unique videos collected: {len(videos)}")

        # Visit each video page for tags + duration
        for idx, (vid_url, data) in enumerate(videos.items(), 1):
            try:
                page.goto(vid_url, wait_until="domcontentloaded", timeout=20000)
                tag_els = page.locator(TAG_SELECTOR).all()
                tags = sorted(list({el.inner_text().strip().lower() for el in tag_els if el.inner_text().strip()}))
                data["tags"] = tags

                if data["duration_sec"] == 0:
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

                print(f"  [{idx}/{len(videos)}] {data['title'][:45]} — {len(tags)} tags | {data['duration_text']}")
                time.sleep(0.5)
            except Exception as e:
                print(f"  [{idx}/{len(videos)}] Error on {vid_url}: {e}")

        browser.close()

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(list(videos.values()), f, indent=2)
    print(f"Saved {len(videos)} videos to {OUTPUT_FILE}")


if __name__ == "__main__":
    scrape()
