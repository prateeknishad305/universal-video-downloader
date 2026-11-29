"""Split a finished download into parts that fit into an upload limit.

Telegram's own Bot API refuses files above 50 MB.  A bigger download is cut
into raw byte ranges of the original file, so joining the parts again restores
it bit for bit - no re-encode, no quality loss.  Every part carries its
number in the name, which keeps the order intact on every platform.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

DEFAULT_PART_LIMIT_BYTES = 49 * 1024 * 1024
COPY_BUFFER = 1024 * 1024


def plan_parts(size: int, limit_bytes: int) -> List[Tuple[int, int, int]]:
    """Return ``(index, offset, length)`` for every part of *size* bytes."""
    if limit_bytes <= 0:
        raise ValueError("the part limit has to be positive")
    if size <= 0:
        return []
    parts: List[Tuple[int, int, int]] = []
    offset = 0
    index = 1
    while offset < size:
        length = min(limit_bytes, size - offset)
        parts.append((index, offset, length))
        offset += length
        index += 1
    return parts


def part_name(file_name: str, index: int, total: int) -> str:
    """Name of part *index* of *total*, padded so the order stays readable."""
    width = max(2, len(str(total)))
    return f"{file_name}.part{index:0{width}d}"


def part_names(file_name: str, total: int) -> List[str]:
    """Names of all parts of *file_name*."""
    return [part_name(file_name, index, total) for index in range(1, total + 1)]


def split_file(
    path: Path,
    limit_bytes: int = DEFAULT_PART_LIMIT_BYTES,
    out_dir: Optional[Path] = None,
) -> List[Path]:
    """Cut *path* into parts and return them in order.

    The parts are written next to the original file, or into *out_dir* when
    one is given.
    """
    path = Path(path)
    size = path.stat().st_size
    plan = plan_parts(size, limit_bytes)
    if not plan:
        return []

    target_dir = Path(out_dir) if out_dir else path.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    names = part_names(path.name, len(plan))

    written: List[Path] = []
    with path.open("rb") as source:
        for (index, offset, length), name in zip(plan, names):
            part_path = target_dir / name
            source.seek(offset)
            remaining = length
            with part_path.open("wb") as target:
                while remaining > 0:
                    chunk = source.read(min(COPY_BUFFER, remaining))
                    if not chunk:
                        break
                    target.write(chunk)
                    remaining -= len(chunk)
            written.append(part_path)
    return written


def merge_command(file_name: str, parts: Sequence[str]) -> str:
    """The one line that joins the parts back into the original file."""
    names = list(parts)
    if not names:
        return ""
    quoted = " ".join(f'"{name}"' for name in names)
    return f'cat {quoted} > "{file_name}"'


def build_merge_script(file_name: str, parts: Sequence[str]) -> str:
    """A small shell script that joins the parts on the receiving side."""
    names = list(parts)
    if not names:
        return ""
    lines = [
        "#!/bin/sh",
        "set -e",
        f'target="{file_name}"',
        "cat \\",
    ]
    for index, name in enumerate(names):
        if index == len(names) - 1:
            lines.append(f'  "{name}" > "$target"')
        else:
            lines.append(f'  "{name}" \\')
    lines.append('echo "merged: $target"')
    return "\n".join(lines) + "\n"


def cleanup_parts(parts: Sequence[Path]) -> None:
    """Remove the parts that were created for an upload."""
    for part in parts:
        try:
            os.unlink(part)
        except OSError:
            continue
