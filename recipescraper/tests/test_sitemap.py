from recipescraper.spiders import _sitemap


class TestIsSitemapIndex:
    def test_sitemap_index_detected(self):
        xml = '<?xml version="1.0"?><sitemapindex><sitemap><loc>a</loc></sitemap></sitemapindex>'
        assert _sitemap.is_sitemap_index(xml) is True

    def test_flat_urlset_is_not_an_index(self):
        xml = '<?xml version="1.0"?><urlset><url><loc>https://example.com/a</loc></url></urlset>'
        assert _sitemap.is_sitemap_index(xml) is False

    def test_rendered_html_sitemap_index_detected(self):
        # A browser (Selenium) applying a WordPress SEO plugin's XSL stylesheet renders
        # the sitemap index as an HTML page rather than raw XML - no <sitemapindex> tag,
        # just marker text buried after a large inline <style> block.
        html = (
            "<html><head><style>" + ("body{color:red}" * 50) + "</style></head><body>"
            "<p>This XML Sitemap Index file contains <strong>10</strong> sitemaps.</p>"
            '<table id="sitemap"><tr><td><a href="https://example.com/post-sitemap1.xml">'
            "https://example.com/post-sitemap1.xml</a></td></tr></table></body></html>"
        )
        assert _sitemap.is_sitemap_index(html) is True

    def test_rendered_html_leaf_sitemap_is_not_an_index(self):
        html = (
            "<html><head><style>" + ("body{color:red}" * 50) + "</style></head><body>"
            "<p>This XML Sitemap contains <strong>200</strong> URLs.</p>"
            '<p class="expl"><a href="https://example.com/sitemap_index.xml">'
            "&larr; Sitemap Index</a></p>"
            '<table id="sitemap"><tr><td><a href="https://example.com/a-recipe/">'
            "https://example.com/a-recipe/</a></td></tr></table></body></html>"
        )
        assert _sitemap.is_sitemap_index(html) is False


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

    def test_falls_back_to_rendered_html_table_hrefs_when_no_locs(self):
        html = (
            '<table id="sitemap"><tbody>'
            '<tr><td><a href="https://example.com/a-recipe/">https://example.com/a-recipe/</a></td></tr>'
            '<tr><td><a href="https://example.com/b-recipe/">https://example.com/b-recipe/</a></td></tr>'
            "</tbody></table>"
        )
        assert _sitemap.extract_locs(html) == [
            "https://example.com/a-recipe/",
            "https://example.com/b-recipe/",
        ]
