import json

import scrapy

from . import _immediate_media as im


class RecipesSpider(scrapy.Spider):
    depth_param = 250
    name = "recipes"
    allowed_domains = ["bbcgoodfood.com"]
    custom_settings = {
        "FEEDS": {"recipes.csv": {"format": "csv", "overwrite": True}},
        "CONCURRENT_REQUESTS": 8,
        "DOWNLOAD_DELAY": 0.5,
    }
    start_urls = []
    for i in range(depth_param):
        start_urls.append("https://www.bbcgoodfood.com/search/?tab=recipe&mealType=dinner&sort=rating&page="+str(i+1))

    def parse(self, response):
        linkstr = '/recipes/'
        for href in response.css(".link.d-block::attr(href)").getall():
            if linkstr in href:
                recipe_page_link = response.urljoin(href)
                yield scrapy.Request(recipe_page_link, callback=self.parse_recipe)

    def parse_recipe(self, response):
        recipe_title = response.css('.heading-1::text').get()
        if recipe_title:
            recipe_title = recipe_title.replace(',', '')
        recipe_url = response.url

        recipe_data = im.extract_recipe_json(response)
        if recipe_data is None:
            self.logger.warning("No embedded recipe data found for %s, skipping", recipe_url)
            return

        nutrition = im.parse_nutrition(recipe_data.get('nutrition_info', []))
        courses = recipe_data.get('courses', []) or []
        keywords = recipe_data.get('keywords', []) or []

        rating_text = response.css('[data-testid="rating"] .sr-only::text').get()
        rating = rating_text if rating_text else ''

        ingredients = im.extract_ingredients(response)
        method = im.extract_method(response)

        scraped_recipe = {
            'title': recipe_title,
            'difficulty': recipe_data.get('skill_level'),
            'calories': nutrition.get('kcal'),
            'protein_g': nutrition.get('protein'),
            'fat_g': nutrition.get('fat'),
            'carbs_g': nutrition.get('carbs'),
            'salt_g': nutrition.get('salt'),
            'saturates_g': nutrition.get('saturates'),
            'serves': recipe_data.get('serves'),
            'rating': rating,
            'courses': '|'.join(courses),
            'keywords': '|'.join(keywords),
            **im.diet_flags(recipe_data),
            'prep_time': im.seconds_to_minutes(recipe_data.get('prep_time')),
            'cook_time': im.seconds_to_minutes(recipe_data.get('cooking_time')),
            'total_time': '',
            'method': method,
            'recipe_url': recipe_url,
            'ingredients_json': json.dumps(ingredients),
        }

        yield scraped_recipe
