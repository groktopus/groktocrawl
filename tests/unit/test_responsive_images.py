"""HTML image contracts shared by scrape and crawl."""

from types import SimpleNamespace

from scraper.extract import extract_extras, extract_images


def test_picture_and_filter():
    html = """<base href="../assets/"><picture>
    <source type="image/webp" media="screen" srcset="a.webp 400w, b.webp 800w">
    <img alt=" mug " src="data:image/png;base64,AAAA" srcset="a.jpg 1x, ./a.jpg 1x, bad -1x, b.jpg 2x">
    <source srcset="late.jpg"></picture><img src="ordinary" width="2">"""
    first, second = extract_images(html, "https://example.org/shop/item", True)
    base = "https://example.org/assets/"
    assert first["url"] == base + "a.jpg"
    assert first["variants"] == [
        {"url": base + name, "width": w, "type": "image/webp", "media": "screen"}
        for name, w in [("a.webp", 400), ("b.webp", 800)]
    ] + [{"url": base + "a.jpg", "density": 1}, {"url": base + "b.jpg", "density": 2}]
    assert second == {
        "url": base + "ordinary",
        "position": 2,
        "width": 2,
        "height": None,
        "alt": "",
    }


def test_flat_limit_and_data():
    html = '<img srcset="data:image/png;base64,AAAA 1x, one 2x"><img src="one"><img srcset="two"><img src="three">'
    opts = SimpleNamespace(imageLinks=2, links=None, codeBlocks=None)
    assert extract_extras(html, opts)["imageLinks"] == ["one", "two"]
    assert extract_images(html)[0]["url"] == "data:image/png;base64,AAAA"


def test_ordinary_and_invalid_candidates():
    from scraper.responsive_images import parse_srcset

    assert extract_images('<img src="a.jpg" alt=" cap " width="16" height="bad">') == [
        {"url": "a.jpg", "alt": "cap", "position": 1, "width": 16, "height": None}
    ]
    assert [
        c.url
        for c in parse_srcset(
            "bad 0w, a, b 1x 2x, c .5x, d 1e999x, javascript:x, http://[, e,f 3x", ""
        )
    ] == ["a", "c", "e,f"]
    html = '<img srcset="' + ", ".join(f"{i}.jpg {i + 1}w" for i in range(100)) + '">'
    assert len(extract_images(html)[0]["variants"]) == 64


def test_fallback_and_art_direction():
    html = """<picture><source media="print" srcset="hero.png 2x">
    <source media="screen" srcset="hero.png 2x"><img src="about:blank"></picture>
    <img src="small.jpg" srcset="large.jpg 2x"><img srcset="DATA:image/png;base64,aaaa 1x">"""
    first, second = extract_images(html, remove_base64_images=True)
    assert first["url"] == "hero.png"
    assert [v["media"] for v in first["variants"]] == ["print", "screen"]
    assert second["url"] == "small.jpg"


def test_transparent_spacer_and_oversized_set():
    spacer = (
        "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
    )
    html = f'<img src="{spacer}" srcset="garden 1x"><img src="ordinary" srcset="{"a" * 65537}">'
    first, second = extract_images(html)
    assert first["url"] == "garden"
    assert second["url"] == "ordinary" and "variants" not in second
