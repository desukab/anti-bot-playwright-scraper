# Anti-Bot Infinite-Scroll Scraper

A production-grade web scraper that handles dynamically-loaded infinite-scroll pages and basic anti-bot detection using Playwright and stealth techniques.

## Features

- **Infinite-scroll handling** — automatically scrolls until all content is loaded or a target item count is reached
- **Anti-bot countermeasures** — `playwright-stealth` integration plus manual JS patches to mask headless-browser fingerprints (webdriver flag, plugins, chrome runtime, etc.)
- **Safe DOM extraction** — all selectors wrapped with null-safe helpers to prevent `NoneType` errors
- **Retry with exponential backoff** — transient failures are handled automatically with configurable retry count
- **Structured output** — validated data exported to both CSV (`products_sample.csv`) and JSON (`products.json`) via Pandas
- **CLI-configurable** — every key parameter exposed as a command-line argument

## Requirements

- Python 3.10+
- Playwright and Chromium browser binary

## Installation

```bash
# Clone the repository
git clone <repo-url>
cd project1-anti-bot-scraper

# Create and activate a virtual environment (recommended)
python -m venv .venv
source .venv/bin/activate  # Linux / macOS
# .venv\Scripts\activate   # Windows

# Install Python dependencies
pip install -r requirements.txt

# Install the Chromium browser binary for Playwright
playwright install chromium
```

## Usage

### Basic run (headless, 100 items)

```bash
python main.py
```

### Custom options

```bash
# Scrape up to 50 items with a 1-second scroll delay
python main.py --max-items 50 --scroll-delay 1.0

# Run in visible (headed) mode for debugging
python main.py --no-headless --max-items 20

# Target a different URL
python main.py --url https://quotes.toscrape.com/scroll --max-items 200

# Verbose debug logging
python main.py --verbose --max-items 10
```

### All CLI arguments

| Argument | Default | Description |
|---|---|---|
| `--url` | `https://quotes.toscrape.com/scroll` | Target URL to scrape |
| `--max-items` | `100` | Maximum number of items to extract |
| `--scroll-delay` | `1.5` | Seconds between scroll attempts |
| `--headless` | `True` | Run browser in headless mode |
| `--no-headless` | — | Run in headed (visible) mode |
| `--page-timeout` | `30000` | Page-level timeout (ms) |
| `--scroll-timeout` | `15000` | Max wait for new content after scroll (ms) |
| `--retries` | `3` | Number of retry attempts |
| `--output-dir` | `./output` | Directory for output files |
| `--verbose` | — | Enable debug-level logging |

## Output

Files are written to the `output/` directory (configurable via `--output-dir`).

### `products_sample.csv`

| quote | author | tags |
|---|---|---|
| "The world as we have created it..." | Albert Einstein | change, deep-thoughts |

### `products.json`

```json
[
  {
    "quote": "The world as we have created it is a process of our thinking...",
    "author": "Albert Einstein",
    "tags": ["change", "deep-thoughts", "thinking", "world"]
  }
]
```

## Architecture

```
main.py
├── CLI parsing (argparse)
│       ↓
├── run_scraper()          # orchestrator with retry + backoff
│       ↓
├── _scrape_once()         # single attempt
│   ├── Playwright browser launch (Chromium)
│   ├── BrowserContext with stealth configs
│   ├── playwright-stealth + manual JS patches
│   ├── scroll_to_bottom()   # infinite-scroll engine
│   └── extract_items()      # safe DOM extraction → ScrapedItem list
│       ↓
├── save_outputs()         # DataFrame → CSV + JSON
│       ↓
└── CLI exit
```

### Key design decisions

1. **Async throughout** — Playwright's async API is used with `asyncio.run()` to keep the event loop clean and allow future concurrency.
2. **Dataclass model** — `ScrapedItem` provides a typed, validated container with an `is_valid()` gate.
3. **Exponential backoff** — retries use `backoff_base ^ attempt + jitter` to avoid thundering-herd patterns.
4. **Stale-scroll detection** — the scroll engine counts consecutive scrolls with no new content and stops early to avoid wasted time.
5. **Stealth layering** — `playwright-stealth` is applied first, then additional manual patches cover gaps (webdriver, chrome runtime, permissions).

## License

MIT
