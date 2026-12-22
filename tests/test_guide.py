"""The guide for search engines: its address, its links, and the files that lead robots to it."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SITE = Path(__file__).resolve().parent.parent / "site"
BASE = "https://tgsweep.atworks.dev"
GUIDE = "/udalit-svoi-soobshcheniya-v-gruppe-telegram/"
PAGES = {"/" + p.parent.relative_to(SITE).as_posix().strip(".") + ("/" if p.parent != SITE else ""): p
         for p in SITE.rglob("index.html")}


def text(address: str) -> str:
    return PAGES[address].read_text(encoding="utf-8")


def test_every_page_is_in_the_sitemap_and_nothing_else():
    sitemap = (SITE / "sitemap.xml").read_text(encoding="utf-8")
    assert sorted(re.findall(r"<loc>([^<]+)</loc>", sitemap)) == sorted(BASE + a for a in PAGES)
    assert GUIDE in PAGES
    robots = (SITE / "robots.txt").read_text(encoding="utf-8").splitlines()
    assert f"Sitemap: {BASE}/sitemap.xml" in robots and "Allow: /" in robots
    assert not [line for line in robots if line.startswith("Disallow")]


@pytest.mark.parametrize("address", PAGES)
def test_a_page_names_its_own_address(address):
    page = text(address)
    assert re.findall(r'<link rel="canonical" href="([^"]+)">', page) == [BASE + address]
    assert re.findall(r'<meta property="og:url" content="([^"]+)">', page) == [BASE + address]
    assert len(re.findall(r"<h1\b", page)) == 1 and "noindex" not in page


def test_the_links_of_the_guide_lead_somewhere():
    page = text(GUIDE)
    links = re.findall(r'href="([/#][^"]*)"', page)
    assert "/#install" in links and "/#left-groups" in links
    for link in links:
        path, _, anchor = link.partition("#")
        if path.endswith("/") or not path:
            target = text(path or GUIDE)
            assert not anchor or f'id="{anchor}"' in target, link
        else:
            assert (SITE / path[1:]).is_file(), link
    assert f'href="{GUIDE}"' in text("/")  # robots and people reach it from the front page


def test_the_guide_is_russian_only_and_never_switches_the_visitor():
    page = text(GUIDE)
    assert '<html lang="ru">' in page and "lang.js" not in page and "hreflang" not in page
    csp = r'<meta http-equiv="Content-Security-Policy" content="[^"]+">'
    assert re.findall(csp, page) == re.findall(csp, text("/"))
    assert page.count("data-goatcounter=") == 1


def test_the_test_tool_of_google_sees_the_page_it_asked_for():
    script = (SITE / "lang.js").read_text(encoding="utf-8")
    pattern = re.search(r"const ROBOTS = /(.+)/i;", script).group(1)
    assert re.search(pattern, "Mozilla/5.0 (compatible; Google-InspectionTool/1.0;)", re.I)
