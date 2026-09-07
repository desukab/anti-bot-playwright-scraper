#!/usr/bin/env python3
"""
Dynamic Infinite-Scroll & Anti-Bot Scraper
===========================================

A production-grade web scraper built with Playwright that handles:
  - Infinite-scroll pages that load content dynamically
  - Basic anti-bot detection countermeasures
  - Robust DOM extraction with safe helper functions
  - Structured output to CSV and JSON via Pandas

Target: https://quotes.toscrape.com/scroll (JS-rendered, infinite-scroll variant)

Usage:
    python main.py --max-items 50 --scroll-delay 1.5
    python main.py --headless --max-items 20
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import random
import sys
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Optional

import pandas as pd
from playwright.async_api import (
    async_playwright,
    Browser,
    BrowserContext,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeout,
)

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DEFAULT_URL = "https://quotes.toscrape.com/scroll"
DEFAULT_MAX_ITEMS = 100
DEFAULT_SCROLL_DELAY = 1.5  # seconds between scroll attempts
DEFAULT_HEADLESS = True
DEFAULT_TIMEOUT = 30_000  # ms — page-level timeout
DEFAULT_SCROLL_TIMEOUT = 15_000  # ms — max time waiting for new content after a scroll
DEFAULT_RETRY_ATTEMPTS = 3
DEFAULT_RETRY_BACKOFF_BASE = 2.0
OUTPUT_DIR = Path(__file__).parent / "output"

USER_AGENTS = [
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
]

# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class ScrapedItem:
    """Represents a single scraped quote."""

    quote: str = ""
    author: str = ""
    tags: list[str] = field(default_factory=list)

    def is_valid(self) -> bool:
        return bool(self.quote.strip() and self.author.strip())


# ---------------------------------------------------------------------------
# Safe DOM helpers
# ---------------------------------------------------------------------------


async def safe_query_selector(page: Page, selector: str) -> Optional[str]:
    """Return text content of the first matching element, or None."""
    try:
        element = await page.query_selector(selector)
        if element is None:
            return None
        return (await element.text_content() or "").strip()
    except Exception:
        return None


async def safe_query_selector_all_texts(page: Page, selector: str) -> list[str]:
    """Return text content of all matching elements as a list of strings."""
    try:
        elements = await page.query_selector_all(selector)
        results: list[str] = []
        for el in elements:
            text = (await el.text_content() or "").strip()
            if text:
                results.append(text)
        return results
    except Exception:
        return []


async def safe_get_attribute(page: Page, selector: str, attr: str) -> Optional[str]:
    """Return an attribute value from the first matching element, or None."""
    try:
        element = await page.query_selector(selector)
        if element is None:
            return None
        return await element.get_attribute(attr)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Anti-bot stealth helpers
# ---------------------------------------------------------------------------


async def _apply_manual_stealth(context: BrowserContext) -> None:
    """
    Inject JS patches that mask common headless-browser fingerprints.

    These complement the playwright-stealth package for extra coverage.
    """
    await context.add_init_script(
        """
        // Override navigator.webdriver to false
        Object.defineProperty(navigator, 'webdriver', {
            get: () => undefined,
        });

        // Fake plugins array
        Object.defineProperty(navigator, 'plugins', {
            get: () => [1, 2, 3, 4, 5],
        });

        // Fake languages
        Object.defineProperty(navigator, 'languages', {
            get: () => ['en-US', 'en'],
        });

        // Mask chrome runtime property sometimes checked by anti-bot
        window.chrome = { runtime: {} };

        // Override permissions query to avoid suspicious behavior
        const originalQuery = window.navigator.permissions.query;
        window.navigator.permissions.query = (parameters) =>
            parameters.name === 'notifications'
                ? Promise.resolve({ state: Notification.permission })
                : originalQuery(parameters);
        """
    )


# ---------------------------------------------------------------------------
# Scroll engine
# ---------------------------------------------------------------------------


async def scroll_to_bottom(
    page: Page,
    item_selector: str,
    max_items: int,
    scroll_delay: float,
    scroll_timeout: int,
) -> int:
    """
    Repeatedly scroll down the page until no new items appear or max_items reached.

    Returns the total number of items loaded.
    """
    previous_count = 0
    stale_rounds = 0
    max_stale_rounds = 5  # stop after this many scrolls with no new content

    while True:
        current_items = await page.query_selector_all(item_selector)
        current_count = len(current_items)

        if current_count >= max_items:
            logger.info("Reached target item count: %d", max_items)
            break

        if current_count == previous_count:
            stale_rounds += 1
            if stale_rounds >= max_stale_rounds:
                logger.info(
                    "No new items after %d scroll attempts — assuming end of content.",
                    stale_rounds,
                )
                break
        else:
            stale_rounds = 0

        previous_count = current_count
        logger.info("Items loaded so far: %d", current_count)

        # Scroll to bottom
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")

        # Wait for either new content or timeout
        try:
            await page.wait_for_function(
                f"document.querySelectorAll('{item_selector}').length > {current_count}",
                timeout=scroll_timeout,
            )
        except PlaywrightTimeout:
            stale_rounds += 1

        # Human-like delay with slight jitter
        jitter = random.uniform(0.3, 1.0)
        await asyncio.sleep(scroll_delay + jitter)

    final_count = len(await page.query_selector_all(item_selector))
    logger.info("Scrolling finished. Total items on page: %d", final_count)
    return final_count


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------


async def extract_items(page: Page, max_items: int) -> list[ScrapedItem]:
    """Parse the DOM and return a list of ScrapedItem objects."""
    items: list[ScrapedItem] = []

    quote_nodes = await page.query_selector_all("div.quote")
    for node in quote_nodes[:max_items]:
        try:
            quote_text_el = await node.query_selector("span.text")
            author_el = await node.query_selector("small.author")
            tag_els = await node.query_selector_all("a.tag")

            quote_text = (await quote_text_el.text_content() or "").strip() if quote_text_el else ""
            author = (await author_el.text_content() or "").strip() if author_el else ""

            tags: list[str] = []
            for tag_el in tag_els:
                tag = (await tag_el.text_content() or "").strip()
                if tag:
                    tags.append(tag)

            item = ScrapedItem(quote=quote_text, author=author, tags=tags)
            if item.is_valid():
                items.append(item)
        except Exception as exc:
            logger.warning("Error extracting a quote node: %s", exc)
            continue

    return items


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


def save_outputs(items: list[ScrapedItem], output_dir: Path) -> None:
    """Write scraped data to CSV and JSON files."""
    output_dir.mkdir(parents=True, exist_ok=True)

    records = [asdict(item) for item in items]
    df = pd.DataFrame(records)
    # Flatten tags list for CSV readability
    df["tags"] = df["tags"].apply(lambda t: ", ".join(t) if isinstance(t, list) else t)

    csv_path = output_dir / "products_sample.csv"
    json_path = output_dir / "products.json"

    df.to_csv(csv_path, index=False, encoding="utf-8")
    logger.info("Saved %d rows to %s", len(df), csv_path)

    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(records, fh, indent=2, ensure_ascii=False)
    logger.info("Saved %d records to %s", len(records), json_path)


# ---------------------------------------------------------------------------
# Core scraper
# ---------------------------------------------------------------------------


async def run_scraper(
    url: str = DEFAULT_URL,
    max_items: int = DEFAULT_MAX_ITEMS,
    scroll_delay: float = DEFAULT_SCROLL_DELAY,
    headless: bool = DEFAULT_HEADLESS,
    page_timeout: int = DEFAULT_TIMEOUT,
    scroll_timeout: int = DEFAULT_SCROLL_TIMEOUT,
    retry_attempts: int = DEFAULT_RETRY_ATTEMPTS,
    retry_backoff_base: float = DEFAULT_RETRY_BACKOFF_BASE,
) -> list[ScrapedItem]:
    """
    Main scraper entry-point with retry + exponential backoff.

    Returns a list of validated ScrapedItem objects.
    """
    last_error: Optional[Exception] = None

    for attempt in range(1, retry_attempts + 1):
        try:
            logger.info(
                "Attempt %d/%d — launching browser (headless=%s)",
                attempt,
                retry_attempts,
                headless,
            )
            return await _scrape_once(
                url=url,
                max_items=max_items,
                scroll_delay=scroll_delay,
                headless=headless,
                page_timeout=page_timeout,
                scroll_timeout=scroll_timeout,
            )
        except Exception as exc:
            last_error = exc
            wait = retry_backoff_base ** attempt + random.uniform(0, 1)
            logger.warning(
                "Attempt %d failed: %s — retrying in %.1fs",
                attempt,
                exc,
                wait,
            )
            await asyncio.sleep(wait)

    raise RuntimeError(
        f"All {retry_attempts} attempts failed. Last error: {last_error}"
    )


async def _scrape_once(
    url: str,
    max_items: int,
    scroll_delay: float,
    headless: bool,
    page_timeout: int,
    scroll_timeout: int,
) -> list[ScrapedItem]:
    """Single scrape attempt — isolated for clean retry logic."""

    async with async_playwright() as pw:
        browser: Browser = await pw.chromium.launch(
            headless=headless,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
            ],
        )

        user_agent = random.choice(USER_AGENTS)
        context: BrowserContext = await browser.new_context(
            user_agent=user_agent,
            viewport={"width": 1920, "height": 1080},
            locale="en-US",
            timezone_id="America/New_York",
            java_script_enabled=True,
            color_scheme="light",
        )

        # Apply stealth patches
        try:
            from playwright_stealth import stealth_async  # type: ignore[import-untyped]

            # playwright-stealth expects a Page, so we create one first
            page_for_stealth: Page = await context.new_page()
            await stealth_async(page_for_stealth)
            await page_for_stealth.close()
            logger.info("Applied playwright-stealth patches.")
        except ImportError:
            logger.info("playwright-stealth not installed — using manual stealth only.")

        await _apply_manual_stealth(context)

        page: Page = await context.new_page()
        page.set_default_timeout(page_timeout)

        try:
            logger.info("Navigating to %s", url)
            await page.goto(url, wait_until="domcontentloaded", timeout=page_timeout)

            # Wait for initial content
            await page.wait_for_selector("div.quote", timeout=page_timeout)
            logger.info("Initial content loaded.")

            # Scroll until all content is loaded
            await scroll_to_bottom(
                page=page,
                item_selector="div.quote",
                max_items=max_items,
                scroll_delay=scroll_delay,
                scroll_timeout=scroll_timeout,
            )

            # Extract data
            items = await extract_items(page, max_items=max_items)
            logger.info("Extracted %d valid items.", len(items))
            return items

        finally:
            await page.close()
            await context.close()
            await browser.close()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Anti-bot infinite-scroll scraper powered by Playwright.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python main.py --max-items 50 --scroll-delay 1.0\n"
            "  python main.py --headless --url https://quotes.toscrape.com/scroll\n"
            "  python main.py --max-items 10 --no-headless --scroll-delay 2.0\n"
        ),
    )
    parser.add_argument(
        "--url",
        type=str,
        default=DEFAULT_URL,
        help=f"Target URL (default: {DEFAULT_URL})",
    )
    parser.add_argument(
        "--max-items",
        type=int,
        default=DEFAULT_MAX_ITEMS,
        help=f"Maximum number of items to scrape (default: {DEFAULT_MAX_ITEMS})",
    )
    parser.add_argument(
        "--scroll-delay",
        type=float,
        default=DEFAULT_SCROLL_DELAY,
        help=f"Delay in seconds between scroll attempts (default: {DEFAULT_SCROLL_DELAY})",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        default=DEFAULT_HEADLESS,
        help="Run browser in headless mode (default: True)",
    )
    parser.add_argument(
        "--no-headless",
        action="store_true",
        help="Run browser in headed (visible) mode",
    )
    parser.add_argument(
        "--page-timeout",
        type=int,
        default=DEFAULT_TIMEOUT,
        help=f"Page-level timeout in ms (default: {DEFAULT_TIMEOUT})",
    )
    parser.add_argument(
        "--scroll-timeout",
        type=int,
        default=DEFAULT_SCROLL_TIMEOUT,
        help=f"Max wait for new content after scroll in ms (default: {DEFAULT_SCROLL_TIMEOUT})",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=DEFAULT_RETRY_ATTEMPTS,
        help=f"Number of retry attempts (default: {DEFAULT_RETRY_ATTEMPTS})",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=OUTPUT_DIR,
        help=f"Directory for output files (default: {OUTPUT_DIR})",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug-level logging",
    )

    args = parser.parse_args(argv)
    if args.no_headless:
        args.headless = False
    return args


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    logger.info("=" * 60)
    logger.info("Anti-Bot Infinite-Scroll Scraper")
    logger.info("=" * 60)
    logger.info("URL: %s", args.url)
    logger.info("Max items: %d", args.max_items)
    logger.info("Scroll delay: %.1fs", args.scroll_delay)
    logger.info("Headless: %s", args.headless)

    start = time.perf_counter()
    items = asyncio.run(
        run_scraper(
            url=args.url,
            max_items=args.max_items,
            scroll_delay=args.scroll_delay,
            headless=args.headless,
            page_timeout=args.page_timeout,
            scroll_timeout=args.scroll_timeout,
            retry_attempts=args.retries,
        )
    )
    elapsed = time.perf_counter() - start

    if items:
        save_outputs(items, args.output_dir)
        logger.info("Done — %d items scraped in %.1fs.", len(items), elapsed)
    else:
        logger.warning("No items scraped. Check the target URL or increase --max-items.")
        sys.exit(1)


if __name__ == "__main__":
    main()
