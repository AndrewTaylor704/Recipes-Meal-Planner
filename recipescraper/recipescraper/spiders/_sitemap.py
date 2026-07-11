"""Shared sitemap-based discovery for recipe sites with no dinner-filtered search page
(unlike BBC Good Food) - reads a sitemap.xml, which is either a <sitemapindex> pointing
at further per-type sitemap files (the WordPress/Yoast/RankMath default: post-sitemap.xml,
page-sitemap.xml, category-sitemap.xml, ...) or a single flat <urlset> listing every page
directly (seen on Archana's Kitchen).

Recipe vs non-recipe pages aren't distinguished here by URL shape - callers should attempt
Recipe JSON-LD extraction on each discovered page and skip the ones where none is found
(see _jsonld_recipe.extract_recipe_jsonld). URL-shape filtering is too fragile across
sites with inconsistent path conventions (some mix /recipe/<slug> and bare <slug> URLs
in the same sitemap); "does this page actually have a Recipe" is the reliable signal.
"""

import re

_LOC_RE = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>")

# When a sitemap is fetched through a real browser (Selenium) rather than a raw HTTP
# client, an XSL stylesheet declaration on the XML (e.g. the Rank Math WordPress SEO
# plugin's) makes the browser render a human-readable HTML table instead of the raw XML -
# page_source then has no <loc> tags at all, just <td><a href="...">. Seen appear on a
# site that previously served plain XML to Selenium too (a plugin change on their end),
# so both shapes need handling, not just one or the other.
_HTML_ROW_HREF_RE = re.compile(r'<td><a href="([^"]+)"')
_HTML_INDEX_MARKER = "Index file contains"


def is_sitemap_index(xml_text: str) -> bool:
    # Raw XML has <sitemapindex> right at the top, so a short head check is enough there.
    # The rendered-HTML form buries the equivalent marker text after a large inline
    # <style> block, so it needs the full document searched rather than just the head.
    return "<sitemapindex" in xml_text[:500] or _HTML_INDEX_MARKER in xml_text


def extract_locs(xml_text: str) -> list[str]:
    return _LOC_RE.findall(xml_text) or _HTML_ROW_HREF_RE.findall(xml_text)
