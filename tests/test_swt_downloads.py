"""The download cache in front of the SWT-bench harness: no network, no harness checkout."""
import subprocess
import sys

import pytest

requests = pytest.importorskip("requests")

from testagent import swt  # noqa: E402

URL = swt.RAW + "django/django/abc123/tests/requirements/py3.txt"


class Reply:
    def __init__(self, status_code, text=""):
        self.status_code, self.text = status_code, text


@pytest.fixture
def github(monkeypatch):
    """A stand-in for ``requests.get`` that answers from a script and counts the calls."""
    script, calls = [], []

    def get(url, *args, **kwargs):
        calls.append(url)
        reply = script.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(requests, "get", get)
    return script, calls


def test_a_refused_download_is_retried_and_then_kept(github, tmp_path):
    script, calls = github
    script += [Reply(429), requests.ConnectionError("reset"), Reply(200, "asgiref\n")]
    swt.cache_downloads(tmp_path, waits=(0, 0, 0))
    assert requests.get(URL, headers={}).text == "asgiref\n" and len(calls) == 3
    # every later request for the same file is answered from disk: the script is empty by now
    again = requests.get(URL, headers={})
    assert (again.status_code, again.text) == (200, "asgiref\n") and len(calls) == 3
    assert [p.read_text() for p in tmp_path.iterdir()] == ["asgiref\n"]


def test_a_missing_path_is_passed_on_and_not_kept(github, tmp_path):
    script, calls = github
    script += [Reply(404), Reply(404)]
    swt.cache_downloads(tmp_path, waits=(0, 0))
    assert requests.get(URL).status_code == 404 and requests.get(URL).status_code == 404
    assert len(calls) == 2 and not list(tmp_path.iterdir())     # the harness tries its next path itself


def test_a_download_that_stays_refused_is_reported_as_before(github, tmp_path):
    script, calls = github
    script += [Reply(429), Reply(429), Reply(429)]
    swt.cache_downloads(tmp_path, waits=(0, 0))
    assert requests.get(URL).status_code == 429 and len(calls) == 3
    script += [requests.ConnectionError("down")] * 3
    with pytest.raises(requests.ConnectionError):
        requests.get(URL)


def test_other_hosts_are_left_alone_and_wrapping_happens_once(github, tmp_path):
    script, calls = github
    script += [Reply(500), Reply(500)]
    swt.cache_downloads(tmp_path, waits=(0,))
    wrapped = requests.get
    swt.cache_downloads(tmp_path)
    assert requests.get is wrapped
    assert requests.get("https://example.org/x").status_code == 500 and len(calls) == 1    # no retry, no file


def test_the_evaluation_starts_the_harness_with_the_cache(tmp_path, monkeypatch):
    # a stand-in harness whose main prints what it downloads and the arguments it received
    harness = tmp_path / "harness"
    (harness / "src").mkdir(parents=True)
    (harness / "src" / "__init__.py").write_text("")
    (harness / "src" / "main.py").write_text(
        "import sys, requests\n"
        f"print(requests.get({URL!r}).text.strip(), sys.argv[1:], __name__)\n")
    cache = tmp_path / "cache"
    monkeypatch.setenv("TESTAGENT_SWT_CACHE", str(cache))
    monkeypatch.setattr(requests, "get", lambda url, **kw: Reply(200, "kept on disk\n"))
    swt.cache_downloads(cache)
    requests.get(URL)                                           # this process fills the cache ...
    cmd, env = swt.main_command(harness, ["--run_id", "r1"])
    done = subprocess.run(cmd, cwd=harness, env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-1500:]
    assert done.stdout.strip() == "kept on disk ['--run_id', 'r1'] __main__"   # ... and the harness reads it
