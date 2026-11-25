"""R13: a field typed on several lines prints on several lines."""

import zipfile

from lxml import etree

from conftest import (
    NS,
    OWNER_TEMPLATE,
    W,
    document_xml,
    paragraph_texts,
    run_holding,
)


def _template_rpr(placeholder):
    with zipfile.ZipFile(OWNER_TEMPLATE) as zf:
        root = etree.fromstring(zf.read("word/document.xml"))
    run = run_holding(root, placeholder)
    return etree.tostring(run.find(f"{{{W}}}rPr"))


def _breaks(run):
    return run.findall(f"{{{W}}}br")


def test_three_paragraphs_break_inside_the_placeholders_run(client, post_report):
    overview = "The hull is sound.\n\nThe rig was not inspected.\n\nSee findings."
    response = post_report({"survey_overview": overview})
    assert response.status_code == 200

    root = document_xml(response)
    run = run_holding(root, "The hull is sound.")

    # All three paragraphs in the one run, with the breaks between them.
    texts = run.xpath("./w:t/text()", namespaces=NS)
    # An empty line between paragraphs is a break with no text, so two breaks.
    assert texts == ["The hull is sound.", "The rig was not inspected.", "See findings."]
    assert len(_breaks(run)) == 4

    # And that run still carries the placeholder's own formatting.
    assert etree.tostring(run.find(f"{{{W}}}rPr")) == _template_rpr("survey_overview")


def test_findings_are_still_split_one_per_paragraph(client, post_report):
    response = post_report({"b_findings": "Chafe on the jib sheet\nLoose stanchion base\n"})
    assert response.status_code == 200

    texts = paragraph_texts(document_xml(response))
    assert "Chafe on the jib sheet" in texts
    assert "Loose stanchion base" in texts
    # Not run together, and no break carried in.
    assert not any("Chafe on the jib sheet" in t and "Loose" in t for t in texts)
    assert response.headers.get("Content-Type", "").startswith(
        "application/vnd.openxmlformats"
    )


def test_special_characters_come_out_as_typed(client, post_report):
    typed = "Bow & stern < 2\" apart > 'expected'\nSecond line & more"
    response = post_report({"survey_overview": typed})
    assert response.status_code == 200

    run = run_holding(document_xml(response), "Bow & stern")
    assert run.xpath("./w:t/text()", namespaces=NS) == [
        "Bow & stern < 2\" apart > 'expected'",
        "Second line & more",
    ]


def test_special_characters_on_one_line_come_out_as_typed(client, post_report):
    response = post_report({"weather": "Wind < 10kn & \"calm\" 'enough'"})
    assert response.status_code == 200
    assert "Wind < 10kn & \"calm\" 'enough'" in "".join(
        paragraph_texts(document_xml(response))
    )


def test_a_tab_becomes_a_space(client, post_report):
    response = post_report({"survey_overview": "Engine\thours 1200\nTanks\tfull"})
    assert response.status_code == 200

    run = run_holding(document_xml(response), "Engine hours 1200")
    assert run.xpath("./w:t/text()", namespaces=NS) == ["Engine hours 1200", "Tanks full"]
    assert run.find(f"{{{W}}}tab") is None


def test_a_tab_on_one_line_becomes_a_space(client, post_report):
    response = post_report({"weather": "Sunny\tlight wind"})
    assert response.status_code == 200
    texts = "".join(paragraph_texts(document_xml(response)))
    assert "Sunny light wind" in texts
    assert "\t" not in texts


def test_windows_line_ending_gives_one_break(client, post_report):
    response = post_report({"survey_overview": "First line\r\nSecond line\rThird line"})
    assert response.status_code == 200

    run = run_holding(document_xml(response), "First line")
    assert run.xpath("./w:t/text()", namespaces=NS) == [
        "First line",
        "Second line",
        "Third line",
    ]
    assert len(_breaks(run)) == 2
