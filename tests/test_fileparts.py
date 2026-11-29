"""Tests for the file splitting that backs the Telegram chunked upload."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import fileparts  # noqa: E402


def test_the_plan_covers_the_whole_file():
    plan = fileparts.plan_parts(2500, 1000)

    assert plan == [(1, 0, 1000), (2, 1000, 1000), (3, 2000, 500)]
    assert sum(length for _, _, length in plan) == 2500


def test_a_file_below_the_limit_stays_one_part():
    assert fileparts.plan_parts(10, 1000) == [(1, 0, 10)]
    assert fileparts.plan_parts(0, 1000) == []


def test_a_limit_of_zero_is_refused():
    with pytest.raises(ValueError):
        fileparts.plan_parts(10, 0)


def test_the_part_names_keep_the_order():
    names = fileparts.part_names("episode.mkv", 12)

    assert names[0] == "episode.mkv.part01"
    assert names[-1] == "episode.mkv.part12"
    assert names == sorted(names)


def test_splitting_and_joining_restores_the_file(tmp_path):
    source = tmp_path / "episode.mkv"
    payload = bytes(range(256)) * 40
    source.write_bytes(payload)

    parts = fileparts.split_file(source, limit_bytes=1024)

    assert len(parts) == 10
    assert all(part.stat().st_size <= 1024 for part in parts)
    assert b"".join(part.read_bytes() for part in parts) == payload


def test_the_parts_live_in_the_given_directory(tmp_path):
    source = tmp_path / "episode.mkv"
    source.write_bytes(b"0123456789")
    out_dir = tmp_path / "parts"

    parts = fileparts.split_file(source, limit_bytes=4, out_dir=out_dir)

    assert all(part.parent == out_dir for part in parts)


def test_the_merge_command_joins_the_parts():
    command = fileparts.merge_command(
        "episode.mkv", ["episode.mkv.part01", "episode.mkv.part02"]
    )

    assert command == 'cat "episode.mkv.part01" "episode.mkv.part02" > "episode.mkv"'


def test_the_merge_script_is_a_runnable_shell_script():
    script = fileparts.build_merge_script(
        "episode.mkv", ["episode.mkv.part01", "episode.mkv.part02"]
    )

    assert script.startswith("#!/bin/sh")
    assert 'target="episode.mkv"' in script
    assert '"episode.mkv.part01" \\' in script
    assert '"episode.mkv.part02" > "$target"' in script


def test_the_merge_script_restores_the_file(tmp_path):
    source = tmp_path / "episode.mkv"
    source.write_bytes(b"0123456789")
    parts = fileparts.split_file(source, limit_bytes=4)
    source.unlink()

    script = fileparts.build_merge_script("episode.mkv", [part.name for part in parts])
    script_path = tmp_path / "merge.sh"
    script_path.write_text(script, encoding="utf-8")

    result = subprocess.run(
        ["sh", str(script_path)], cwd=str(tmp_path), capture_output=True, text=True, timeout=60
    )

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "episode.mkv").read_bytes() == b"0123456789"


def test_cleanup_removes_the_parts(tmp_path):
    part = tmp_path / "episode.mkv.part01"
    part.write_bytes(b"x")

    fileparts.cleanup_parts([part])

    assert not part.exists()
