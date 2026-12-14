"""Files the tool puts on the NAC, kept in payload/ at their NAC paths.

payload/Data/mnt-wt/custom/start.sh is /Data/mnt-wt/custom/start.sh on
the NAC. The versioned inputs under nac/ are copied unchanged by the tool
(copy()). Scripts and configuration must keep LF line
endings (.gitattributes enforces it; tests check it).

copy() sends a file to <path>.tmp, over SSH when the manager has a working
SSH channel, else through the shell commands run on (the UART console
or the SSH shell) in printf chunks that fit the console's line limit; then
checks its SHA-256 on the NAC and moves it into place. A different file
already at the path is kept as <path>.bak.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nac_manager.bundle import payload_root
from nac_manager.shell.quoting import shell_quote

# BusyBox's line editor on the serial console takes at most 1024 bytes per
# line (longer ones are cut off and leave the shell waiting for the rest).
CHUNK = 500


class CopyError(RuntimeError):
    pass


def local_path(nac_path: str) -> Path:
    return payload_root() / nac_path.lstrip("/")


def read(nac_path: str) -> bytes:
    """The repo copy of the NAC file *nac_path*."""
    return local_path(nac_path).read_bytes()


def all_files() -> list[str]:
    """NAC paths of every file in payload/."""
    root = payload_root()
    return sorted("/" + p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def lines_of(data: bytes) -> list[str]:
    text = data.decode()
    if "\r" in text:
        raise CopyError("file has CR (Windows) line endings; it must be LF only")
    if not text.endswith("\n"):
        raise CopyError("file must end with a newline")
    return text[:-1].split("\n")


def chunk_commands(path: str, data: bytes) -> list[str]:
    """Commands that write *data* to *path* with printf, in chunks of about
    CHUNK bytes (the first one truncates the file)."""
    target = shell_quote(path)
    chunks: list[list[str]] = [[]]
    for quoted in (shell_quote(line) for line in lines_of(data)):
        if chunks[-1] and sum(len(q) + 1 for q in chunks[-1]) + len(quoted) > CHUNK:
            chunks.append([])
        chunks[-1].append(quoted)
    return [f"printf '%s\\n' {' '.join(c)} {'>' if i == 0 else '>>'} {target}" for i, c in enumerate(chunks)]


def finish_command(path: str, data: bytes, mode: str, backup: bool = True) -> str:
    """Check <path>.tmp against *data*'s SHA-256 and move it into place.
    Prints COPY=same|written (+ COPY_BACKUP=<path>.bak), or COPY_BAD.
    With *backup*, a different file already there is kept as <path>.bak
    (for files edited by hand; built programs don't need it, git has them)."""
    sha = hashlib.sha256(data).hexdigest()
    keep = '{ [ ! -f "$F" ] || { cp "$F" "$F.bak" && echo "COPY_BACKUP=$F.bak"; }; }; ' if backup else ""
    return (f"F={shell_quote(path)}; H={sha}; "
            'if [ "$(sha256sum < "$F.tmp" | cut -c1-64)" != $H ]; then rm -f "$F.tmp"; echo COPY_BAD; '
            'elif [ -f "$F" ] && [ "$(sha256sum < "$F" | cut -c1-64)" = $H ]; then rm -f "$F.tmp"; '
            f'chmod {mode} "$F"; echo COPY=same; '
            f"else {keep}"
            f'chmod {mode} "$F.tmp" && mv "$F.tmp" "$F" && echo COPY=written; fi')


@dataclass
class CopyResult:
    path: str
    route: str  # "ssh" or "shell"
    changed: bool
    backup: str = ""


def is_binary(nac_path: str) -> bool:
    """Built files are binary: the programs (custom/bin/ and dropbearmulti) and the NAC
    settings page (one line of minified script, no newline at the end); everything else in
    payload/ is LF text."""
    return ("/custom/bin/" in nac_path or nac_path == "/tmp/ssh/dropbearmulti"
            or nac_path.endswith("/custom/share/appserver/nac-page.js"))


def copy(runner: Any, path: str, data: bytes, mode: str = "644", uploader: Any = None,
         binary: bool = False, *, on_uploaded: Callable[[], None] | None = None) -> CopyResult:
    """Put *data* at *path* on the NAC (see the module docstring).

    Text files can go over SSH or through the shell. A *binary* file (a built
    program) needs SSH: the shell route carries text lines only, and a few
    hundred KB through the console would take minutes anyway."""
    if not binary:
        lines_of(data)  # LF only, ends with a newline
    tmp = path + ".tmp"
    route = "shell"
    if uploader is not None and getattr(uploader, "upload", None) and uploader.upload(tmp, data):
        route = "ssh"
    elif binary:
        raise CopyError(f"{path}: a program can only be copied over SSH, and SSH isn't available "
                        "(Tasks > Enable SSH access)")
    else:
        for cmd in chunk_commands(tmp, data):
            r = runner.run(cmd, timeout=20.0)
            if not r.success:
                raise CopyError(f"writing {tmp} failed: {r.stdout}")
    if on_uploaded is not None:
        on_uploaded()
    r = runner.run(finish_command(path, data, mode, backup=not binary), timeout=20.0)
    if "COPY=" not in r.stdout:
        raise CopyError(f"{path}: copy didn't arrive intact ({r.stdout.strip() or 'no answer'})")
    backup = next((line.split("=", 1)[1] for line in r.stdout.splitlines()
                   if line.startswith("COPY_BACKUP=")), "")
    return CopyResult(path, route, "COPY=written" in r.stdout, backup)
