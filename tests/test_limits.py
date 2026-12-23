"""C11: a report with many parts is built, and each limit says what it is."""

import io

import app as server
from conftest import FAKE_KEY, document_xml, paragraph_texts


def test_1500_parts_give_a_report(post_report):
    fields = {f"added_item_{n}": f"Item {n}" for n in range(1500)}
    response = post_report({"vessel_name": "Test 01", **fields})
    assert response.status_code == 200
    assert "Test 01" in "".join(paragraph_texts(document_xml(response)))


def test_too_many_parts_is_not_called_too_large(post_report):
    response = post_report({f"added_item_{n}": "x" for n in range(5001)})
    assert response.status_code == 413
    assert response.get_json() == {
        "error": "That report has too many separate entries to build."
    }


def test_over_64_mb_is_still_refused_as_too_large(client):
    assert server.app.config["MAX_CONTENT_LENGTH"] == 64 * 1024 * 1024
    response = client.post(
        "/generate_report",
        data={"vessel_photo": (io.BytesIO(b"\0" * (64 * 1024 * 1024 + 1)), "v.jpg")},
        headers={"X-Report-Key": FAKE_KEY},
        content_type="multipart/form-data",
    )
    assert response.status_code == 413
    assert response.get_json() == {"error": "That report is too large to build."}
