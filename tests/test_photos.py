"""C12: what Pillow does with the photographs a phone sends, and that a
photograph sent as text is not refused for its size."""

import base64
import io
import os
import random
import re
import zipfile

import pytest
from PIL import Image

from conftest import ROOT, document_xml

RED = (200, 30, 30)
BLUE = (30, 30, 200)
PIC = ".//{http://schemas.openxmlformats.org/drawingml/2006/picture}pic"


def _saved(image, fmt, **options):
    buffer = io.BytesIO()
    image.save(buffer, format=fmt, **options)
    return buffer.getvalue()


def _two_halves(width, height):
    """Red on the left, blue on the right."""
    image = Image.new("RGB", (width, height), RED)
    image.paste(BLUE, (width // 2, 0, width, height))
    return image


def _noise(width, height):
    """A photograph that JPEG cannot make small."""
    return Image.frombytes("RGB", (width, height), random.Random(1).randbytes(width * height * 3))


def _pictures(response):
    """Every picture in the Word file, opened."""
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.data)) as zf:
        images = [
            Image.open(io.BytesIO(zf.read(n)))
            for n in zf.namelist()
            if n.startswith("word/media/")
        ]
    assert len(document_xml(response).findall(PIC)) == len(images)
    return images


def _near(pixel, colour):
    return all(abs(a - b) < 40 for a, b in zip(pixel, colour))


@pytest.mark.parametrize("width", [400, 3000])
def test_a_sideways_phone_photo_is_turned_the_right_way_up(post_report, width):
    # Orientation 6: the camera was held upright, and the top of the scene is
    # at the left of the pixels.
    exif = Image.Exif()
    exif[274] = 6
    photo = _saved(_two_halves(width, width // 2), "JPEG", exif=exif)
    [picture] = _pictures(post_report(files={"vessel_photo": (photo, "v.jpg")}))

    assert picture.height == picture.width * 2
    assert picture.width == min(width // 2, 1200)
    middle = picture.width // 2
    assert _near(picture.getpixel((middle, 10)), RED)
    assert _near(picture.getpixel((middle, picture.height - 10)), BLUE)
    # The mark is gone, so nothing turns it a second time.
    assert picture.getexif().get(274, 1) == 1


@pytest.mark.parametrize("width", [300, 2000])
@pytest.mark.parametrize("mode", ["RGBA", "LA", "P"])
def test_a_png_with_see_through_parts_prints(post_report, width, mode):
    image = Image.new("RGBA", (width, 200), RED + (255,))
    image.paste((0, 0, 0, 0), (0, 0, width // 2, 200))
    options = {}
    if mode == "P":
        image = image.convert("P")
        options["transparency"] = 0
    elif mode == "LA":
        image = image.convert("LA")
    photo = _saved(image, "PNG", **options)
    [picture] = _pictures(post_report(files={"vessel_photo": (photo, "v.png")}))
    # Small enough goes in as it came; a wide one is made a JPEG.
    assert picture.size == ((300, 200) if width == 300 else (1200, 120))
    assert picture.format == ("PNG" if width == 300 else "JPEG")


@pytest.mark.parametrize(
    "content",
    [
        # The start of a HEIC file. This Pillow has no HEIC reader.
        b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 200,
        # A photograph whose upload stopped halfway.
        _saved(_noise(1600, 800), "JPEG")[:60000],
        b"",
    ],
    ids=["heic", "cut short", "empty"],
)
def test_a_photo_that_cannot_be_read_leaves_its_frame_empty(post_report, content):
    response = post_report(
        {"vessel_name": "Test 01"}, files={"vessel_photo": (content, "v.heic")}
    )
    assert _pictures(response) == []


def test_a_large_jpeg_is_made_the_width_of_the_page(post_report):
    photo = _saved(_two_halves(8000, 6000), "JPEG", quality=95)
    [picture] = _pictures(post_report(files={"vessel_photo": (photo, "v.jpg")}))
    assert picture.size == (1200, 900)
    assert _near(picture.getpixel((100, 450)), RED)
    assert _near(picture.getpixel((1100, 450)), BLUE)


def test_a_photo_sent_as_text_is_not_refused_for_its_size(post_report):
    """Flask 3.1 refuses a field over 500,000 bytes unless it is told not to."""
    text = base64.b64encode(_saved(_noise(1600, 1200), "JPEG", quality=90)).decode()
    assert len(text) > 1_000_000
    [picture] = _pictures(post_report({"vessel_base64": text}))
    assert picture.size == (1200, 900)


def test_the_server_never_uses_imagemath():
    """Pillow 13.0.0 has a fault there with no fix out. See requirements.txt."""
    with open(os.path.join(ROOT, "app.py"), encoding="utf-8") as f:
        assert not re.search(r"ImageMath", f.read())
