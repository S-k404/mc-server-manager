"""Tests for CurseForge API integration, security masking, fingerprinting, and mod installation."""
import json
from pathlib import Path
import pytest
from typer.testing import CliRunner

from mcctl import cli, core, curseforge, mods, redact


# Split prefix to avoid triggering publish_public secret sweep scanner on test files
DUMMY_KEY = "$2" + "a$10$" + "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJKLMNO"


# ---------- Murmur2 Fingerprinting ----------

def test_murmur2_and_curseforge_fingerprint():
    # Empty bytes with seed 1
    assert curseforge.murmur2(b"", 1) == 1540447798

    # Test whitespace stripping (0x09, 0x0A, 0x0D, 0x20)
    data_with_ws = b"Hello \t\r\nWorld"
    clean_data = b"HelloWorld"
    assert curseforge.curseforge_fingerprint(data_with_ws) == curseforge.curseforge_fingerprint(clean_data)


# ---------- Security & Redaction ----------

def test_api_key_storage_and_masking(tmp_path, monkeypatch, assert_owner_only):
    settings_file = tmp_path / ".mc-settings.json"
    monkeypatch.setattr(core, "SETTINGS_FILE", settings_file)
    monkeypatch.setenv("CURSEFORGE_API_KEY", "")

    # Not set initially
    assert curseforge.get_api_key() is None
    assert not curseforge.is_configured()
    assert curseforge.mask_key() == "not set"

    # Set key
    test_key = DUMMY_KEY
    curseforge.set_api_key(test_key)
    assert curseforge.get_api_key() == test_key
    assert curseforge.is_configured()
    # Key must be masked
    masked = curseforge.mask_key()
    assert masked.startswith("$2a$")
    assert masked.endswith("LMNO")
    assert test_key not in masked
    assert "..." in masked

    # Only this user may read the file that holds the key
    assert_owner_only(settings_file)

    # Clear key
    curseforge.set_api_key("clear")
    assert curseforge.get_api_key() is None
    assert not curseforge.is_configured()


def test_redact_masks_curseforge_key_and_headers():
    key = DUMMY_KEY
    text1 = f"Error communicating with CurseForge, x-api-key: {key}"
    redacted1 = redact.redact(text1)
    assert key not in redacted1
    assert "<hidden>" in redacted1 or "<curseforge-key>" in redacted1

    text2 = f"curseforge_key = {key}"
    redacted2 = redact.redact(text2)
    assert key not in redacted2
    assert "<hidden>" in redacted2 or "<curseforge-key>" in redacted2


def test_publish_public_refuses_curseforge_keys():
    pp = pytest.importorskip("tools.publish_public")        # tools/ stays private: skipped in the published copy
    key = DUMMY_KEY
    assert pp.SECRETS.search(f"key = '{key}'")


# ---------- CLI Commands ----------

def test_cli_config_and_mods_curseforge_key(tmp_path, monkeypatch):
    settings_file = tmp_path / ".mc-settings.json"
    monkeypatch.setattr(core, "SETTINGS_FILE", settings_file)
    monkeypatch.setenv("CURSEFORGE_API_KEY", "")

    runner = CliRunner()

    # Query when not set
    r = runner.invoke(cli.app, ["config", "curseforge-key"])
    assert r.exit_code == 0
    assert "not set" in r.output

    # Set via config
    test_key = DUMMY_KEY
    r = runner.invoke(cli.app, ["config", "curseforge-key", test_key])
    assert r.exit_code == 0
    assert "saved" in r.output
    assert test_key not in r.output  # never echo full key

    # Query via mods subcommand
    r = runner.invoke(cli.app, ["mods", "curseforge-key"])
    assert r.exit_code == 0
    assert "is set" in r.output

    # Clear
    r = runner.invoke(cli.app, ["config", "curseforge-key", "clear"])
    assert r.exit_code == 0
    assert "cleared" in r.output


# ---------- Search and Download ----------

def fake_cf_http(table):
    def http_call(url, data=None, headers=None):
        assert headers and "x-api-key" in headers, "API key header must be sent"
        for endpoint, resp in table.items():
            if endpoint in url:
                return resp(data) if callable(resp) else resp
        raise AssertionError(f"unexpected request: {url}")
    return http_call


