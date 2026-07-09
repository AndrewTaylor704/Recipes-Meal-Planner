from recipescraper.spiders import _sitemap


class TestIsSitemapIndex:
    def test_sitemap_index_detected(self):
        xml = '<?xml version="1.0"?><sitemapindex><sitemap><loc>a</loc></sitemap></sitemapindex>'
        assert _sitemap.is_sitemap_index(xml) is True

    def test_flat_urlset_is_not_an_index(self):
        xml = '<?xml version="1.0"?><urlset><url><loc>https://example.com/a</loc></url></urlset>'
        assert _sitemap.is_sitemap_index(xml) is False


class TestExtractLocs:
    def test_extracts_multiple_locs(self):
        xml = """<urlset>
            <url><loc>https://example.com/a</loc></url>
            <url><loc>https://example.com/b</loc></url>
        </urlset>"""
        assert _sitemap.extract_locs(xml) == ["https://example.com/a", "https://example.com/b"]

    def test_no_locs_returns_empty_list(self):
        assert _sitemap.extract_locs("<urlset></urlset>") == []

    def test_handles_whitespace_around_loc_text(self):
        xml = "<url><loc> https://example.com/a </loc></url>"
        assert _sitemap.extract_locs(xml) == ["https://example.com/a"]
