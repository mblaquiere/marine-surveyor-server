import json
import os
import io
import base64
import hmac
import pathlib
import re
import signal
import tempfile
import threading
import subprocess
from flask import Flask, g, request, send_file
from werkzeug.exceptions import RequestEntityTooLarge
from docxtpl import DocxTemplate, InlineImage, Listing
from jinja2 import Environment
from docx.shared import Inches
from PIL import Image, ImageOps

app = Flask(__name__)

# A report carries every photograph from the walk. The app shrinks each one
# before sending, so a full survey runs to ten or fifteen megabytes, but nothing
# stopped a far bigger one arriving and being read whole into the memory of a
# 512MB instance. Over this it now fails as a plain 413, which the app can put
# into words, rather than as an instance that runs out of memory and answers
# 502, which it cannot.
app.config['MAX_CONTENT_LENGTH'] = 64 * 1024 * 1024

# How large one form field that is not a file may be. Flask 3.1 refuses one
# over 500,000 bytes unless told otherwise; before it there was no limit. The
# app sends its photographs as files, but this server still reads one sent as
# text (*_base64), and a photograph as text is past that. So a field may be as
# large as the whole report, as it could be before.
app.config['MAX_FORM_MEMORY_SIZE'] = app.config['MAX_CONTENT_LENGTH']

# How many fields and files one report may have. Unless told otherwise it is
# 1,000. A report sends about 524, two more for each item the owner added and
# one for each photograph.
app.config['MAX_FORM_PARTS'] = 5000


@app.errorhandler(RequestEntityTooLarge)
def _report_too_large(_error):
    # The same 413 stands for two limits. A report within the size limit was
    # refused for its number of parts, and taking photographs off for their
    # size is the wrong advice for that.
    size = request.content_length
    if size is not None and size <= app.config['MAX_CONTENT_LENGTH']:
        print("[📦] Refused a report with too many parts", flush=True)
        return {"error": "That report has too many separate entries to build."}, 413
    print("[📦] Refused a report over the size limit", flush=True)
    return {"error": "That report is too large to build."}, 413


def _temp_file(suffix):
    """A temporary file this request will clean up.

    Every photograph used to make one or two of these with delete=False and
    nothing ever removed them. Render recycles containers often enough that it
    never showed, which is exactly why it would have shown first on a container
    that stayed up.
    """
    handle, path = tempfile.mkstemp(suffix=suffix)
    os.close(handle)
    paths = getattr(g, '_temp_paths', None)
    if paths is None:
        paths = []
        g._temp_paths = paths
    paths.append(path)
    return path


@app.teardown_request
def _remove_temp_files(_error):
    for path in getattr(g, '_temp_paths', []):
        try:
            os.remove(path)
        except OSError as e:
            print(f"[⚠️] Could not remove {path}: {e}", flush=True)

# Shared secret with the app, sent as the X-Report-Key header on every
# /generate_report call. Set on Render's dashboard, not committed here -- see
# render.yaml. A report carries a name, an address, a boat's registration
# numbers and every photo taken of it, and until this existed the endpoint
# handed all of it to anyone who asked, with nothing to check who was asking.
REPORT_API_KEY = os.environ.get('REPORT_API_KEY')

# The only two templates this server has. `template` arrives on the form, and
# without this it went straight into DocxTemplate with nothing checked -- an
# unvalidated path, behind a key that ships inside every copy of the app. The
# key is a shared secret at best; this is the part that does not depend on it.
TEMPLATES = (
    'survey_template_01a.docx',
    'survey_template_owner.docx',
)


def _report_key_is_valid(provided):
    """True only if the server has a key configured and it matches.

    No key configured is not "open" -- it means every request gets refused
    until one is set. A check that quietly does nothing when misconfigured
    is worse than the check not existing, because it looks like protection.
    """
    if not REPORT_API_KEY or not provided:
        return False
    return hmac.compare_digest(provided, REPORT_API_KEY)

