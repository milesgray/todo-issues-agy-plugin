"""
Safe local file-link parser and IDE opener shared by Gravitron Hub and plugins.
Supports file:// URIs and absolute paths with optional #L<line> anchors.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional, Tuple
from urllib.parse import unquote, urlparse

from .models import OpenFileResponse


def parse_file_target(
    raw_path: str,
    explicit_line: Optional[int] = None,
) -> Tuple[Path, Optional[int]]:
    """
    Normalize a file:// URI or absolute local path and extract an optional #L<line> anchor.

    Raises:
        ValueError: If the path is empty or not absolute.
        FileNotFoundError: If the resolved target does not exist on disk.
    """
    raw = (raw_path or "").strip()
    if not raw:
        raise ValueError("File path is required")

    line = explicit_line
    fragment = ""
    if raw.startswith("file://"):
        parsed = urlparse(raw)
        fragment = parsed.fragment
        local_str = unquote(parsed.path)
    else:
        if "#" in raw:
            local_str, fragment = raw.split("#", 1)
        else:
            local_str = raw

    if line is None and fragment:
        match = re.match(r"^L(\d+)", fragment, re.IGNORECASE)
        if match:
            line = int(match.group(1))

    target = Path(local_str)
    if not target.is_absolute():
        raise ValueError("File path must be absolute")
    if not target.exists():
        raise FileNotFoundError(f"File not found: {target}")
    return target, line


def open_file_in_ide(
    raw_path: str,
    explicit_line: Optional[int] = None,
) -> OpenFileResponse:
    """
    Launch Antigravity IDE (`agy`), VS Code (`code`), or `xdg-open` for a local file.

    Raises:
        ValueError: Invalid/relative path.
        FileNotFoundError: Target file does not exist.
        RuntimeError: No supported editor binary was found on PATH.
    """
    target, line = parse_file_target(raw_path, explicit_line)
    target_arg = f"{target}:{line}" if line and target.is_file() else str(target)

    for editor, build_cmd in (
        ("agy", lambda exe: [exe, "--goto", target_arg] if line and target.is_file() else [exe, str(target)]),
        ("code", lambda exe: [exe, "--goto", target_arg] if line and target.is_file() else [exe, str(target)]),
        ("xdg-open", lambda exe: [exe, str(target)]),
    ):
        exe = shutil.which(editor)
        if exe:
            subprocess.Popen(
                build_cmd(exe),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return OpenFileResponse(
                ok=True,
                editor=editor,
                path=str(target),
                message=f"Opened in {editor}",
            )

    raise RuntimeError("No supported IDE or opener found (agy, code, xdg-open)")
