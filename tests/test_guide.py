import httpx
import pytest

from customer_agent_lab.domains import url_allowed
from customer_agent_lab.evidence import EvidenceStore
from customer_agent_lab.tools.guide import (
    SECTION_CHARS,
    Guide,
    GuideError,
    html_to_text,
    make_guide_tools,
    split_sections,
)

ALLOWED = ["docs.example.com"]
HTML = """
<html><head><title>Getting started</title><script>var x=1;</script></head>
<body><nav>Site nav</nav>
<main>
  <h1>Getting started</h1>
  <p>Welcome to the service.</p>
  <h2>Step 1: Create a bucket</h2>
  <p>Run the create command. You need the <code>s3:CreateBucket</code> permission.</p>
  <ul><li>Choose a region</li><li>Choose a <b>unique</b> name</li></ul>
  <pre>aws s3 mb s3://my-bucket</pre>
  <a href="/next.html#top">Next</a> <a href="https://elsewhere.example.org/x">Other</a>
  <h3>Using the console</h3>
  <p>Choose   Create
     bucket.</p>
  <h2>Step 2: Upload</h2>
  <p>Upload an object.</p>
</main><footer>Footer</footer></body></html>
"""


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://docs.example.com/a", True),
        ("https://sub.docs.example.com/a", True),
        ("http://docs.example.com/a", False),
        ("https://docs.example.com.evil.test/a", False),
        ("https://evildocs.example.com/a", False),
        ("file:///etc/passwd", False),
    ],
)
def test_url_allowed(url, ok):
    assert url_allowed(url, ALLOWED) is ok


def test_plain_http_only_to_listed_localhost():
    """ADR 0028: a port-forwarded web UI on the local backend."""
    assert url_allowed("http://localhost:8888/lab", ["localhost"])
    assert url_allowed("http://127.0.0.1:6006/", ["127.0.0.1"])
    assert not url_allowed("http://localhost:8888/", ALLOWED)
    assert not url_allowed("http://docs.example.com/", ["docs.example.com", "localhost"])


def test_html_to_text_extracts_main_content():
    title, text, links = html_to_text(HTML, "https://docs.example.com/start.html")
    assert title == "Getting started"
    assert "## Step 1: Create a bucket" in text
    assert "- Choose a unique name" in text
    assert "```\naws s3 mb s3://my-bucket\n```" in text
    assert "Choose Create bucket." in text
    assert "Site nav" not in text and "Footer" not in text and "var x" not in text
    assert links == ["https://docs.example.com/next.html", "https://elsewhere.example.org/x"]


def test_split_sections_by_heading_and_size():
    _, text, _ = html_to_text(HTML)
    sections = split_sections("p", text)
    assert [s.heading for s in sections] == [
        "Getting started",
        "Step 1: Create a bucket",
        "Step 2: Upload",
    ]
    assert "### Using the console" in sections[1].text
    long = split_sections("p", "# Big\n" + "a" * (SECTION_CHARS * 2 + 10), start_index=5)
    assert [s.index for s in long] == [5, 6, 7]
    assert long[0].heading == "Big (part 1)"


def _guide(tmp_path, store=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"Location": "https://bad.example.net/"})
        return httpx.Response(200, text=HTML)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return Guide(ALLOWED, tmp_path, client, store)


def test_guide_load_search_and_snapshot(tmp_path):
    store = EvidenceStore(tmp_path / "runs", "r1")
    guide = _guide(tmp_path, store)
    guide.load("url", "https://docs.example.com/start.html")
    results = guide.search("create bucket permission")
    assert results[0]["heading"] == "Step 1: Create a bucket"
    assert guide.loaded_sources[0]["path"] == "evidence/0001-guide.md"
    assert len(guide.loaded_sources[0]["sha256"]) == 64


def test_guide_rejects_disallowed_urls(tmp_path):
    guide = _guide(tmp_path)
    with pytest.raises(GuideError, match="not an allowed domain"):
        guide.load("url", "https://other.example.org/")
    with pytest.raises(GuideError, match="redirected"):
        guide.load("url", "https://docs.example.com/redirect")


def test_guide_file_source_must_stay_in_product_dir(tmp_path):
    (tmp_path / "guide.md").write_text("# Intro\nHello\n")
    guide = _guide(tmp_path)
    guide.load("file", "guide.md")
    assert guide.sections[0].heading == "Intro"
    with pytest.raises(GuideError, match="inside the product directory"):
        guide.load("file", "../outside.md")


def test_guide_tools(tmp_path):
    guide = _guide(tmp_path, EvidenceStore(tmp_path / "runs", "r1"))
    guide.load("url", "https://docs.example.com/start.html")
    list_sections, read_section, search, open_link = make_guide_tools(guide)
    assert len(list_sections()) == 3
    assert read_section(index=1)["heading"] == "Step 1: Create a bucket"
    assert "error" in read_section(index=99)
    assert search(query="upload")[0]["heading"] == "Step 2: Upload"
    assert open_link(url="https://docs.example.com/start.html")["status"] == "already_loaded"
    assert open_link(url="https://other.example.org/")["status"] == "error"
    loaded = open_link(url="https://docs.example.com/next.html")
    assert loaded["status"] == "loaded"
    assert len(guide.loaded_sources) == 2