def _keep_line_breaks(context):
    """Let a field the owner typed on several lines print on several lines.

    A plain string goes into the document as one run of text, and Word does not
    break a line at a newline character, so a three-paragraph Survey Overview
    printed as one paragraph. docxtpl's Listing escapes the text and turns each
    newline into a line break inside the same run, so the template's font and
    size carry through.

    Before wrapping, Windows and old Mac line endings become plain newlines, so
    one break is one break and not two. A tab becomes a space in every field:
    Listing would print a real tab, which jumps to the next tab stop, and a
    plain string would carry a tab character Word shows unpredictably.

    Only strings that hold a break are wrapped. The *_findings fields are left
    alone: they are split into one finding per line further up, and the
    template never prints them whole.
    """
    for key, value in list(context.items()):
        if not isinstance(value, str) or key.endswith('_findings'):
            continue
        text = value.replace('\r\n', '\n').replace('\r', '\n').replace('\t', ' ')
        context[key] = Listing(text) if '\n' in text else text

def _split_to_lines(value):
    """
    Split a newline-separated string into a clean list of non-empty lines.
    Falls back to ['None Observed'] if there are no lines.
    """
    text = "" if value is None else str(value)
    raw_lines = text.split('\n')
    lines = [ln.strip() for ln in raw_lines if ln.strip()]
    return lines if lines else ["None Observed"]


SEVERITIES = ("aa", "a", "b", "c", "monitor", "ftr")


def _findings_printed(value):
    """How many findings a block printed. "None Observed" is none."""
    text = "" if value is None else str(value)
    return len([ln for ln in text.split('\n') if ln.strip()])


def _findings_header(counts):
    """X-Report-Findings, so the app can see what reached the report.

    The app knows how many findings it sent in each block. Before this, the
    only way to learn how many the report printed was to open it and count,
    which is how a whole Monitor block went missing for a week.
    """
    return ";".join(f"{sev}={counts.get(sev, 0)}" for sev in SEVERITIES)



def prepare_image(path, max_width=1200):
    """
    Turn a photo the right way up, and shrink it if it is wider than the page
    can use. Returns a path to use in the document -- the original if nothing
    needed doing, otherwise a new temporary file -- or None if the file is not
    a picture that can be opened.

    None rather than the original path: handing back a file Pillow could not
    read only moved the failure into doc.render, where it became a 500 and
    the whole report was lost for one bad photograph. The caller leaves that
    frame empty instead.

    Phones almost never rotate the pixels when you turn the camera. They write
    the pixels the way the sensor saw them and add an EXIF orientation tag
    saying which way is up. Word ignores that tag, so a photo taken in portrait
    lands on the page on its side. exif_transpose rotates the pixels for real
    and drops the tag.
    """
    try:
        with Image.open(path) as img:
            # Tag 274 is Orientation. 1 means "already upright"; missing means
            # the same. Ask before transposing, because exif_transpose hands
            # back a new object either way and cannot be used as the answer.
            orientation = (img.getexif() or {}).get(274, 1)
            rotated = orientation not in (1, None)
            upright = ImageOps.exif_transpose(img) if rotated else img

            if upright.width > max_width:
                ratio = max_width / upright.width
                new_height = int(upright.height * ratio)
                upright = upright.resize((max_width, new_height), Image.LANCZOS)
            elif not rotated:
                return path

            if upright.mode not in ("RGB", "L"):
                upright = upright.convert("RGB")

            prepared = _temp_file(".jpg")
            upright.save(prepared, format='JPEG', quality=85)
            return prepared
    except Exception as e:
        print(f"[⚠️] Image prepare failed for {path}: {e}; frame left empty", flush=True)
    return None


# Well past any real conversion. Without a limit a LibreOffice that hangs holds
# its thread until Render kills the whole instance.
CONVERSION_SECONDS = 120

# One LibreOffice at a time. Each run has its own profile, so two together
# would work, but each takes a large part of the 512 MB this server has. The
# live server is one process with four threads, so a lock in it is enough.
_one_conversion = threading.Lock()


def _convert_to_pdf(docx_path, out_dir):
    """Run LibreOffice on a Word file. The PDF lands in out_dir.

    Two runs that share a profile folder cannot run together: the second
    fails, and its report used to come back as Word. So each has its own,
    inside out_dir, which the caller removes.
    """
    profile = pathlib.Path(out_dir, "profile").as_uri()
    with _one_conversion:
        # The time limit starts here, not while waiting for the lock.
        return _run_to_the_end(
            [
                "libreoffice",
                f"-env:UserInstallation={profile}",
                "--headless",
                "--convert-to", "pdf",
                "--outdir", out_dir,
                docx_path,
            ],
            CONVERSION_SECONDS,
        )


