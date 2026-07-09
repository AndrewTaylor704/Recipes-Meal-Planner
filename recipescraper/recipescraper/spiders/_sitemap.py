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


def is_sitemap_index(xml_text: str) -> bool:
    return "<sitemapindex" in xml_text[:500]


def extract_locs(xml_text: str) -> list[str]:
    return _LOC_RE.findall(xml_text)
