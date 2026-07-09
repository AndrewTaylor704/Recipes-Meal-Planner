"""Shared base for supermarket spiders that need a real, visible Chrome window to get
past Akamai/Cloudflare bot detection - headless Chrome gets blocked outright (confirmed
against Tesco, Sainsbury's, Asda, Waitrose; a real, non-headless Chrome with these
anti-automation flags passes).

Because of that, these spiders can't use scrapy_selenium's normal request/response
middleware (which runs headless) - instead each yields a dummy scrapy.Request just to
reach a callback, where it drives Selenium directly and ignores the dummy response body
entirely.

Scrapy's own native downloader still fires that dummy request before the callback runs,
and different sites fail it differently: Tesco/Sainsbury's/Asda reject it with an
immediate 403, while Waitrose's dummy request just hangs with no response at all. Both
failure modes are handled uniformly here (403 allowed through, a short download_timeout
with no retry for the hang case) so a site's bot-response behaviour changing doesn't
silently stall a spider that was written assuming the other failure mode.
"""

import scrapy
import scrapy.signals
from selenium import webdriver
from selenium.webdriver.chrome.options import Options


def make_driver() -> webdriver.Chrome:
    options = Options()
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)
    return webdriver.Chrome(options=options)


class SeleniumSpider(scrapy.Spider):
    """Subclasses implement parse(response) and parse_error(failure); both should call
    self.get_driver() and do their own navigation/scraping - the dummy request's
    response body is never used, only its meta (set via selenium_request())."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.driver: webdriver.Chrome | None = None

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        crawler.signals.connect(spider.spider_closed, signal=scrapy.signals.spider_closed)
        return spider

    def get_driver(self) -> webdriver.Chrome:
        if self.driver is None:
            self.driver = make_driver()
        return self.driver

    def fresh_driver(self) -> webdriver.Chrome:
        """Quits any existing driver and starts a new one - for sites (e.g. Asda) where
        reusing one Selenium session across client-side navigations leaves stale
        router/hydration state that silently breaks scraping after the first page."""
        if self.driver is not None:
            self.driver.quit()
        self.driver = make_driver()
        return self.driver

    def spider_closed(self, spider):
        if self.driver is not None:
            self.driver.quit()

    def selenium_request(self, url, meta=None, callback=None, errback=None):
        return scrapy.Request(
            url,
            callback=callback or self.parse,
            errback=errback or self.parse_error,
            meta={
                **(meta or {}),
                "handle_httpstatus_list": [403],
                "download_timeout": 8,
                "dont_retry": True,
            },
            dont_filter=True,
        )
