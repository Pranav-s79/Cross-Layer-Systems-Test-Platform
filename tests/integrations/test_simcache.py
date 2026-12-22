"""``rv32i/simcache.py``: location rules, round trip, and that cache problems never raise."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from crosslayer.integrations.rv32i import simcache


@pytest.fixture
def cache(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv(simcache.ENV, str(tmp_path / "cache"))
    return tmp_path / "cache" / "rv32i-sim"


@pytest.mark.parametrize("value", ["", "0", "off", "OFF", " none ", "false"])
def test_env_values_that_disable_the_cache(monkeypatch, value):
    monkeypatch.setenv(simcache.ENV, value)
    assert simcache.cache_dir() is None


def test_env_directory_gets_a_subdirectory(cache):
    assert simcache.cache_dir() == cache


def test_default_location_uses_xdg_then_home(monkeypatch, tmp_path):
    monkeypatch.delenv(simcache.ENV, raising=False)
    monkeypatch.setattr(simcache, "os", SimpleNamespace(environ=os.environ, name="posix"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    assert simcache.cache_dir() == tmp_path / "xdg" / "crosslayer" / "rv32i-sim"
    monkeypatch.delenv("XDG_CACHE_HOME")
    monkeypatch.setattr(simcache.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    assert simcache.cache_dir() == tmp_path / "home" / ".cache" / "crosslayer" / "rv32i-sim"


def test_windows_location_uses_localappdata(monkeypatch, tmp_path):
    monkeypatch.delenv(simcache.ENV, raising=False)
    monkeypatch.setattr(simcache, "os", SimpleNamespace(environ=os.environ, name="nt"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    assert simcache.cache_dir() == tmp_path / "local" / "crosslayer" / "rv32i-sim"


def test_missing_tool_is_part_of_the_key(tmp_path):
    files = [("tb.v", "module tb; endmodule")]
    tool = tmp_path / "iverilog"
    tool.write_text("x")
    assert simcache.compile_key([None], [], files) == simcache.compile_key([None], [], files)
    assert simcache.compile_key([None], [], files) != simcache.compile_key([str(tool)], [], files)


def test_store_then_fetch_round_trips_without_leftovers(cache, tmp_path):
    image = tmp_path / "sim.vvp"
    image.write_bytes(b"compiled image")
    simcache.store("k1", image)
    target = tmp_path / "out" / "sim.vvp"
    target.parent.mkdir()
    assert simcache.fetch("k1", target) is True
    assert target.read_bytes() == b"compiled image"
    assert [p.name for p in cache.iterdir()] == ["k1.vvp"]  # no .tmp files


def test_fetch_miss_returns_false(cache, tmp_path):
    assert simcache.fetch("absent", tmp_path / "sim.vvp") is False
    assert not (tmp_path / "sim.vvp").exists()


def test_unreadable_cache_entry_is_a_miss(cache, tmp_path):
    (cache / "k2.vvp").mkdir(parents=True)  # a directory where the image should be
    assert simcache.fetch("k2", tmp_path / "sim.vvp") is False


def test_fetch_into_unwritable_target_is_a_miss(cache, tmp_path):
    image = tmp_path / "sim.vvp"
    image.write_bytes(b"x")
    simcache.store("k3", image)
    assert simcache.fetch("k3", tmp_path / "no-such-dir" / "sim.vvp") is False


def test_store_ignores_a_missing_image(cache, tmp_path):
    simcache.store("k4", tmp_path / "missing.vvp")
    assert not (cache / "k4.vvp").exists()
    assert not list(cache.glob("*.tmp"))


def test_store_ignores_an_unusable_cache_root(tmp_path, monkeypatch):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a directory")
    monkeypatch.setenv(simcache.ENV, str(blocker))
    image = tmp_path / "sim.vvp"
    image.write_bytes(b"x")
    simcache.store("k5", image)  # mkdir fails with an OSError; must not raise
    assert simcache.fetch("k5", tmp_path / "out.vvp") is False


def test_store_overwrites_an_existing_entry(cache, tmp_path):
    image = tmp_path / "sim.vvp"
    image.write_bytes(b"old")
    simcache.store("k6", image)
    image.write_bytes(b"new")
    simcache.store("k6", image)
    simcache.fetch("k6", tmp_path / "out.vvp")
    assert (tmp_path / "out.vvp").read_bytes() == b"new"
