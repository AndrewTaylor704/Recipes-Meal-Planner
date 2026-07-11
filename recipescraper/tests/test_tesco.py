from recipescraper.spiders.tesco import TescoSpider


class TestLastPageNumber:
    def test_html_escaped_ampersand_is_still_matched(self):
        # Regression test: Tesco's real pagination hrefs HTML-escape their ampersands
        # ("...&amp;page=417&amp;..."), so a regex requiring a literal "&" or "?"
        # immediately before "page=" never matches this form - it silently found no
        # page links at all, and last_page_number() defaulted to 1 for every category.
        html = '<a href="/browse/drinks/all?sortBy=relevance&amp;page=417&amp;count=24" data-page="417">417</a>'
        assert TescoSpider.last_page_number(html) == 417

    def test_unescaped_ampersand_is_matched(self):
        html = '<a href="/browse/drinks/all?sortBy=relevance&page=5&count=24" data-page="5">5</a>'
        assert TescoSpider.last_page_number(html) == 5

    def test_picks_the_highest_page_number_present(self):
        html = """
        <a href="?page=1">1</a>
        <a href="?page=2">2</a>
        <a href="?page=3">3</a>
        """
        assert TescoSpider.last_page_number(html) == 3

    def test_no_page_links_defaults_to_one(self):
        assert TescoSpider.last_page_number("<div>no pagination here</div>") == 1

    def test_leading_page_link_with_query_start(self):
        html = '<a href="/browse/drinks/all?page=2&count=24">2</a>'
        assert TescoSpider.last_page_number(html) == 2
