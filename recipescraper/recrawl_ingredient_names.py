"""One-off recrawl of every recipe source that routes ingredient extraction through
parse_ingredient() (i.e. everything except bbcgoodfood/olivemagazine, which use
_immediate_media's own structured extraction and were never affected) - picks up this
session's ingredient_parser.py cleanup fixes (leading prep-word stripping, stray
punctuation, plural units) for already-scraped data, which the parser fix alone can't
retroactively apply to.

Reuses run_full_refresh.py's parallel-spider-subprocess pattern, scoped to just these 15
sources, then runs one final reload_database() automatically once every spider finishes.

Run with:
    .venv\\Scripts\\python.exe recrawl_ingredient_names.py
"""

import datetime
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
LOG_DIR = BASE_DIR / "refresh_logs"
PYTHON = str(BASE_DIR / ".venv" / "Scripts" / "python.exe")

SPIDERS = [
    "archanaskitchen", "vegrecipesofindia", "hotthaikitchen", "hungryinthailand",
    "omnivorescookbook", "rasamalaysia", "giverecipe", "spanishsabores",
    "koreanbapsang", "vickypham", "panlasangpinoy", "mygreekdish",
    "sudachirecipes", "themediterraneandish", "isabeleats",
]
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
    log_path = LOG_DIR / "ingredient_name_recrawl.log"
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"\n=== ingredient-name recrawl started {datetime.datetime.now().isoformat()} ===\n")

    print(f"Logging to {log_path}")
    failures = []

    print(f"Running {len(SPIDERS)} spiders in parallel (up to {MAX_PARALLEL} at a time) ...")
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_PARALLEL) as pool:
        future_to_spider = {
            pool.submit(run, [PYTHON, "-m", "scrapy", "crawl", spider], log_path): spider
            for spider in SPIDERS
        }
        for future in concurrent.futures.as_completed(future_to_spider):
            spider = future_to_spider[future]
            code = future.result()
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(f"=== {spider} finished (exit {code}) {datetime.datetime.now().isoformat()} ===\n")
            if code != 0:
                print(f"  {spider}: FAILED (exit {code}) - see log")
                failures.append(spider)
            else:
                print(f"  {spider}: done")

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
        print(f"\nRecrawl completed with failures: {', '.join(failures)}")
        return 1
    print("\nRecrawl completed successfully.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