def _run_to_the_end(command, seconds):
    """subprocess.run with a time limit that stops everything it started.

    `libreoffice` starts a second program, soffice.bin, which does the work.
    subprocess.run stops only the first, so one that hung would stay, holding
    its memory, after its report had been answered. The two share a process
    group of their own, and the group is what is stopped.
    """
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    with process:
        try:
            stdout, stderr = process.communicate(timeout=seconds)
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


@app.route('/generate_report', methods=['POST'])
def generate_report():
    if not _report_key_is_valid(request.headers.get('X-Report-Key')):
        if not REPORT_API_KEY:
            print(
                "[🔒] REPORT_API_KEY is not set on this server -- refusing "
                "every request until it is. Set it on Render's dashboard.",
                flush=True,
            )
            return {"error": "Server is not configured to accept report requests."}, 500
        print("[🔒] Rejected /generate_report: missing or wrong X-Report-Key", flush=True)
        return {"error": "Missing or invalid X-Report-Key."}, 401

    form = request.form.to_dict()
    files = request.files

    for name, file in files.items():
        print(f"[📥] Received uploaded file: {name}, filename={file.filename}, content_type={file.content_type}", flush=True)

    requested_format = form.get("format", "docx").lower()
    template_name = form.get("template", "survey_template_01a.docx")
    if template_name not in TEMPLATES:
        print(f"[🚫] Refused unknown template: {template_name!r}", flush=True)
        return {"error": "Unknown template."}, 400

    doc = DocxTemplate(template_name)

    # Base context: all non-file, non-photo-path fields
    context = {
        k: v for k, v in form.items()
        if not k.endswith('_photo') and not k.endswith('_photo_path') and not k.endswith('_base64') and k != 'template' and k != 'format'
    }

    # A finding's photograph, which the severity loops further down place
    # beside its text. Named <severity>_finding_<n>_photo.
    FINDING_PHOTO = re.compile(r"^(aa|a|b|c|monitor|ftr)_finding_\d+_photo")

    # Resolve image keys from either of *_photo, *_base64
    image_keys = set()
    for key in list(form.keys()) + list(files.keys()):
        # Findings photographs are handled with their findings, not as
        # standalone placeholders. Without this they would be decoded and
        # resized twice, and land in the context under a name no template has.
        if FINDING_PHOTO.match(key):
            continue
        # No _photo_path here any more. It named a file for the server to read
        # off its own disk, and the app never sends one -- it strips those and
        # re-sends each as an uploaded file. So the only caller it could ever
        # have served was one poking at the endpoint.
        if key.endswith('_photo') or key.endswith('_base64'):
            base = key.replace('_photo', '').replace('_base64', '')
            image_keys.add(base)

    print(f"[🔎] Found image_keys: {image_keys}", flush=True)

    # Attach images into context
    for base in image_keys:
        field_name = base + '_photo'
        print(f"[🔄] Evaluating field: {field_name}", flush=True)

        if field_name in files:
            print(f"[🖼️] Using uploaded file for {field_name}", flush=True)
            file = files[field_name]
            temp_path = _temp_file(os.path.splitext(file.filename)[1])
            file.save(temp_path)

            temp_path = prepare_image(temp_path)
            context[field_name] = (
                InlineImage(doc, temp_path, width=Inches(4.5)) if temp_path else ""
            )

        elif base + '_base64' in form:
            print(f"[🧬] Decoding base64 for {field_name}", flush=True)
            try:
                data = base64.b64decode(form[base + '_base64'])
                temp_path = _temp_file(".jpg")
                with open(temp_path, 'wb') as handle:
                    handle.write(data)
                temp_path = prepare_image(temp_path)
                context[field_name] = (
                    InlineImage(doc, temp_path, width=Inches(4.5)) if temp_path else ""
                )
            except Exception as e:
                print(f"[⚠️] Failed to decode base64 for {field_name}: {e}", flush=True)

    # Build arrays for severity loops in the template.
    #
    # "monitor" is not a professional survey grade. It means watch this, which
    # is what an owner writes down most of the time -- 43 of the 56 findings on
    # SV Liquid are monitor. Without it the report omits three quarters of what
    # a walk turned up. Harmless on the older template, which has no block to
    # loop over it; the owner template has one.
    findings_counts = {}
    for sev in SEVERITIES:
        key = f"{sev}_findings"
        lines = _split_to_lines(context.get(key))
        context[f"{sev}_findings_list"] = lines
        findings_counts[sev] = _findings_printed(context.get(key))

        # The same findings, each able to carry a photograph.
        #
        # Two shapes rather than one because the older professional template
        # loops over plain strings and still has to work. The owner template
        # loops over these instead.
        #
        # A finding without a photograph is an assertion; with one it is
        # evidence. That is the whole reason for this.
        items = []
        for n, text in enumerate(lines, start=1):
            photo = ""
            field = f"{sev}_finding_{n}_photo"
            if field in files:
                uploaded = files[field]
                saved = _temp_file(
                    os.path.splitext(uploaded.filename)[1] or ".jpg"
                )
                uploaded.save(saved)
                ready = prepare_image(saved)
                # Narrower than the walk-round photographs at 4.5". A finding
                # photograph is a detail shot sitting under one line of text,
                # not a plate.
                if ready:
                    photo = InlineImage(doc, ready, width=Inches(3.0))
                    print(f"[📸] {field} attached", flush=True)
            items.append({"text": text, "photo": photo})
        context[f"{sev}_findings_items"] = items

    findings_header = _findings_header(findings_counts)
    print(f"[lists] {findings_header}", flush=True)

    _keep_line_breaks(context)

    # Autoescape so a & or < the owner typed reaches the page as typed rather
    # than breaking the document's XML. A Listing escapes its own text.
    env = Environment(autoescape=True)

    # Render with context and custom env
    doc.render(context, jinja_env=env)

    # Save and optionally convert to PDF
    with tempfile.TemporaryDirectory() as temp_dir:
        docx_path = os.path.join(temp_dir, "report.docx")
        doc.save(docx_path)
        print(f"[💾] DOCX saved to: {docx_path}", flush=True)

        if requested_format == "pdf":
            pdf_path = os.path.join(temp_dir, "report.pdf")
            try:
                result = _convert_to_pdf(docx_path, temp_dir)

                print("[📄] LibreOffice stdout:\n", result.stdout, flush=True)
                print("[⚠️] LibreOffice stderr:\n", result.stderr, flush=True)

                if result.returncode != 0:
                    raise RuntimeError(f"LibreOffice conversion failed: {result.stderr}")

                if not os.path.exists(pdf_path):
                    raise FileNotFoundError(f"Expected PDF not found at {pdf_path}")

                # 🔐 Read into memory BEFORE leaving the temp_dir context
                with open(pdf_path, "rb") as f:
                    pdf_bytes = f.read()

                print(f"[✅] PDF generated: {pdf_path}", flush=True)
                response = send_file(
                    io.BytesIO(pdf_bytes),
                    as_attachment=True,
                    download_name="report.pdf",
                    mimetype="application/pdf",
                )
                response.headers["X-Report-Findings"] = findings_header
                return response
            except Exception as e:
                print(f"[❌] PDF generation failed: {e}. Falling back to DOCX.", flush=True)
                # fall through to DOCX return below

        # Default/Docx return path (or PDF fallback)
        with open(docx_path, "rb") as f:
            docx_bytes = f.read()

        response = send_file(
            io.BytesIO(docx_bytes),
            as_attachment=True,
            download_name="report.docx",
            mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        response.headers["X-Report-Findings"] = findings_header
        return response


@app.route('/health')
def health():
    return {"status": "ok"}


if __name__ == "__main__":
    port = int(os.environ.get('PORT', 5000))
    # Off unless asked for. Flask's debug mode opens the Werkzeug debugger --
    # a console that runs arbitrary Python -- to anyone who can trigger an
    # unhandled exception. Fine on a laptop, not fine on the internet. Set
    # FLASK_DEBUG=1 locally if you want it back.
    debug = os.environ.get('FLASK_DEBUG') == '1'
    app.run(host='0.0.0.0', port=port, debug=debug)
