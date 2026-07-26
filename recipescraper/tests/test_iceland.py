from recipescraper.spiders.iceland import parse_products, parse_total_results

TILE_HTML = """
<div data-test-selector="product-list-item">
  <a data-test-selector="product-list-item-name" aria-label="Iceland 12 Potato Waffles 680g"
     href="/p/iceland-12-potato-waffles-680g/24000.html">Iceland 12 Potato Waffles 680g</a>
  <span data-test-selector="product-tile-price">£2.00</span>
</div>
"""


class TestParseProducts:
    def test_extracts_name_price_url_and_id(self):
        products = parse_products(TILE_HTML, "frozen")
        assert len(products) == 1
        product = products[0]
        assert product["product_name"] == "Iceland 12 Potato Waffles 680g"
        assert product["product_price"] == 2.00
        assert product["product_url"] == "https://www.iceland.co.uk/p/iceland-12-potato-waffles-680g/24000.html"
        assert product["product_id"] == "24000"
        assert product["category"] == "frozen"

    def test_tile_missing_price_is_skipped(self):
        html = """
        <div data-test-selector="product-list-item">
          <a data-test-selector="product-list-item-name" aria-label="No Price Item"
             href="/p/no-price-item/1.html">No Price Item</a>
        </div>
        """
        assert parse_products(html, "frozen") == []

    def test_no_tiles_returns_empty_list(self):
        assert parse_products("<div>nothing here</div>", "frozen") == []


class TestParseTotalResults:
    def test_extracts_total_from_viewing_header(self):
        assert parse_total_results("Viewing 1-20 of 1,646 results") == 1646

    def test_no_header_returns_zero(self):
        assert parse_total_results("<div>no pagination here</div>") == 0
