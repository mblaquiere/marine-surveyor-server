"""R12, server half: one file that is not a picture leaves its frame empty and
the rest of the report is still built."""

from conftest import paragraph_texts, document_xml, jpeg_bytes

NOT_A_PICTURE = b"This is a text file, not a photograph.\n"


def _pictures(response):
    root = document_xml(response)
    return root.findall(
        ".//{http://schemas.openxmlformats.org/drawingml/2006/picture}pic"
    )


def test_a_text_file_as_a_walk_round_frame_still_gives_a_report(client, post_report):
    response = post_report(
        {"vessel_name": "Test 01"},
        files={
            "port_side_photo": (NOT_A_PICTURE, "port_side.jpg"),
            "vessel_photo": (jpeg_bytes(), "vessel.jpg"),
        },
    )
    assert response.status_code == 200
    assert response.headers["Content-Type"].startswith(
        "application/vnd.openxmlformats"
    )
    # The good photograph is still there; the bad one is not.
    assert len(_pictures(response)) == 1
    assert "Test 01" in "".join(paragraph_texts(document_xml(response)))


def test_a_text_file_as_a_finding_photo_still_gives_a_report(client, post_report):
    response = post_report(
        {"b_findings": "Chafe on the jib sheet"},
        files={"b_finding_1_photo": (NOT_A_PICTURE, "finding.jpg")},
    )
    assert response.status_code == 200
    assert response.headers["Content-Type"].startswith(
        "application/vnd.openxmlformats"
    )
    assert len(_pictures(response)) == 0
    assert "Chafe on the jib sheet" in paragraph_texts(document_xml(response))
    assert response.headers["X-Report-Findings"] == "aa=0;a=0;b=1;c=0;monitor=0;ftr=0"


def test_a_bad_base64_frame_still_gives_a_report(client, post_report):
    import base64

    response = post_report(
        {"galley_base64": base64.b64encode(NOT_A_PICTURE).decode("ascii")}
    )
    assert response.status_code == 200
    assert len(_pictures(response)) == 0
