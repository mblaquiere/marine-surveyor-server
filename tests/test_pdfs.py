"""C10: two PDFs asked for at once both come back as PDF, and a LibreOffice
that hangs is stopped, all of it."""

import os
import shutil
import threading
import time

import pytest

import app as server
from conftest import FAKE_KEY, OWNER_TEMPLATE

PDF = "application/pdf"
WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _ask_at_once(client, count):
    """Ask for `count` PDFs at the same moment. Their content types, in order."""
    gate = threading.Barrier(count)
    answers = [None] * count

    def ask(n):
        own_client = server.app.test_client()
        gate.wait()
        answers[n] = own_client.post(
            "/generate_report",
            data={"template": OWNER_TEMPLATE, "format": "pdf", "vessel_name": f"Boat {n}"},
            headers={"X-Report-Key": FAKE_KEY},
        )

    threads = [threading.Thread(target=ask, args=(n,)) for n in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert [a.status_code for a in answers] == [200] * count
    return answers


@pytest.fixture
def stand_in(tmp_path, monkeypatch):
    """Put a shell script in LibreOffice's place. It finds its output folder in
    $OUT and its profile in $PROFILE, and can write to $LOG."""
    log = tmp_path / "log"
    log.touch()

    def install(body):
        script = tmp_path / "bin" / "libreoffice"
        script.parent.mkdir()
        script.write_text(
            "#!/bin/sh\n"
            f"LOG={log}\n"
            'for a in "$@"; do\n'
            '  case "$a" in -env:UserInstallation=*) PROFILE="${a#*=}";; esac\n'
            '  [ "$last" = "--outdir" ] && OUT="$a"\n'
            '  last="$a"\n'
            "done\n" + body
        )
        script.chmod(0o755)
        monkeypatch.setenv("PATH", f"{script.parent}:{os.environ['PATH']}")
        return log

    return install


@pytest.mark.skipif(not shutil.which("libreoffice"), reason="needs LibreOffice")
def test_two_pdfs_at_once_both_come_back_as_pdf(client):
    answers = _ask_at_once(client, 2)
    assert [a.mimetype for a in answers] == [PDF, PDF]
    assert all(a.data.startswith(b"%PDF") for a in answers)


def test_conversions_run_one_at_a_time_each_with_its_own_profile(client, stand_in):
    log = stand_in(
        'echo "start $PROFILE" >> $LOG\nsleep 0.3\necho x > $OUT/report.pdf\n'
        'echo "end $PROFILE" >> $LOG\n'
    )
    answers = _ask_at_once(client, 3)
    assert [a.mimetype for a in answers] == [PDF] * 3

    lines = [line.split() for line in log.read_text().splitlines()]
    assert [word for word, _ in lines] == ["start", "end"] * 3
    profiles = [profile for _, profile in lines[::2]]
    assert len(set(profiles)) == 3
    for profile in profiles:
        assert profile.startswith("file:///")
        # In the run's own folder, which has gone with it.
        assert not os.path.exists(os.path.dirname(profile[len("file://"):]))


def test_waiting_does_not_use_up_the_time_limit(client, stand_in, monkeypatch):
    monkeypatch.setattr(server, "CONVERSION_SECONDS", 1.5)
    stand_in("sleep 1\necho x > $OUT/report.pdf\n")
    started = time.monotonic()
    answers = _ask_at_once(client, 3)
    assert time.monotonic() - started >= 3
    assert [a.mimetype for a in answers] == [PDF] * 3


def _running(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            # Z is one that has stopped and waits to be counted.
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_one_that_hangs_is_stopped_with_all_it_started(
    post_report, stand_in, monkeypatch
):
    monkeypatch.setattr(server, "CONVERSION_SECONDS", 1)
    # As the real one does: the first program starts a second and waits for it.
    log = stand_in("sleep 60 &\necho $! >> $LOG\necho $$ >> $LOG\nwait\n")

    started = time.monotonic()
    response = post_report(fmt="pdf")
    assert time.monotonic() - started < 10
    # The report is not lost: it comes back as Word.
    assert (response.status_code, response.mimetype) == (200, WORD)

    pids = log.read_text().split()
    assert len(pids) == 2
    deadline = time.monotonic() + 5
    while any(_running(p) for p in pids) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert [p for p in pids if _running(p)] == []

    # And the next one is not kept waiting for it.
    assert server._one_conversion.acquire(timeout=1)
    server._one_conversion.release()
