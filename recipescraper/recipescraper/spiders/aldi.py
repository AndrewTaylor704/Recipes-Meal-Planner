import os
import scrapy
import pandas as pd
import numpy as np
import re
from scrapy_selenium import SeleniumRequest
import requests

class AldiSpider(scrapy.Spider):
    name = "aldi"
    allowed_domains = ["aldi.co.uk"]
    custom_settings = {"FEEDS": {"aldi.csv": {"format": "csv", "overwrite": True}},}

    async def start(self):
        categories_list = ['vegan-range', 'bakery', 'fresh-food', 'drinks', 'food-cupboard',
                            'frozen', 'chilled-food', 'baby-toddler', 'health-beauty', 'household', 'pet-care']
        for category in categories_list:
            url = f'https://groceries.aldi.co.uk/en-GB/{category}?&page=1'
            yield SeleniumRequest(url=url, callback=self.parse, meta={'category':category})

    def parse(self, response):
        last_page_number = int(response.css('.pagination-dropdown::attr(data-pages)').get())
        product_raw_data = response.css('.products-search-results::attr(data-context)').get()
        next_page_number = int(re.findall(r'(?<="PaginationCurrentPage":{"DisplayName":")[\d]+', product_raw_data)[0]) + 1
        print(next_page_number)
        product_name, product_price, product_url, product_size, product_id = self.parse_raw_data(product_raw_data)
        category = response.meta['category']
        scraped_data = {}
        for idx, _ in enumerate(product_name):
            scraped_data = {'product_name': product_name[idx], 'product_price': product_price[idx], 
                            'product_url': product_url[idx], 'product_size':product_size[idx], 
                            'product_id':product_id[idx], 'category':category, 'page_number':next_page_number - 1}
            yield scraped_data
        
        if next_page_number <= last_page_number:
            url = f'https://groceries.aldi.co.uk/en-GB/{category}?&page={next_page_number}'
            yield SeleniumRequest(url=url, callback=self.parse, meta={'category':category})

    def parse_raw_data(self, product_raw_data):
        product_name = re.findall(r'(?<="FullDisplayName":")(.*?)(?=")', product_raw_data)
#       product_price = re.findall(r'(?<="ListPrice":)[\d]+\.[\d]+', product_raw_data)
        product_url = re.findall(r'(?<=[^{]"Url":")[\w\s/-]+', product_raw_data)
        product_size = re.findall(r'(?<="SizeVolume":")[\w\s]+', product_raw_data)
        product_id = re.findall(r'(?<="ProductId":")[\d]+', product_raw_data)
        product_price = self.get_correct_prices(product_id)

        for idx, input_str in enumerate(product_name):
            product_name[idx] = self.remove_spec_chars(input_str)

        for idx, url in enumerate(product_url):
            product_url[idx] = "https://groceries.aldi.co.uk" + url

        return product_name, product_price, product_url, product_size, product_id

    def remove_spec_chars(self, input_str):
        output_str = re.sub('[,â€¦]+', ' ', input_str)
        output_str = re.sub('\s\s', ' ', output_str)
        return output_str


    def get_correct_prices(self, product_id):
        url = "https://groceries.aldi.co.uk/api/product/calculatePrices"
        querystring = {"":""}
        payload = {"products": product_id}
        cookie = os.environ.get("ALDI_SESSION_COOKIE")
        if not cookie:
            raise RuntimeError(
                "ALDI_SESSION_COOKIE env var is not set. Capture a fresh session cookie "
                "from a logged-out browser session on groceries.aldi.co.uk and set it "
                "before running this spider."
            )
        headers = {
            "cookie": cookie,
            "authority": "groceries.aldi.co.uk",
            "accept": "application/json, text/javascript, */*; q=0.01",
            "accept-language": "en-GB",
            "content-type": "application/json",
            "origin": "https://groceries.aldi.co.uk",
            "referer": "https://groceries.aldi.co.uk/en-GB/fresh-food",
            "sec-ch-ua": '"Chromium";v="122", "Not(A:Brand";v="24", "Google Chrome";v="122"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
            "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "websiteid": "f3dbd28d-365f-4d3e-91c3-7b730b39b294",
            "x-requested-with": "XMLHttpRequest"
        }
        response = requests.request("POST", url, json=payload, headers=headers, params=querystring)
        correct_price = re.findall(r'(?<="ListPrice":"£)[\d]+\.[\d]+', response.text)
        return correct_price