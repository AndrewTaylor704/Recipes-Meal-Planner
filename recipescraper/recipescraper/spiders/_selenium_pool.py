"""Concurrent Selenium crawling for sites that block Scrapy's native HTTP client but
tolerate headless Chrome (see vegrecipesofindia.py for the full story on why).

The original "dummy scrapy.Request, then drive a single shared self.driver.get()
synchronously inside the callback" pattern used by these spiders has two problems:

1. It blocks Twisted's single reactor thread for the entire page navigation - nothing
   else in the whole Scrapy process (stats, other requests, signal handling) can proceed
   while a page loads.
2. Only one browser exists, so pages are fetched strictly one at a time no matter what
   CONCURRENT_REQUESTS is set to - that setting does nothing here, since these requests
   never actually go through Scrapy's downloader (their own responses are thrown away;
   see each spider's _selenium_request()).

DriverPool + fetch() fix both: a small pool of independent headless Chrome instances,
and Twisted's own deferToThread to run each blocking driver.get() off the reactor thread
- real, bounded concurrency (up to `size` pages loading at once) instead of one at a time.
"""

import queue
import threading

from selenium.common.exceptions import WebDriverException
from twisted.internet.threads import deferToThread

from ._virtualized_grid import make_headless_driver


class DriverPool:
    """Lazily creates up to `size` headless Chrome drivers, handed out via
    acquire()/release(). A queue.Queue of released drivers doubles as the "wait your
    turn" mechanism once the pool is fully created and all instances are checked out."""

    def __init__(self, size: int):
        self.size = size
        self._released: queue.Queue = queue.Queue()
        self._all: list = []
        self._created = 0
        self._lock = threading.Lock()

    def acquire(self):
        with self._lock:
            if self._created < self.size:
                self._created += 1
                driver = make_headless_driver()
                self._all.append(driver)
                return driver
        return self._released.get()

    def release(self, driver) -> None:
        self._released.put(driver)

    def replace(self, dead_driver):
        """Swaps out a driver that's crashed (Chrome's headless renderer can crash a tab
        under sustained use over a long crawl) for a fresh one - keeps the pool at a
        constant size rather than slowly losing capacity, or worse, blocking forever on
        a release() that a crashed driver will never make."""
        try:
            dead_driver.quit()
        except Exception:
            pass
        with self._lock:
            if dead_driver in self._all:
                self._all.remove(dead_driver)
            fresh = make_headless_driver()
            self._all.append(fresh)
            return fresh

    def quit_all(self) -> None:
        # Called from spider_closed, once the crawl has finished and every driver has
        # been released back - quits everything ever created, not just what's currently
        # sitting in the queue.
        for driver in self._all:
            try:
                driver.quit()
            except Exception:
                pass


def fetch(pool: DriverPool, url: str):
    """Loads `url` in a pooled driver and returns a Deferred firing with page_source -
    runs on Twisted's thread pool (see REACTOR_THREADPOOL_MAXSIZE) rather than the
    reactor thread, so multiple calls can genuinely be in flight at once, bounded by the
    pool's size."""

    def _do() -> str:
        driver = pool.acquire()
        try:
            try:
                driver.get(url)
            except WebDriverException:
                # The tab this driver was using crashed - swap in a fresh driver and
                # give this URL one real retry before letting the error propagate.
                driver = pool.replace(driver)
                driver.get(url)
            return driver.page_source
        finally:
            pool.release(driver)

    return deferToThread(_do)
