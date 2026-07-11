"""Runs the full data refresh: every recipe/supermarket spider, then reloads the
database. Meant to be run monthly via Windows Task Scheduler (see SCHEDULING.md).

Important: tesco, sainsburys, asda, and waitrose all need a real, visible Chrome window
to get past Akamai/Cloudflare bot detection - headless Chrome gets blocked outright. That
means this script only works in an interactive login session with a display, not as a
"run whether user is logged on or not" background service task, and a Chrome window will
visibly open and close repeatedly while it runs. Don't use the machine for anything else
that needs mouse/keyboard focus while it's running, since automated clicks are involved.

Run manually with:
    .venv\\Scripts\\python.exe run_full_refresh.py
"""

import datetime
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
LOG_DIR = BASE_DIR / "refresh_logs"
PYTHON = str(BASE_DIR / ".venv" / "Scripts" / "python.exe")

# Order matters only in that recipes/jamieoliver and the supermarkets are independent of
# each other; all of them must finish before the final ETL reload.
#
# archanaskitchen and most of the newer cuisine spiders are fast, plain-Scrapy crawls.
# vegrecipesofindia, hotthaikitchen, hungryinthailand, and panlasangpinoy all sit behind
# a WAF that fingerprints Scrapy's native HTTP client specifically (not headers, not
# user-agent - plain requests/urllib pass fine) and 403s it, so those four are headless-
# Selenium-driven end to end and run one page at a time regardless of concurrency
# settings - expect them to be much slower per-recipe than every other spider here.
# Several of the others (omnivorescookbook, rasamalaysia, giverecipe, spanishsabores,
# vickypham, sudachirecipes, themediterraneandish, isabeleats) needed an explicit,
# honest (non-Chrome-spoofing) User-Agent override to avoid the same WAF - see
# _jsonld_recipe.HONEST_USER_AGENT.
#
# These all run headless/in the background and hit independent domains, so they're safe
# to run concurrently rather than waiting on each other one at a time - the four
# Selenium-driven blogs (vegrecipesofindia, hotthaikitchen, hungryinthailand,
# panlasangpinoy) drive a single browser one page at a time internally regardless of
# Scrapy's own concurrency settings, so running the spiders themselves in parallel (one
# browser per spider) is what actually cuts wall-clock time here.
PARALLEL_SPIDERS = [
    "recipes", "jamieoliver", "olivemagazine", "cuisine_tags",
    "archanaskitchen", "vegrecipesofindia", "hotthaikitchen", "hungryinthailand",
    "omnivorescookbook", "rasamalaysia", "giverecipe", "spanishsabores",
    "koreanbapsang", "vickypham", "panlasangpinoy", "mygreekdish",
    "sudachirecipes", "themediterraneandish", "isabeleats",
    "aldi", "morrisons", "ocado",
]

# tesco, sainsburys, asda, and waitrose all need a real, visible Chrome window and drive
# simulated mouse/keyboard input to get past Akamai/Cloudflare bot detection - running
# several at once would have them fighting over window focus and input events, so these
# stay strictly sequential.
SEQUENTIAL_SPIDERS = ["sainsburys", "tesco", "asda", "waitrose"]

# At most this many spider subprocesses (mostly headless Chrome instances) running at
# once during the parallel phase - unbounded concurrency here would spike memory/CPU and
# risks tripping per-IP rate limits on shared hosting providers.
MAX_PARALLEL = 6


def run(cmd: list[str], log_path: Path) -> int:
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"\n=== {datetime.datetime.now().isoformat()} :: {' '.join(cmd)} ===\n")
        f.flush()
        result = subprocess.run(cmd, cwd=BASE_DIR, stdout=f, stderr=subprocess.STDOUT)
        return result.returncode


def main() -> int:
    import concurrent.futures

    LOG_DIR.mkdir(exist_ok=True)
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = LOG_DIR / f"refresh_{timestamp}.log"
    print(f"Logging to {log_path}")

    failures = []

    print(f"Running {len(PARALLEL_SPIDERS)} spiders in parallel (up to {MAX_PARALLEL} at a time) ...")
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_PARALLEL) as pool:
        future_to_spider = {
            pool.submit(run, [PYTHON, "-m", "scrapy", "crawl", spider], log_path): spider
            for spider in PARALLEL_SPIDERS
        }
        for future in concurrent.futures.as_completed(future_to_spider):
            spider = future_to_spider[future]
            code = future.result()
            if code != 0:
                print(f"  {spider}: FAILED (exit {code}) - see log")
                failures.append(spider)
            else:
                print(f"  {spider}: done")

    for spider in SEQUENTIAL_SPIDERS:
        print(f"Running spider: {spider} ...")
        code = run([PYTHON, "-m", "scrapy", "crawl", spider], log_path)
        if code != 0:
            print(f"  FAILED (exit {code}) - see log")
            failures.append(spider)
        else:
            print("  done")

    print("Reloading database ...")
    code = run([PYTHON, "-m", "mealplanner.etl"], log_path)
    if code != 0:
        print(f"  ETL FAILED (exit {code}) - see log")
        failures.append("etl")
    else:
        print("  done")

    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"\n=== Finished {datetime.datetime.now().isoformat()} - failures: {failures or 'none'} ===\n")

    if failures:
        print(f"\nRefresh completed with failures: {', '.join(failures)}")
        print(f"Details in {log_path}")
        return 1

    print("\nRefresh completed successfully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
