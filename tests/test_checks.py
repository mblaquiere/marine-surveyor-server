"""R19: the template check knows what the app sends, and the report says what
it printed."""

import os
import re
import subprocess
import sys
import zipfile

import pytest

from conftest import OWNER_TEMPLATE, ROOT, jpeg_bytes

CHECK = os.path.join(ROOT, "scripts", "check_template.py")


def _run_check(path):
    return subprocess.run(
        [sys.executable, CHECK, str(path)],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )


def _copy_without(tmp_path, placeholder):
    """A copy of the owner template with one placeholder taken out."""
    source = os.path.join(ROOT, OWNER_TEMPLATE)
    target = tmp_path / "template.docx"
    pattern = re.compile(r"\{\{\s*" + re.escape(placeholder) + r"\s*\}\}")
    removed = 0
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(target, "w") as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "word/document.xml":
                text = data.decode("utf-8")
                text, removed = pattern.subn("", text)
                data = text.encode("utf-8")
            dst.writestr(item, data)
    assert removed == 1, f"expected {placeholder} once in the template, found {removed}"
    return target


def test_check_passes_on_the_real_template():
    result = _run_check(os.path.join(ROOT, OWNER_TEMPLATE))
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("placeholder", ["vessel_photo", "survey_overview"])
def test_check_refuses_a_template_that_lost_what_the_app_sends(tmp_path, placeholder):
    result = _run_check(_copy_without(tmp_path, placeholder))
    assert result.returncode == 1
    assert (
        f"the template has lost {{{{ {placeholder} }}}}; the app sends it"
        in result.stdout
    )


@pytest.mark.parametrize("fmt", ["docx", "pdf"])
def test_findings_header_counts_empty_blocks_as_none(client, post_report, fmt):
    # The two returns: a PDF, and a Word file. Where there is no LibreOffice the
    # PDF request falls back to Word.
    response = post_report({"aa_findings": "", "b_findings": "  \n "}, fmt=fmt)
    assert response.status_code == 200
    assert response.headers["X-Report-Findings"] == "aa=0;a=0;b=0;c=0;monitor=0;ftr=0"


def test_findings_header_counts_full_blocks(client, post_report):
    monitor = "\n".join(f"Monitor item {n}" for n in range(1, 44))
    response = post_report(
        {
            "a_findings": "Seacock seized\nNo fire extinguisher",
            "b_findings": "One\nTwo\n\nThree\nFour\nFive\n",
            "monitor_findings": monitor,
            "ftr_findings": "Teak worn",
        },
        files={"b_finding_2_photo": (jpeg_bytes(), "two.jpg")},
    )
    assert response.status_code == 200
    assert response.headers["X-Report-Findings"] == "aa=0;a=2;b=5;c=0;monitor=43;ftr=1"
