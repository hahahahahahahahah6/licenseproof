"""Read license metadata and members from Python distributions (stdlib only)."""
from __future__ import annotations

import lzma
import os
import re
import tarfile
import zipfile
import zlib
from email.message import Message
from email.parser import Parser


class DistReadError(Exception):
    """The artifact could not be read."""


def parse_metadata(text: str) -> Message:
    return Parser().parsestr(text.lstrip("\ufeff"))


def _normalize(name: str) -> str:
    while name.startswith("./"):
        name = name[2:]
    return name


def _sdist_pkg_info_member(names: list[str]) -> str | None:
    candidates = [n for n in names if n == "PKG-INFO" or n.endswith("/PKG-INFO")]
    return min(candidates, key=lambda n: n.count("/")) if candidates else None


def read_wheel_detailed(path: str) -> tuple[Message, list[str], dict[str, int]]:
    if not os.path.isfile(path):
        raise DistReadError(f"wheel not found: {path}")
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
            names = [i.filename for i in infos]
            candidates = [n for n in names if re.fullmatch(r"[^/]+\.dist-info/METADATA", n)]
            if not candidates:
                raise DistReadError(f"no .dist-info/METADATA in wheel: {path}")
            if len(candidates) > 1:
                parts = os.path.basename(path).split("-")
                canonical = lambda s: re.sub(r"[-_.]+", "-", s).lower()
                expected = canonical("-".join(parts[:2])) if len(parts) >= 2 else ""
                matches = [n for n in candidates if canonical(n.split("/")[0][:-10]) == expected]
                if len(matches) != 1:
                    raise DistReadError(f"ambiguous .dist-info/METADATA in wheel: {path}")
                member = matches[0]
            else:
                member = candidates[0]
            text = zf.read(member).decode("utf-8", "replace")
            sizes = {i.filename: i.file_size for i in infos if not i.is_dir()}
    except (OSError, RuntimeError, zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, lzma.LZMAError, EOFError, NotImplementedError) as exc:
        raise DistReadError(f"cannot read wheel {path}: {exc}") from exc
    return parse_metadata(text), names, sizes


def read_wheel(path: str) -> tuple[Message, list[str]]:
    meta, names, _ = read_wheel_detailed(path)
    return meta, names


def read_sdist_detailed(path: str) -> tuple[Message, list[str], dict[str, int]]:
    if not os.path.isfile(path):
        raise DistReadError(f"sdist not found: {path}")
    if not path.lower().endswith((".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".tar", ".zip")):
        raise DistReadError(f"not a recognized sdist filename: {path}")
    try:
        if path.lower().endswith(".zip"):
            with zipfile.ZipFile(path) as archive:
                infos = archive.infolist()
                names = [_normalize(i.filename) for i in infos]
                member = _sdist_pkg_info_member([n for n, i in zip(names, infos) if not i.is_dir()])
                if member is None:
                    raise DistReadError(f"no PKG-INFO in sdist: {path}")
                info = next(i for n, i in zip(names, infos) if n == member and not i.is_dir())
                text = archive.read(info).decode("utf-8", "replace")
                sizes = {n: i.file_size for n, i in zip(names, infos) if not i.is_dir()}
        else:
            with tarfile.open(path, "r:*") as archive:
                infos = archive.getmembers()
                names = [_normalize(i.name) + ("/" if i.isdir() and not i.name.endswith("/") else "") for i in infos]
                member = _sdist_pkg_info_member([n for n, i in zip(names, infos) if i.isfile()])
                if member is None:
                    raise DistReadError(f"no PKG-INFO in sdist: {path}")
                info = next(i for n, i in zip(names, infos) if n == member and i.isfile())
                stream = archive.extractfile(info)
                if stream is None:
                    raise DistReadError(f"cannot read PKG-INFO in sdist: {path}")
                text = stream.read().decode("utf-8", "replace")
                sizes = {n: i.size for n, i in zip(names, infos) if i.isfile()}
    except (tarfile.TarError, zipfile.BadZipFile, zipfile.LargeZipFile, OSError, RuntimeError, EOFError, zlib.error, lzma.LZMAError) as exc:
        raise DistReadError(f"cannot read sdist {path}: {exc}") from exc
    return parse_metadata(text), names, sizes


def read_sdist(path: str) -> tuple[Message, list[str]]:
    meta, names, _ = read_sdist_detailed(path)
    return meta, names


def read_installed_detailed(name: str) -> tuple[Message, list[str], dict[str, int]]:
    import importlib.metadata as md
    try:
        dist = md.distribution(name)
        text = dist.read_text("METADATA")
        if text is None:
            text = dist.read_text("PKG-INFO")
        if text is None:
            raise DistReadError(f"installed distribution {name!r} has no METADATA/PKG-INFO")
        files = list(dist.files or [])
        names = [str(f).replace("\\", "/") for f in files]
        sizes = {}
        for file, normalized in zip(files, names):
            try:
                sizes[normalized] = os.path.getsize(dist.locate_file(file))
            except OSError:
                pass
    except md.PackageNotFoundError as exc:
        raise DistReadError(f"no installed distribution named {name!r}") from exc
    except (OSError, RuntimeError) as exc:
        raise DistReadError(f"cannot read installed distribution {name!r}: {exc}") from exc
    return parse_metadata(text), names, sizes


def read_installed(name: str) -> tuple[Message, list[str]]:
    meta, names, _ = read_installed_detailed(name)
    return meta, names


_EXCLUDED = set("py pyc pyo so dll dylib exe png jpg jpeg gif svg ico webp bak zip whl gz tar json toml yaml yml cfg ini sh js ts html css xml csv pdf bin dat o a class jar lock".split())
_LICENSE_NAME = re.compile(r"^(?:LICENSE|LICENCE|COPYING|COPYRIGHT|NOTICE|EULA|PATENTS|AGREEMENT)(?:[-_. ].+)?$", re.I)


def find_license_files(names: list[str]) -> list[str]:
    found = []
    seen = set()
    for name in names:
        if name.endswith("/") or name in seen:
            continue
        parts = name.replace("\\", "/").split("/")
        base = parts[-1]
        extension = base.rsplit(".", 1)[-1].lower() if "." in base else ""
        if extension in _EXCLUDED:
            continue
        if _LICENSE_NAME.fullmatch(base) or (len(parts) > 1 and parts[-2].lower() in ("licenses", "licences") and base):
            found.append(name)
            seen.add(name)
    return found
