import logging
import os
import re
import time
from urllib.parse import quote_plus

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright


logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


class GoogleMapsImageScraper:
    def __init__(self, headless=True, download_dir="downloaded_images", timeout=30, save_csv=True):
        self.download_dir = download_dir
        self.timeout_ms = timeout * 1000
        self.headless = headless
        self.save_csv = save_csv
        logger.info("[PLAYWRIGHT] Initializing scraper runtime")
        self._playwright = sync_playwright().start()
        logger.info("[PLAYWRIGHT] Playwright started")
        self._browser = self._playwright.chromium.launch(
            headless=headless,
            timeout=self.timeout_ms,
            args=[
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--disable-setuid-sandbox",
                "--no-sandbox",
                "--no-zygote",
            ],
        )
        logger.info("[PLAYWRIGHT] Chromium launched")
        self._context = self._browser.new_context(
            locale="en-US",
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/126.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1920, "height": 1080},
        )
        logger.info("[PLAYWRIGHT] Browser context created")
        self.page = self._context.new_page()
        logger.info("[PLAYWRIGHT] Page created")

        if not os.path.exists(download_dir):
            os.makedirs(download_dir)

    def close(self):
        try:
            self.page.close()
        except Exception:
            pass
        try:
            self._context.close()
        except Exception:
            pass
        try:
            self._browser.close()
        except Exception:
            pass
        try:
            self._playwright.stop()
        except Exception:
            pass

    def extract_urls_only(self, location_name, max_images=None, show_progress=False, callback=None, skip_images=0):
        return self.fast_extract_urls(
            location_name,
            max_images=max_images or 20,
            callback=callback,
            skip_images=skip_images,
        )

    def fast_extract_urls(self, location_name, max_images=20, callback=None, skip_images=0):
        target_count = max_images or 20
        accepted_urls = []
        accepted_set = set()
        skipped_set = set()
        processed_set = set()

        try:
            logger.info("[PLAYWRIGHT] Starting extraction for '%s' (skip_images=%s)", location_name, skip_images)
            self.page.goto("https://www.google.com/maps", wait_until="domcontentloaded", timeout=self.timeout_ms)
            logger.info("[PLAYWRIGHT] Google Maps loaded for '%s'", location_name)
            self._accept_consent_if_needed()
            self._search_location(location_name)
            self._open_place_if_results_listed()
            self._open_photos_section(location_name)

            stagnant_rounds = 0

            for attempt in range(30):
                raw_urls = self._extract_candidate_urls()
                accepted_before = len(accepted_urls)

                for raw_url in raw_urls:
                    high_res_url = self._to_high_res(raw_url)
                    if not high_res_url or high_res_url in processed_set:
                        continue

                    processed_set.add(high_res_url)

                    if len(processed_set) <= skip_images:
                        skipped_set.add(high_res_url)
                        continue

                    if callback and callback(high_res_url) is False:
                        skipped_set.add(high_res_url)
                        continue

                    if high_res_url not in accepted_set:
                        accepted_set.add(high_res_url)
                        accepted_urls.append(high_res_url)

                    if len(accepted_urls) >= target_count:
                        logger.info("[PLAYWRIGHT] Reached target image count for '%s'", location_name)
                        return accepted_urls[:target_count]

                if len(accepted_urls) == accepted_before:
                    stagnant_rounds += 1
                else:
                    stagnant_rounds = 0

                logger.info(
                    "[PLAYWRIGHT] '%s' attempt=%s accepted=%s raw=%s stagnant_rounds=%s",
                    location_name,
                    attempt + 1,
                    len(accepted_urls),
                    len(raw_urls),
                    stagnant_rounds,
                )

                if stagnant_rounds >= 4:
                    break

                self._scroll_photo_views()
                self.page.wait_for_timeout(1200)

            logger.info(
                "[PLAYWRIGHT] Finished extraction for '%s' with %s accepted URLs",
                location_name,
                len(accepted_urls),
            )
            return accepted_urls[:target_count]
        except Exception as exc:
            logger.error("[PLAYWRIGHT] Extraction failed for '%s': %s", location_name, exc)
            raise

    def _accept_consent_if_needed(self):
        consent_selectors = [
            "button:has-text('Accept all')",
            "button:has-text('I agree')",
            "button[aria-label='Accept all']",
        ]
        for selector in consent_selectors:
            try:
                button = self.page.locator(selector).first
                if button.is_visible(timeout=1500):
                    button.click(timeout=2000)
                    self.page.wait_for_timeout(1000)
                    logger.info("[PLAYWRIGHT] Accepted consent dialog")
                    return
            except Exception:
                continue

    def _search_location(self, location_name):
        search_box = self.page.locator("input#searchboxinput, input[name='q']").first
        search_box.wait_for(state="visible", timeout=self.timeout_ms)
        search_box.fill(location_name)
        search_box.press("Enter")
        self.page.wait_for_timeout(3000)

    def _open_place_if_results_listed(self):
        result_selectors = [
            "a.hfpxzc",
            "a[href*='/place/']",
            "div[role='article'] a",
        ]
        for selector in result_selectors:
            try:
                result = self.page.locator(selector).first
                if result.count() and result.is_visible(timeout=1500):
                    result.click(timeout=3000)
                    self.page.wait_for_timeout(3000)
                    return
            except Exception:
                continue

    def _open_photos_section(self, location_name):
        photo_selectors = [
            "button[aria-label*='Photos']",
            "button[aria-label*='photos']",
            "button:has-text('Photos')",
            "a[href*='/photos']",
            "[role='tab']:has-text('Photos')",
        ]
        for selector in photo_selectors:
            try:
                element = self.page.locator(selector).first
                if element.count() and element.is_visible(timeout=2500):
                    element.click(timeout=3000)
                    self.page.wait_for_timeout(3000)
                    logger.info("[PLAYWRIGHT] Opened photos section for '%s' with selector %s", location_name, selector)
                    return
            except Exception:
                continue

        clicked = self.page.evaluate(
            """
            () => {
              const normalized = (value) => (value || '').trim().toLowerCase();
              const candidates = Array.from(document.querySelectorAll('button, a, div[role="tab"], div[role="button"]'));
              for (const el of candidates) {
                const text = normalized(el.textContent);
                const aria = normalized(el.getAttribute('aria-label'));
                const href = normalized(el.getAttribute('href'));
                if (text === 'photos' || aria.includes('photos') || href.includes('/photos')) {
                  el.click();
                  return true;
                }
              }
              return false;
            }
            """
        )
        if clicked:
            self.page.wait_for_timeout(3000)
            logger.info("[PLAYWRIGHT] Opened photos section for '%s' with JS fallback", location_name)
            return

        raise PlaywrightTimeoutError("Could not open Google Maps photos section")

    def _scroll_photo_views(self):
        self.page.evaluate(
            """
            () => {
              const selectors = [
                'div[role="main"]',
                'div[role="feed"]',
                'div.m6QErb.DxyBCb.kA9KIf.dS8AEf',
                'div.m6QErb[tabindex="0"]',
                'div[aria-label*="Photos"]',
              ];

              for (const selector of selectors) {
                document.querySelectorAll(selector).forEach((el) => {
                  el.scrollTop = el.scrollHeight;
                });
              }

              window.scrollBy(0, window.innerHeight);
            }
            """
        )

    def _extract_candidate_urls(self):
        raw_urls = self.page.evaluate(
            """
            () => {
              const urls = new Set();
              const isGoogleImage = (value) => {
                if (!value) return false;
                return (
                  value.includes('googleusercontent.com') ||
                  value.includes('lh3.google') ||
                  value.includes('lh5.google') ||
                  value.includes('lh6.google')
                );
              };

              document.querySelectorAll('img').forEach((img) => {
                const values = [
                  img.src,
                  img.currentSrc,
                  img.getAttribute('data-src'),
                  img.getAttribute('data-original'),
                ];

                values.forEach((value) => {
                  if (isGoogleImage(value)) urls.add(value);
                });

                const srcset = img.getAttribute('srcset') || '';
                srcset.split(',').forEach((entry) => {
                  const candidate = entry.trim().split(' ')[0];
                  if (isGoogleImage(candidate)) urls.add(candidate);
                });
              });

              document.querySelectorAll('[style*="background"]').forEach((node) => {
                const style = node.getAttribute('style') || '';
                const match = style.match(/url\\(["']?(https?:[^"')]+)["']?\\)/);
                if (match && isGoogleImage(match[1])) urls.add(match[1]);
              });

              return Array.from(urls);
            }
            """
        )
        return raw_urls or []

    def _to_high_res(self, url):
        if not url:
            return None
        normalized = re.sub(r"=(w\\d+-h\\d+|w\\d+|h\\d+|s\\d+)(.*)", "=w0-h0-k-no", url)
        if "googleusercontent.com" not in normalized and "lh" not in normalized:
            return None
        return normalized
