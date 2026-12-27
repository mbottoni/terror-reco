"""No inline code anywhere, so the Content-Security-Policy can refuse it (#150)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from app.static_assets import STATIC_DIR

TEMPLATES = sorted((Path(__file__).resolve().parent.parent / "app" / "templates").glob("*.html"))
SCRIPT = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.S)


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda p: p.name)
def test_a_template_carries_no_inline_code(template: Path) -> None:
    text = template.read_text()
    # An attribute named on<something>, a style attribute, a <style> block.
    assert not re.search(r"<[^<>]*\son[a-z]+\s*=", text)
    assert not re.search(r"<[^<>]*\sstyle\s*=", text)
    assert "<style" not in text and "javascript:" not in text
    for attrs, body in SCRIPT.findall(text):
        if 'type="application/json"' in attrs:
            continue  # data, not code
        assert not body.strip(), "script with code in it"
        name = re.search(r"static_url\('([^']+)'\)", attrs)
        assert name is not None and (STATIC_DIR / name.group(1)).is_file()
        assert "defer" in attrs


def test_the_policy_allows_scripts_and_styles_from_this_origin_only(client: Any) -> None:
    policy = client.get("/").headers["Content-Security-Policy"]
    directives = dict(part.strip().split(" ", 1) for part in policy.split(";"))
    assert directives["default-src"] == directives["script-src"] == "'self'"
    assert directives["style-src"] == "'self'"
    assert "unsafe" not in policy


def test_the_api_pages_keep_only_the_framing_rules(client: Any) -> None:
    policy = client.get("/docs").headers["Content-Security-Policy"]
    assert "script-src" not in policy and "frame-ancestors 'none'" in policy


def test_scripts_are_served_fingerprinted_and_cached(client: Any) -> None:
    src = re.search(r'<script src="(/static/base\.js\?v=[0-9a-f]+)" defer>', client.get("/").text)
    assert src is not None
    served = client.get(src.group(1))
    assert served.status_code == 200 and "immutable" in served.headers["Cache-Control"]
    assert "javascript" in served.headers["Content-Type"]


def test_the_results_page_gets_its_data_as_json_not_as_script(client: Any) -> None:
    from app.services.corpus import load_corpus

    if not load_corpus():
        pytest.skip("corpus not built in this environment")
    page = client.get("/recommend", params={"mood": "</script><script>alert(1)</script>"}).text
    blocks = SCRIPT.findall(page)
    data = [body for attrs, body in blocks if 'type="application/json"' in attrs]
    assert len(data) == 1 and all(not body.strip() for attrs, body in blocks if "json" not in attrs)
    parsed = json.loads(data[0])
    assert parsed["mood"] == "</script><script>alert(1)</script>"
    assert parsed["logged_in"] is False and len(parsed["movies"]) == 6
    assert "alert(1)</script>" not in page
