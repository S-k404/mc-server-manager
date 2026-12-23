"""Network calls retry what a second try can fix, give up with a sentence, and never leave a half-downloaded file."""
import hashlib
import http.client
import io
import ssl
import urllib.error
import urllib.request

import pytest

from mcctl import core, provision
from mcctl.core import Fail


class Reply:
    """What a fake urlopen hands back: a body, headers, and optionally an error halfway through reading it."""

    def __init__(self, body=b"", headers=None, read_error=None):
        self.io = io.BytesIO(body)
        self.headers = headers or {}
        self.read_error = read_error

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=-1):
        if self.read_error:
            raise self.read_error
        return self.io.read(n)


def http_error(code, retry_after=None):
    hdrs = http.client.HTTPMessage()
    if retry_after is not None:
        hdrs["Retry-After"] = str(retry_after)
    return urllib.error.HTTPError("https://example.invalid/x", code, "reason", hdrs, io.BytesIO(b""))


@pytest.fixture
def net(monkeypatch):
    """Script the answers of urlopen, one per call; record the calls and the pauses between them."""
    state = {"script": [], "calls": 0, "pauses": []}

    def fake(req, timeout=None):
        state["calls"] += 1
        item = state["script"].pop(0) if len(state["script"]) > 1 else state["script"][0]
        if isinstance(item, BaseException):
            raise item
        return item

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    monkeypatch.setattr(core, "_pause", state["pauses"].append)
    return state


def test_two_connection_failures_then_success_is_three_calls_with_backoff(net):
    net["script"] = [urllib.error.URLError("reset"), TimeoutError(), Reply(b'{"ok": 1}')]
    assert core.http("https://example.invalid/x") == {"ok": 1}
    assert net["calls"] == 3
    assert 1.0 <= net["pauses"][0] <= 1.5 and 3.0 <= net["pauses"][1] <= 3.5


def test_a_connection_that_dies_while_reading_is_retried(net):
    net["script"] = [Reply(read_error=ConnectionResetError()), Reply(read_error=http.client.IncompleteRead(b"x")),
                     Reply(b'{"ok": 2}')]
    assert core.http("https://example.invalid/x") == {"ok": 2} and net["calls"] == 3


def test_a_404_is_raised_at_once_for_callers_that_expect_it(net):
    net["script"] = [http_error(404)]
    with pytest.raises(urllib.error.HTTPError) as e:
        core.http("https://example.invalid/x")
    assert e.value.code == 404 and net["calls"] == 1 and net["pauses"] == []


def test_a_429_waits_as_long_as_the_server_asks(net):
    net["script"] = [http_error(429, retry_after=2), Reply(b"[1]")]
    assert core.http("https://example.invalid/x") == [1]
    assert net["pauses"] == [2.0]


def test_retry_after_is_capped(net):
    net["script"] = [http_error(503, retry_after=3600), Reply(b"{}")]
    core.http("https://example.invalid/x")
    assert net["pauses"] == [core.MAX_RETRY_AFTER]


def test_a_server_that_keeps_failing_becomes_a_sentence(net):
    net["script"] = [http_error(503)]
    with pytest.raises(Fail, match=r"example.invalid is having trouble \(HTTP 503\); try again in a minute"):
        core.http("https://example.invalid/x")
    assert net["calls"] == core.TRIES
    net["calls"] = 0
    with pytest.raises(Fail, match="having trouble"):
        core.http_text("https://example.invalid/x.sha1")
    assert net["calls"] == core.TRIES


def test_a_web_page_where_json_should_be_is_explained_and_not_retried(net):
    net["script"] = [Reply(b"<html>Please sign in to the Wi-Fi</html>")]
    with pytest.raises(Fail, match="did not send JSON"):
        core.http("https://example.invalid/x")
    assert net["calls"] == 1


def test_an_empty_reply_is_none(net):
    net["script"] = [Reply(b"")]
    assert core.http("https://example.invalid/x") is None


def test_a_certificate_that_does_not_verify_is_not_retried(net):
    net["script"] = [urllib.error.URLError(ssl.SSLCertVerificationError("bad cert"))]
    with pytest.raises(Fail, match="Network error"):
        core.http("https://example.invalid/x")
    assert net["calls"] == 1


def test_http_text_retries_and_strips(net):
    net["script"] = [urllib.error.URLError("down"), Reply(b"  abc123  \n")]
    assert core.http_text("https://example.invalid/x.sha1") == "abc123" and net["calls"] == 2


def test_a_post_sends_its_json(net, monkeypatch):
    seen = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: seen.append(req) or Reply(b"{}"))
    core.http("https://example.invalid/x", {"a": 1}, headers={"X-Test": "1"})
    assert seen[0].data == b'{"a": 1}' and seen[0].get_header("X-test") == "1"


