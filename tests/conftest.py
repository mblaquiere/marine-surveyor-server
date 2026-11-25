"""Shared set-up for the server's tests.

Every test posts to /generate_report through Flask's test client, the way the
app does, and reads the Word file that comes back. Nothing here reads .env or
the real report key: the key is a made-up value set on the module for the
length of each test.
"""

import io
import os
import sys
import zipfile

import pytest
from lxml import etree

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import app as server  # noqa: E402

FAKE_KEY = "not-the-real-key-tests-only"
OWNER_TEMPLATE = "survey_template_owner.docx"
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W}


@pytest.fixture
def client(monkeypatch):
    # The templates are opened by a path relative to the working directory, as
    # they are on Render.
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(server, "REPORT_API_KEY", FAKE_KEY)
    server.app.config["TESTING"] = True
    return server.app.test_client()


@pytest.fixture
def post_report(client):
    """Post a report and hand back the response."""

    def post(fields=None, files=None, fmt="docx"):
        data = {"template": OWNER_TEMPLATE, "format": fmt}
        data.update(fields or {})
        for name, (content, filename) in (files or {}).items():
            data[name] = (io.BytesIO(content), filename)
        return client.post(
            "/generate_report",
            data=data,
            headers={"X-Report-Key": FAKE_KEY},
            content_type="multipart/form-data",
        )

    return post


def document_xml(response):
    """The parsed word/document.xml of a Word file in a response."""
    with zipfile.ZipFile(io.BytesIO(response.data)) as zf:
        return etree.fromstring(zf.read("word/document.xml"))


def run_holding(root, text):
    """The one run whose text contains `text`."""
    runs = [
        r
        for r in root.iter(f"{{{W}}}r")
        if text in "".join(r.xpath(".//w:t/text()", namespaces=NS))
    ]
    assert len(runs) == 1, f"expected one run holding {text!r}, found {len(runs)}"
    return runs[0]


def paragraph_texts(root):
    return [
        "".join(p.xpath(".//w:t/text()", namespaces=NS))
        for p in root.iter(f"{{{W}}}p")
    ]


def jpeg_bytes(width=40, height=30):
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (40, 90, 160)).save(buffer, format="JPEG")
    return buffer.getvalue()
