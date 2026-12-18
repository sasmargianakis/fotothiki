"""Private gallery API. Public links always use the configured origin."""
import os
import re
from fotothiki.core.galleryclient import GalleryClient, normalize_address


def galleries():
    address = normalize_address(os.environ["GALLERY_URL"])
    key = os.environ["GALLERY_KEY"]
    if len(key) < 32:
        raise ValueError("Gallery key missing")
    return GalleryClient(address, key)


def link(client, slug):
    if not re.fullmatch("[a-zA-Z0-9]{11}", slug):
        raise ValueError("Bad gallery id")
    return client.base_url + "/g/" + slug