# ---------- download ----------
def test_a_truncated_download_is_retried_and_then_complete(net, tmp_path):
    net["script"] = [Reply(b"12345", {"Content-Length": "10"}), Reply(b"1234567890", {"Content-Length": "10"})]
    dest = core.download("https://example.invalid/f.jar", tmp_path / "f.jar")
    assert dest.read_bytes() == b"1234567890" and net["calls"] == 2 and not list(tmp_path.glob("*.part"))


def test_a_download_that_stays_truncated_fails_and_leaves_nothing(net, tmp_path):
    net["script"] = [Reply(b"12345", {"Content-Length": "10"})]
    with pytest.raises(Fail, match="Download failed for f.jar"):
        core.download("https://example.invalid/f.jar", tmp_path / "f.jar")
    assert net["calls"] == core.TRIES and list(tmp_path.iterdir()) == []


def test_a_hash_mismatch_is_not_retried_and_leaves_no_part_file(net, tmp_path):
    net["script"] = [Reply(b"payload", {"Content-Length": "7"})]
    with pytest.raises(Fail, match="Checksum mismatch"):
        core.download("https://example.invalid/f.jar", tmp_path / "f.jar", sha1_expected="0" * 40)
    net["script"] = [Reply(b"payload", {"Content-Length": "7"})]
    with pytest.raises(Fail, match="Checksum mismatch"):
        core.download("https://example.invalid/f.jar", tmp_path / "f.jar", sha256_expected="0" * 64)
    assert net["calls"] == 2 and list(tmp_path.iterdir()) == []


def test_a_matching_hash_installs(net, tmp_path):
    body = b"payload"
    net["script"] = [Reply(body, {"Content-Length": "7"})]
    core.download("https://example.invalid/f.jar", tmp_path / "f.jar", sha256_expected=hashlib.sha256(body).hexdigest().upper())
    assert (tmp_path / "f.jar").read_bytes() == body and not list(tmp_path.glob("*.part"))


def test_a_download_that_is_not_found_fails_at_once(net, tmp_path):
    net["script"] = [http_error(404)]
    with pytest.raises(Fail, match="HTTP 404"):
        core.download("https://example.invalid/f.jar", tmp_path / "f.jar")
    assert net["calls"] == 1 and list(tmp_path.iterdir()) == []


def test_ctrl_c_during_a_download_removes_the_part_file(net, tmp_path):
    net["script"] = [KeyboardInterrupt()]
    (tmp_path / "f.jar.part").write_bytes(b"old")
    with pytest.raises(KeyboardInterrupt):
        core.download("https://example.invalid/f.jar", tmp_path / "f.jar")
    assert list(tmp_path.iterdir()) == []


# ---------- Java ----------
def test_the_java_download_is_checked_against_adoptiums_checksum(monkeypatch):
    seen = []
    listing = [{"binary": {"package": {"link": "https://github.com/x/jre.tar.gz", "checksum": "ab" * 32}}}]
    monkeypatch.setattr(provision, "http", lambda url: seen.append(url) or listing)
    assert provision.adoptium_jre(25, "mac", "aarch64") == ("https://github.com/x/jre.tar.gz", "ab" * 32)
    assert "/assets/latest/25/hotspot" in seen[0] and "image_type=jre" in seen[0] and "os=mac" in seen[0]
    monkeypatch.setattr(provision, "http", lambda url: [{"binary": {"package": {"link": "https://x/y"}}}])
    with pytest.raises(Fail, match="no Java 25 runtime"):
        provision.adoptium_jre(25, "mac", "aarch64")


def test_ensure_java_hands_the_checksum_to_download(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(provision, "installed_javas", lambda: {})
    monkeypatch.setattr(provision, "RUNTIME", tmp_path / "runtime")
    monkeypatch.setattr(provision, "adoptium_jre", lambda *a: ("https://x/jre.tar.gz", "cd" * 32))
    monkeypatch.setattr(provision, "download", lambda url, dest, **kw: calls.append((url, kw)) or (_ for _ in ()).throw(Fail("stop")))
    with pytest.raises(Fail, match="stop"):
        provision.ensure_java(25)
    assert calls == [("https://x/jre.tar.gz", {"sha256_expected": "cd" * 32})]


def test_a_missing_published_sha1_stops_the_installer_download(monkeypatch, tmp_path):
    monkeypatch.setattr(provision, "http_text", lambda url: "   ")
    with pytest.raises(Fail, match="no published checksum"):
        provision._maven_installer("https://x/y/installer.jar", tmp_path / "i.jar")
