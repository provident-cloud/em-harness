"""Markdown to HTML for briefs."""
from em_harness import cli
from em_harness.htmlrender import inline, page, to_html_body


def test_blocks():
    md = """# Radar: Wednesday

Two items need you **today**.

## Act now

| item | why |
|---|---|
| ENG-123 | overdue \\| untouched |

- first `emh note add`
  - nested *detail*
- second
1. one
2. two

> quoted line

```
<raw> & code
```
---
"""
    body = to_html_body(md)
    assert "<h1>Radar: Wednesday</h1>" in body and "<h2>Act now</h2>" in body
    assert "<p>Two items need you <strong>today</strong>.</p>" in body
    assert "<th>item</th>" in body and "<td>overdue | untouched</td>" in body
    assert "<ul><li>first <code>emh note add</code><ul><li>nested <em>detail</em></li></ul></li><li>second</li></ul>" in body
    assert "<ol><li>one</li><li>two</li></ol>" in body
    assert "<blockquote><p>quoted line</p></blockquote>" in body
    assert "<pre><code>&lt;raw&gt; &amp; code</code></pre>" in body and "<hr>" in body


def test_raw_html_and_unsafe_links_are_escaped():
    assert inline("<script>x</script>") == "&lt;script&gt;x&lt;/script&gt;"
    assert inline("[ok](https://example.com/a?b=1&c=2)") == '<a href="https://example.com/a?b=1&amp;c=2">ok</a>'
    assert "href" not in inline("[bad](javascript:alert(1))")
    assert inline("snake_case_name stays") == "snake_case_name stays"


def test_page_and_cli(tmp_path, capsys):
    assert "<title>Fallback</title>" in page("no heading", title="Fallback")
    assert "<title>Brief</title>" in page("no heading")
    src = tmp_path / "2026-03-11.md"
    src.write_text("# Daily brief\n\nAll clear.\n")
    assert cli.main(["render", "brief", str(src)]) == 0
    out = tmp_path / "2026-03-11.html"
    assert out.read_text().startswith("<!doctype html>") and "<title>Daily brief</title>" in out.read_text()
    assert cli.main(["render", "brief", str(src), "--out", "-"]) == 0
    assert "<p>All clear.</p>" in capsys.readouterr().out
    assert cli.main(["render", "brief", str(tmp_path / "missing.md")]) == 1
