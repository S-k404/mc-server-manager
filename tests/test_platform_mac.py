"""Tests for macOS-specific optimizations: APFS CoW cloning, caffeinate sleep prevention,
memory pressure caching, CPU identification, and tmux binary detection."""
import shutil
import sys

import pytest

from mcctl import platform


def test_keep_awake_prefix_includes_idle_and_system_sleep(monkeypatch):
    monkeypatch.setattr(platform, "IS_MAC", True)
    monkeypatch.setattr(platform.shutil, "which", lambda cmd: "/usr/bin/caffeinate" if cmd == "caffeinate" else None)
    assert platform.keep_awake_prefix() == ["caffeinate", "-i", "-s"]

    # When caffeinate is missing
    monkeypatch.setattr(platform.shutil, "which", lambda cmd: None)
    assert platform.keep_awake_prefix() == []

    # When not on macOS
    monkeypatch.setattr(platform, "IS_MAC", False)
    assert platform.keep_awake_prefix() == []


def test_apfs_clone_file_and_tree(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "sub").mkdir()
    (src / "a.txt").write_text("file A")
    (src / "sub" / "b.txt").write_text("file B")
    (src / "ignored.tmp").write_text("ignore me")

    # Clone single file
    dst_file = tmp_path / "dst_a.txt"
    platform.clone_file(src / "a.txt", dst_file)
    assert dst_file.is_file()
    assert dst_file.read_text() == "file A"

    # Overwrite clone single file
    (src / "a.txt").write_text("file A modified")
    platform.clone_file(src / "a.txt", dst_file)
    assert dst_file.read_text() == "file A modified"

    # Clone into directory destination
    dest_sub = tmp_path / "dest_sub"
    dest_sub.mkdir()
    platform.clone_file(src / "a.txt", dest_sub)
    assert (dest_sub / "a.txt").is_file()
    assert (dest_sub / "a.txt").read_text() == "file A modified"

    # Fast clone tree without filter
    dst_dir = tmp_path / "dst_tree"
    platform.clone_tree(src, dst_dir)
    assert (dst_dir / "a.txt").is_file()
    assert (dst_dir / "sub" / "b.txt").read_text() == "file B"

    # Filtered clone tree
    dst_filtered = tmp_path / "dst_filtered"
    platform.clone_tree(src, dst_filtered, ignore=shutil.ignore_patterns("*.tmp"))
    assert (dst_filtered / "a.txt").is_file()
    assert not (dst_filtered / "ignored.tmp").exists()

    # Clone tree with dirs_exist_ok
    platform.clone_tree(src, dst_filtered, dirs_exist_ok=True)
    assert (dst_filtered / "ignored.tmp").is_file()


def test_clone_fallback_when_clonefile_fails(monkeypatch, tmp_path):
    src_file = tmp_path / "src.txt"
    src_file.write_text("hello")
    dst_file = tmp_path / "dst.txt"

    # Mock _clonefile_func returning -1 (error / fallback)
    monkeypatch.setattr(platform, "_clonefile_func", lambda s, d, flags: -1)
    platform.clone_file(src_file, dst_file)
    assert dst_file.is_file()
    assert dst_file.read_text() == "hello"


def test_memory_pressure_parsing_and_caching(monkeypatch):
    platform._ttl_cache.clear()
    calls = []

    def mock_mac_text(*cmd):
        calls.append(cmd)
        return "The system has 51539607552 bytes.\nSystem-wide memory free percentage: 68%\n"

    monkeypatch.setattr(platform, "IS_MAC", True)
    monkeypatch.setattr(platform, "_mac_text", mock_mac_text)

    assert platform.memory_pressure_free_percent() == 68
    # Second call should use TTL cache
    assert platform.memory_pressure_free_percent() == 68
    assert len(calls) == 1

    # When not on macOS
    platform._ttl_cache.clear()
    monkeypatch.setattr(platform, "IS_MAC", False)
    assert platform.memory_pressure_free_percent() is None


def test_cpu_name_caching(monkeypatch):
    platform._ttl_cache.clear()
    monkeypatch.setattr(platform, "IS_MAC", True)
    monkeypatch.setattr(platform, "_mac_text", lambda *cmd: "Apple M3 Max\n")

    assert platform.cpu_name() == "Apple M3 Max"
    # Cached call
    monkeypatch.setattr(platform, "_mac_text", lambda *cmd: "Different")
    assert platform.cpu_name() == "Apple M3 Max"


@pytest.mark.skipif(sys.platform == "win32", reason="tmux is not used on Windows; the paths it checks are POSIX paths")
def test_tmux_path_discovery(monkeypatch, tmp_path):
    monkeypatch.setattr(platform, "IS_WIN", False)                  # Windows looks no further than PATH
    # If shutil.which finds it, returns it
    monkeypatch.setattr(platform.shutil, "which", lambda cmd: "/custom/bin/tmux")
    assert platform.tmux_path() == "/custom/bin/tmux"

    # If which doesn't find it on macOS, checks standard locations
    monkeypatch.setattr(platform.shutil, "which", lambda cmd: None)
    monkeypatch.setattr(platform, "IS_MAC", True)

    fake_brew = tmp_path / "tmux"
    fake_brew.write_text("binary")
    monkeypatch.setattr(platform.Path, "is_file", lambda self: str(self) == "/usr/local/bin/tmux")
    assert platform.tmux_path() == "/usr/local/bin/tmux"
