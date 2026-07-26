import asyncio
import logging
import os
import re
from urllib.parse import quote_plus

from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright


logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


class GoogleMapsImageScraper:
    def __init__(self, headless=True, download_dir=None, timeout=30, save_csv=False):
        self.download_dir = download_dir
        self.timeout_ms = timeout * 1000
        self.navigation_timeout_ms = max(self.timeout_ms, 90000)
        self.launch_timeout_ms = max(self.timeout_ms, 120000)
        self.headless = headless
        self.save_csv = save_csv

        if download_dir and not os.path.exists(download_dir):
            os.makedirs(download_dir)

    def close(self):
        return None

    def extract_urls_only(self, location_name, max_images=None, show_progress=False, callback=None, skip_images=0):
        return self.fast_extract_urls(
            location_name,
            max_images=max_images or 20,
            callback=callback,
            skip_images=skip_images,
        )

    def fast_extract_urls(self, location_name, max_images=20, callback=None, skip_images=0):
        logger.info("[PLAYWRIGHT] Starting async extraction runtime for '%s'", location_name)
        return asyncio.run(
            self._fast_extract_urls_async(
                location_name=location_name,
                max_images=max_images or 20,
                callback=callback,
                skip_images=skip_images,
            )
        )

    async def _fast_extract_urls_async(self, location_name, max_images, callback, skip_images):
        target_count = max_images or 20
        accepted_urls = []
        accepted_set = set()
        processed_set = set()

        logger.info("[PLAYWRIGHT] Initializing scraper runtime")
        async with async_playwright() as playwright:
            logger.info("[PLAYWRIGHT] Playwright started")
            executable_path = self._resolve_chromium_executable()
            logger.info("[PLAYWRIGHT] Launching Chromium with executable=%s", executable_path)
            browser = await playwright.chromium.launch(
                executable_path=executable_path,
                headless=self.headless,
                timeout=self.launch_timeout_ms,
                chromium_sandbox=False,
                args=[
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                    "--disable-setuid-sandbox",
                    "--disable-background-networking",
                    "--disable-background-timer-throttling",
                    "--disable-breakpad",
                    "--disable-default-apps",
                    "--disable-extensions",
                    "--disable-features=Translate,OptimizationHints,PaintHolding",
                    "--disable-hang-monitor",
                    "--disable-popup-blocking",
                    "--disable-renderer-backgrounding",
                    "--force-color-profile=srgb",
                    "--metrics-recording-only",
                    "--mute-audio",
                    "--no-first-run",
                    "--no-sandbox",
                    "--password-store=basic",
                    "--use-mock-keychain",
                ],
            )
            logger.info("[PLAYWRIGHT] Chromium launched")

            try:
                context = await browser.new_context(
                    locale="en-US",
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/126.0.0.0 Safari/537.36"
                    ),
                    viewport={"width": 1920, "height": 1080},
                )
                logger.info("[PLAYWRIGHT] Browser context created")
                page = await context.new_page()
                logger.info("[PLAYWRIGHT] Page created")
                page.set_default_timeout(15000)
                page.set_default_navigation_timeout(self.navigation_timeout_ms)

                logger.info("[PLAYWRIGHT] Starting extraction for '%s' (skip_images=%s)", location_name, skip_images)
                await self._open_best_matching_place(page, location_name)

                stagnant_rounds = 0
                entered_photo_surface = False

                for attempt in range(30):
                    raw_urls = await self._extract_candidate_urls(page)
                    accepted_before = len(accepted_urls)

                    for raw_url in raw_urls:
                        high_res_url = self._to_high_res(raw_url)
                        if not high_res_url or high_res_url in processed_set:
                            continue

                        processed_set.add(high_res_url)

                        if len(processed_set) <= skip_images:
                            continue

                        if callback and callback(high_res_url) is False:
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

                    if stagnant_rounds >= 2 and not entered_photo_surface:
                        try:
                            await self._open_photos_section(page, location_name)
                            await self._enter_gallery_view_if_possible(page, location_name)
                            entered_photo_surface = True
                            stagnant_rounds = 0
                            logger.info(
                                "[PLAYWRIGHT] Entered photo surface for '%s' after place-page extraction stalled",
                                location_name,
                            )
                            continue
                        except Exception as exc:
                            entered_photo_surface = True
                            logger.warning(
                                "[PLAYWRIGHT] Photo surface fallback failed for '%s': %s",
                                location_name,
                                exc,
                            )

                    if stagnant_rounds >= 4:
                        break

                    if entered_photo_surface:
                        await self._scroll_photo_views(page)
                    else:
                        await self._scroll_place_surface(page)
                    await page.wait_for_timeout(1200)

                logger.info(
                    "[PLAYWRIGHT] Finished extraction for '%s' with %s accepted URLs",
                    location_name,
                    len(accepted_urls),
                )
                return accepted_urls[:target_count]
            except Exception as exc:
                logger.error("[PLAYWRIGHT] Extraction failed for '%s': %s", location_name, exc)
                raise
            finally:
                await browser.close()

    def _resolve_chromium_executable(self):
        candidates = [
            os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE"),
            "/ms-playwright/chromium-1228/chrome-linux/chrome",
            "/ms-playwright/chromium-1228/chrome-linux64/chrome",
            "/usr/bin/chromium",
            "/usr/bin/google-chrome",
        ]

        for candidate in candidates:
            if candidate and os.path.exists(candidate):
                return candidate

        logger.info("[PLAYWRIGHT] No explicit Chromium executable found, using Playwright default")
        return None

    def _build_maps_search_url(self, location_name):
        return f"https://www.google.com/maps/search/{quote_plus(location_name)}"

    def _candidate_query_variants(self, location_name):
        raw = (location_name or "").strip()
        if not raw:
            return []

        variants = [raw]
        normalized = " ".join(self._normalize_tokens(raw))

        if "old city" in raw.lower():
            variants.extend(
                [
                    raw.replace("Old City", "Old Town").replace("old city", "old town"),
                    raw.replace("Old City", "Historic Center").replace("old city", "historic center"),
                ]
            )

        if normalized == "baku old city":
            variants.extend(
                [
                    "Icherisheher Baku",
                    "İçərişəhər Baku",
                    "Baku Old Town",
                ]
            )

        deduped = []
        seen = set()
        for variant in variants:
            cleaned = (variant or "").strip()
            key = cleaned.lower()
            if not cleaned or key in seen:
                continue
            seen.add(key)
            deduped.append(cleaned)
        return deduped

    def _normalize_tokens(self, value):
        return [token for token in re.split(r"[^a-z0-9]+", (value or "").lower()) if token]

    def _score_result_text(self, text_blob, query_tokens):
        haystack = (text_blob or "").lower()
        score = 0
        for token in query_tokens:
            if token in haystack:
                score += 2 if len(token) > 3 else 1
        if "baku old city" in haystack:
            score += 4
        penalty_terms = self._penalty_terms_for_query(query_tokens)
        for term in penalty_terms:
            if term in haystack:
                score -= 4
        return score

    def _default_penalty_terms(self):
        return [
            "tour",
            "tours",
            "agency",
            "hotel",
            "inn",
            "apartment",
            "rental",
            "rent",
            "hostel",
            "villa",
            "guest house",
            "airbnb",
            "holiday apartment",
            "property",
            "booking",
        ]

    def _penalty_terms_for_query(self, query_tokens):
        query_set = set(query_tokens or [])
        penalty_terms = []
        for term in self._default_penalty_terms():
            term_tokens = set(self._normalize_tokens(term))
            if term_tokens and term_tokens.issubset(query_set):
                continue
            penalty_terms.append(term)
        return penalty_terms

    async def _page_text_blob(self, page):
        try:
            title = await page.title()
        except Exception:
            title = ""
        try:
            heading = await page.locator("h1").first.inner_text(timeout=2000)
        except Exception:
            heading = ""
        return " ".join(filter(None, [title, heading]))

    def _is_bad_destination_match(self, text_blob, query_tokens):
        haystack = (text_blob or "").lower()
        score = self._score_result_text(haystack, query_tokens)
        has_penalty = any(term in haystack for term in self._penalty_terms_for_query(query_tokens))
        return score <= 0 or has_penalty

    async def _accept_consent_if_needed(self, page):
        consent_selectors = [
            "button:has-text('Accept all')",
            "button:has-text('I agree')",
            "button[aria-label='Accept all']",
        ]
        for selector in consent_selectors:
            try:
                button = page.locator(selector).first
                if await button.is_visible(timeout=1500):
                    await button.click(timeout=2000)
                    await page.wait_for_timeout(1000)
                    logger.info("[PLAYWRIGHT] Accepted consent dialog")
                    return
            except Exception:
                continue

    async def _open_best_matching_place(self, page, location_name):
        for query in self._candidate_query_variants(location_name):
            search_url = self._build_maps_search_url(query)
            logger.info("[PLAYWRIGHT] Opening search URL for '%s': %s", query, search_url)
            await page.goto(search_url, wait_until="commit", timeout=self.navigation_timeout_ms)
            await page.wait_for_timeout(5000)
            logger.info("[PLAYWRIGHT] Google Maps search URL loaded for '%s'", query)
            await self._accept_consent_if_needed(page)

            if await self._open_place_if_results_listed(page, location_name, search_url, query):
                return

        logger.info("[PLAYWRIGHT] No strongly matching place result found for '%s'; staying on current page", location_name)

    async def _open_place_if_results_listed(self, page, location_name, search_url, active_query):
        query_tokens = self._normalize_tokens(location_name)
        result_selectors = [
            "a.hfpxzc",
            "a[href*='/place/']",
            "div[role='article'] a",
        ]
        for selector in result_selectors:
            try:
                results = page.locator(selector)
                count = min(await results.count(), 12)
                ranked = []
                for index in range(count):
                    candidate = results.nth(index)
                    if not await candidate.is_visible(timeout=1500):
                        continue
                    href = await candidate.get_attribute("href")
                    text_blob = " ".join(
                        filter(
                            None,
                            [
                                await candidate.inner_text(),
                                await candidate.get_attribute("aria-label"),
                                href,
                            ],
                        )
                    )
                    if not href or "/maps/place/" not in href:
                        continue
                    ranked.append((self._score_result_text(text_blob, query_tokens), href, text_blob[:160]))

                ranked.sort(reverse=True)
                for score, href, preview in ranked:
                    if score <= 0:
                        continue
                    await page.goto(href, wait_until="commit", timeout=self.navigation_timeout_ms)
                    await page.wait_for_timeout(3000)
                    page_text = await self._page_text_blob(page)
                    if self._is_bad_destination_match(page_text, query_tokens):
                        logger.info(
                            "[PLAYWRIGHT] Rejected place result using selector %s score=%s query=%s preview=%s",
                            selector,
                            score,
                            active_query,
                            preview,
                        )
                        await page.goto(search_url, wait_until="commit", timeout=self.navigation_timeout_ms)
                        await page.wait_for_timeout(3000)
                        continue
                    logger.info(
                        "[PLAYWRIGHT] Opened place result using selector %s score=%s query=%s preview=%s",
                        selector,
                        score,
                        active_query,
                        preview,
                    )
                    return True
            except Exception:
                continue
        return False

    async def _describe_click_target(self, element):
        try:
            return await element.evaluate(
                """
                (node) => ({
                  tag: node.tagName,
                  text: (node.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 120),
                  aria: (node.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim().slice(0, 160),
                  href: (node.getAttribute('href') || '').slice(0, 240),
                  src: (node.getAttribute('src') || '').slice(0, 240),
                  dataItemId: (node.getAttribute('data-item-id') || '').slice(0, 120),
                  jsaction: (node.getAttribute('jsaction') || '').slice(0, 240),
                })
                """
            )
        except Exception:
            return {}

    def _looks_like_sign_in_target(self, meta):
        blob = " ".join(
            filter(
                None,
                [
                    meta.get("text"),
                    meta.get("aria"),
                    meta.get("href"),
                    meta.get("src"),
                    meta.get("dataItemId"),
                    meta.get("jsaction"),
                ],
            )
        ).lower()
        denylist = [
            "sign in",
            "sign_in_media_upload",
            "upload",
            "add a photo",
            "add photos",
            "add photos & videos",
            "contribute",
            "accounts.google.com",
        ]
        return any(token in blob for token in denylist)

    async def _open_photos_section(self, page, location_name):
        photo_selectors = [
            "button[jsaction*='pane.heroHeaderImage.click']",
            "button[aria-label*='Photos']",
            "button[aria-label*='photos']",
            "button:has-text('Photos')",
            "a[href*='/photos']",
            "[role='tab']:has-text('Photos')",
            "img",
        ]
        for selector in photo_selectors:
            try:
                elements = page.locator(selector)
                count = min(await elements.count(), 10)
                for index in range(count):
                    element = elements.nth(index)
                    if not await element.is_visible(timeout=2500):
                        continue
                    meta = await self._describe_click_target(element)
                    if self._looks_like_sign_in_target(meta):
                        continue

                    before_url = page.url
                    await element.click(timeout=3000)
                    await page.wait_for_timeout(3000)

                    if "accounts.google.com" in page.url:
                        logger.info(
                            "[PLAYWRIGHT] Rejected sign-in photo target for '%s' selector=%s meta=%s",
                            location_name,
                            selector,
                            meta,
                        )
                        await page.go_back(wait_until="domcontentloaded", timeout=self.navigation_timeout_ms)
                        await page.wait_for_timeout(2000)
                        continue

                    logger.info(
                        "[PLAYWRIGHT] Opened photos section for '%s' with selector %s meta=%s from=%s to=%s",
                        location_name,
                        selector,
                        meta,
                        before_url,
                        page.url,
                    )
                    return
            except Exception:
                continue

        clicked = await page.evaluate(
            """
            () => {
              const normalized = (value) => (value || '').trim().toLowerCase();
              const candidates = Array.from(document.querySelectorAll('button, a, div[role="tab"], div[role="button"]'));
              for (const el of candidates) {
                const text = normalized(el.textContent);
                const aria = normalized(el.getAttribute('aria-label'));
                const href = normalized(el.getAttribute('href'));
                const blob = `${text} ${aria} ${href}`;
                if (
                  blob.includes('sign in') ||
                  blob.includes('add photos') ||
                  blob.includes('add photo') ||
                  blob.includes('upload') ||
                  blob.includes('contribute') ||
                  blob.includes('sign_in_media_upload') ||
                  blob.includes('accounts.google.com')
                ) {
                  continue;
                }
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
            await page.wait_for_timeout(3000)
            logger.info("[PLAYWRIGHT] Opened photos section for '%s' with JS fallback", location_name)
            return

        await self._log_photo_surface_diagnostics(page, location_name)
        raise PlaywrightTimeoutError("Could not open Google Maps photos section")

    async def _log_photo_surface_diagnostics(self, page, location_name):
        diagnostics = await page.evaluate(
            """
            () => {
              const normalize = (value) => (value || '').replace(/\\s+/g, ' ').trim();
              const extractEntries = (selector, label) =>
                Array.from(document.querySelectorAll(selector))
                  .slice(0, 20)
                  .map((node) => ({
                    kind: label,
                    text: normalize(node.textContent),
                    aria: normalize(node.getAttribute('aria-label')),
                    href: normalize(node.getAttribute('href')),
                    role: normalize(node.getAttribute('role')),
                    dataItemId: normalize(node.getAttribute('data-item-id')),
                    jsaction: normalize(node.getAttribute('jsaction')),
                  }));

              const buttons = extractEntries('button', 'button');
              const links = extractEntries('a', 'link');
              const tabs = extractEntries('[role="tab"]', 'tab');
              const roleButtons = extractEntries('[role="button"]', 'role-button');
              const photoish = [...buttons, ...links, ...tabs, ...roleButtons].filter((entry) => {
                const blob = `${entry.text} ${entry.aria} ${entry.href} ${entry.dataItemId} ${entry.jsaction}`.toLowerCase();
                return blob.includes('photo') || blob.includes('image') || blob.includes('media');
              });

              return {
                currentUrl: window.location.href,
                title: document.title,
                bodyText: normalize(document.body?.innerText || '').slice(0, 800),
                photoish,
                imgCount: document.querySelectorAll('img').length,
                roleImgCount: document.querySelectorAll('div[role="img"]').length,
              };
            }
            """
        )
        logger.warning(
            "[PLAYWRIGHT] Photo diagnostics for '%s' url=%s title=%s imgCount=%s roleImgCount=%s body=%s photoish=%s",
            location_name,
            diagnostics.get("currentUrl"),
            diagnostics.get("title"),
            diagnostics.get("imgCount"),
            diagnostics.get("roleImgCount"),
            diagnostics.get("bodyText", "")[:400],
            diagnostics.get("photoish"),
        )

    async def _enter_gallery_view_if_possible(self, page, location_name):
        if await self._is_in_gallery_view(page):
            logger.info("[PLAYWRIGHT] Already in gallery view for '%s'", location_name)
            return

        tile_selectors = [
            "div.gallery-image-container img",
            "div.photos-album-container img",
            "img.qaFoQ",
            "div[role='img']",
            "img",
        ]

        for selector in tile_selectors:
            try:
                element = page.locator(selector).first
                if await element.count() and await element.is_visible(timeout=2000):
                    await element.click(timeout=3000)
                    await page.wait_for_timeout(3000)
                    if await self._is_in_gallery_view(page):
                        logger.info("[PLAYWRIGHT] Entered gallery view for '%s' with selector %s", location_name, selector)
                        return
            except Exception:
                continue

        logger.info("[PLAYWRIGHT] Did not enter explicit gallery view for '%s'; continuing with current photo surface", location_name)

    async def _is_in_gallery_view(self, page):
        selectors = [
            "button[aria-label='Next photo']",
            "button[aria-label='Next']",
            "div[role='dialog'][aria-label*='photo']",
            "div.gallery-image-high-res",
            "div.YbQ5dc",
        ]
        for selector in selectors:
            try:
                locator = page.locator(selector).first
                if await locator.count() and await locator.is_visible(timeout=1000):
                    return True
            except Exception:
                continue
        return False

    async def _scroll_photo_views(self, page):
        await page.evaluate(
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

    async def _scroll_place_surface(self, page):
        await page.evaluate(
            """
            () => {
              const selectors = [
                'div[role="main"]',
                'div[role="feed"]',
                'div.m6QErb.DxyBCb.kA9KIf.dS8AEf',
                'div.m6QErb[tabindex="0"]',
              ];

              for (const selector of selectors) {
                document.querySelectorAll(selector).forEach((el) => {
                  el.scrollTop = Math.min(el.scrollTop + Math.max(window.innerHeight, 800), el.scrollHeight);
                });
              }

              window.scrollBy(0, Math.max(window.innerHeight, 800));
            }
            """
        )

    async def _extract_candidate_urls(self, page):
        if "accounts.google.com" in page.url:
            logger.warning("[PLAYWRIGHT] Extraction is on a Google sign-in page; returning no candidates")
            return []

        diagnostics = await page.evaluate(
            """
            () => ({
              imgCount: document.querySelectorAll('img').length,
              roleImgCount: document.querySelectorAll('div[role="img"]').length,
              buttonCount: document.querySelectorAll('button').length,
              currentUrl: window.location.href,
              title: document.title,
              bodyText: (document.body?.innerText || '').slice(0, 500),
            })
            """
        )
        logger.info(
            "[PLAYWRIGHT] Diagnostics url=%s title=%s imgCount=%s roleImgCount=%s buttonCount=%s body=%s",
            diagnostics.get("currentUrl"),
            diagnostics.get("title"),
            diagnostics.get("imgCount"),
            diagnostics.get("roleImgCount"),
            diagnostics.get("buttonCount"),
            diagnostics.get("bodyText", "").replace("\n", " ")[:300],
        )

        raw_urls = await page.evaluate(
            """
            () => {
              const urls = new Set();
              const isGoogleImage = (value) => {
                if (!value) return false;
                return (
                  value.includes('googleusercontent.com') ||
                  value.includes('lh3.google') ||
                  value.includes('lh5.google') ||
                  value.includes('lh6.google') ||
                  value.includes('ggpht.com') ||
                  value.includes('streetviewpixels-pa.googleapis.com')
                );
              };

              const collectValue = (value) => {
                if (!value) return;
                if (isGoogleImage(value)) urls.add(value);
              };

              const collectSrcset = (value) => {
                if (!value) return;
                value.split(',').forEach((entry) => {
                  const candidate = entry.trim().split(' ')[0];
                  collectValue(candidate);
                });
              };

              document.querySelectorAll('img').forEach((img) => {
                const values = [
                  img.src,
                  img.currentSrc,
                  img.getAttribute('data-src'),
                  img.getAttribute('data-original'),
                  img.getAttribute('data-lazy-src'),
                  img.getAttribute('data-url'),
                ];

                values.forEach((value) => {
                  collectValue(value);
                });

                collectSrcset(img.getAttribute('srcset'));
              });

              document.querySelectorAll('*').forEach((node) => {
                [
                  'src',
                  'href',
                  'content',
                  'poster',
                  'data-src',
                  'data-original',
                  'data-lazy-src',
                  'data-url',
                  'data-image',
                  'data-thumbnail-url',
                  'aria-label',
                ].forEach((attr) => collectValue(node.getAttribute(attr)));

                collectSrcset(node.getAttribute('srcset'));

                const style = node.getAttribute('style') || '';
                const matches = style.match(/https?:[^"')\\s]+/g) || [];
                matches.forEach((match) => collectValue(match));

                Array.from(node.attributes || []).forEach((attr) => {
                  collectValue(attr.value);
                  collectSrcset(attr.value);
                });
              });

              return Array.from(urls);
            }
            """
        )
        content = await page.content()
        html_matches = re.findall(
            r"https?://(?:lh\\d+\\.googleusercontent\\.com|lh\\d+\\.google\\.com|geo\\d+\\.ggpht\\.com|streetviewpixels-pa\\.googleapis\\.com)[^\"'\\s)<>]+",
            content.replace("\\/", "/"),
        )

        combined = []
        seen = set()
        for value in (raw_urls or []) + html_matches:
            if value not in seen:
                seen.add(value)
                combined.append(value)

        logger.info("[PLAYWRIGHT] Extracted %s candidate URLs from DOM/HTML", len(combined))
        return combined

    def _to_high_res(self, url):
        if not url:
            return None
        normalized = url.strip().strip("\"'")
        css_match = re.search(r"https?://[^\"')\s]+", normalized)
        if css_match:
            normalized = css_match.group(0)
        normalized = normalized.replace("\\u003d", "=").replace("%3D", "=").replace("\\/", "/")
        normalized = re.sub(r"=(w\\d+-h\\d+|w\\d+|h\\d+|s\\d+)(-[^?\"')\s]*)?", "=w0-h0-k-no", normalized)
        if "googleusercontent.com" not in normalized and "lh" not in normalized:
            return None
        return normalized
