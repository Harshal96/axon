import requests


def check_catalog():
    return requests.get("http://catalog/v1/catalog/items/demo").json()
