import scrapy

# BBC Good Food's search page exposes a proper "cuisine" facet (?cuisine=italian etc.)
# that isn't present anywhere on the recipe detail page itself (see recipes.py) - so
# rather than guessing cuisine from title/keyword text, this crawls the cuisine-filtered
# search results directly and records which of our already-scraped recipe URLs show up
# under which cuisine. mealplanner.etl then uses this to set Recipe.cuisine for any URL
# that matches, leaving the rest null (better an honest gap than a guessed tag).

CUISINES = [
    "italian", "indian", "chinese", "thai", "mexican", "french", "greek", "spanish",
    "japanese", "moroccan", "mediterranean", "american", "british", "caribbean",
    "korean", "vietnamese", "middle-eastern", "cajun-creole", "german", "portuguese",
]

PAGES_PER_CUISINE = 15


class CuisineTagsSpider(scrapy.Spider):
    name = "cuisine_tags"
    allowed_domains = ["bbcgoodfood.com"]
    custom_settings = {
        "FEEDS": {"cuisine_tags.csv": {"format": "csv", "overwrite": True}},
        "CONCURRENT_REQUESTS": 8,
        "DOWNLOAD_DELAY": 0.5,
    }

    async def start(self):
        for cuisine in CUISINES:
            for page in range(1, PAGES_PER_CUISINE + 1):
                yield scrapy.Request(
                    f"https://www.bbcgoodfood.com/search/?tab=recipe&mealType=dinner"
                    f"&cuisine={cuisine}&sort=rating&page={page}",
                    callback=self.parse,
                    meta={"cuisine": cuisine},
                )

    def parse(self, response):
        cuisine = response.meta["cuisine"]
        seen = set()
        for href in response.css(".link.d-block::attr(href)").getall():
            if "/recipes/" not in href:
                continue
            url = response.urljoin(href)
            if url in seen:
                continue
            seen.add(url)
            yield {"recipe_url": url, "cuisine": cuisine}