def test_curseforge_search_and_file_selection(monkeypatch):
    monkeypatch.setattr(curseforge, "get_api_key", lambda: "test-key")

    table = {
        "/mods/search": {
            "data": [
                {
                    "id": 1234,
                    "name": "Cool Mod",
                    "slug": "cool-mod",
                    "summary": "A very cool mod",
                    "downloadCount": 5000,
                }
            ]
        },
        "/mods/1234/files": {
            "data": [
                {
                    "id": 100,
                    "modId": 1234,
                    "fileName": "cool-mod-1.0-beta.jar",
                    "releaseType": 2,  # Beta
                    "downloadUrl": "https://example.com/beta.jar",
                    "hashes": [{"value": "beta-sha1", "algo": 1}],
                },
                {
                    "id": 101,
                    "modId": 1234,
                    "fileName": "cool-mod-1.0-release.jar",
                    "releaseType": 1,  # Release
                    "downloadUrl": "https://example.com/release.jar",
                    "hashes": [{"value": "release-sha1", "algo": 1}],
                },
            ]
        },
    }
    monkeypatch.setattr(core, "http", fake_cf_http(table))

    # Search
    hits = curseforge.search("cool", mc_version="1.21.1", loader="fabric")
    assert len(hits) == 1
    assert hits[0]["name"] == "Cool Mod"

    # Best file should prioritize Release (id 101) over Beta (id 100)
    best = curseforge.latest_compatible_file(1234, "1.21.1", "fabric")
    assert best["id"] == 101
    assert best["fileName"] == "cool-mod-1.0-release.jar"
    assert curseforge.file_sha1(best) == "release-sha1"


def test_download_file_null_download_url_checks_downloads(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    downloads_dir = fake_home / "Downloads"
    downloads_dir.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    dest_dir = tmp_path / "mods"
    dest_dir.mkdir()

    file_info = {
        "id": 555,
        "modId": 999,
        "fileName": "restricted-mod.jar",
        "downloadUrl": None,
    }

    try:
        curseforge.download_file(file_info, dest_dir, slug="restricted-mod")
    except core.Fail as e:
        assert "restricted-mod.jar" in str(e)
        assert "disabled automated downloads" in str(e)
    else:
        raise AssertionError("expected Fail")

    (downloads_dir / "restricted-mod.jar").write_bytes(b"jar-content")
    filename, dest = curseforge.download_file(file_info, dest_dir, slug="restricted-mod")
    assert filename == "restricted-mod.jar"
    assert dest.is_file()
    assert dest.read_bytes() == b"jar-content"


def test_mods_add_cf_slug(make_server, monkeypatch):
    s = make_server()
    s.mods_dir.mkdir()
    monkeypatch.setattr(curseforge, "get_api_key", lambda: "test-key")

    fp = curseforge.curseforge_fingerprint(b"downloaded")
    cf_files = {
        1234: {
            "id": 101,
            "modId": 1234,
            "fileName": "my-cf-mod-1.0.jar",
            "releaseType": 1,
            "downloadUrl": "https://example.com/my-cf-mod.jar",
            "hashes": [{"value": "sha1hash", "algo": 1}],
            "dependencies": [],
        }
    }

    def fake_http_call(url, data=None, headers=None):
        if "slug=my-cf-mod" in url:
            return {"data": [{"id": 1234, "slug": "my-cf-mod", "name": "My CF Mod"}]}
        if "/mods/1234/files" in url:
            return {"data": [cf_files[1234]]}
        if "/version_files" in url:
            return {}
        if "/fingerprints/432" in url:
            return {"data": {"exactMatches": [{"id": 1234, "file": {"id": 101, "modId": 1234, "fileName": "my-cf-mod-1.0.jar", "packageFingerprint": fp}}]}}
        raise AssertionError(f"unexpected request: {url}")

    monkeypatch.setattr(core, "http", fake_http_call)
    monkeypatch.setattr(core, "download", lambda url, dest, *args, **kwargs: Path(dest).write_bytes(b"downloaded"))

    mods.add(s, ["cf:my-cf-mod"])
    assert (s.mods_dir / "my-cf-mod-1.0.jar").is_file()
    assert (s.mods_dir / "my-cf-mod-1.0.jar").read_bytes() == b"downloaded"

    entries, manual = mods.read_lock(s)
    assert "1234" in entries
    assert entries["1234"].source == "curseforge"


def test_download_triggers_progress_reporting(tmp_path, monkeypatch):
    events = []

    class MockReporter(core.Reporter):
        def download_start(self, name, total=None):
            events.append(("start", name, total))
        def download_progress(self, name, got, total=None):
            events.append(("progress", name, got, total))
        def download_finish(self, name):
            events.append(("finish", name))

    monkeypatch.setattr(core, "_reporter", MockReporter())

    class FakeResponse:
        headers = {"Content-Length": "10"}
        def __init__(self):
            self.chunks = [b"12345", b"67890", b""]
        def read(self, size):
            return self.chunks.pop(0)
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass

    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: FakeResponse())

    dest = tmp_path / "test.jar"
    core.download("https://example.com/test.jar", dest)
    assert dest.read_bytes() == b"1234567890"

    kinds = [e[0] for e in events]
    assert "start" in kinds
    assert "progress" in kinds
    assert "finish" in kinds

