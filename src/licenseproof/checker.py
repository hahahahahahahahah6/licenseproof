"""Evaluate license metadata and referenced license text."""
from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from email.message import Message

from .dist import find_license_files

LICENSE_OK = "LICENSE_OK"
LEGACY_LICENSE = "LEGACY_LICENSE"
MISSING_LICENSE = "MISSING_LICENSE"
LICENSE_FILE_MISSING = "LICENSE_FILE_MISSING"
INVALID_LICENSE_EXPRESSION = "INVALID_LICENSE_EXPRESSION"


@dataclass
class LicenseCheck:
    source: str
    license_expression: str | None = None
    license_text: str | None = None
    license_classifiers: list[str] = field(default_factory=list)
    license_file_refs: list[str] = field(default_factory=list)
    license_files_found: list[str] = field(default_factory=list)
    missing_refs: list[str] = field(default_factory=list)
    verdict: str = MISSING_LICENSE
    detail: str = ""
    empty_refs: list[str] = field(default_factory=list)


def _present(value: str | None) -> str | None:
    if value is None or value.strip().lower() in ("", "unknown", "none", "n/a", "na", "null"):
        return None
    return value.strip()


def _expression_valid(expression: str) -> bool:
    tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9.-]*|[()+]|\s+|.", expression)
    tokens = [t for t in tokens if not t.isspace()]
    index = 0

    def primary():
        nonlocal index
        if index >= len(tokens):
            return False, False
        token = tokens[index]
        if token == "(":
            index += 1
            if not or_expr() or index >= len(tokens) or tokens[index] != ")":
                return False, False
            index += 1
            return True, False
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", token) or token.upper() in ("AND", "OR", "WITH"):
            return False, False
        index += 1
        # '+' must be immediately adjacent to the ID in the original string.
        if index < len(tokens) and tokens[index] == "+":
            index += 1
        return True, True

    def with_expr():
        nonlocal index
        ok, is_id = primary()
        if not ok:
            return False
        if index < len(tokens) and tokens[index] == "WITH":
            if not is_id:
                return False
            index += 1
            if index >= len(tokens) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", tokens[index]) or tokens[index].upper() in ("AND", "OR", "WITH"):
                return False
            index += 1
        return True

    def and_expr():
        nonlocal index
        if not with_expr():
            return False
        while index < len(tokens) and tokens[index] == "AND":
            index += 1
            if not with_expr():
                return False
        return True

    def or_expr():
        nonlocal index
        if not and_expr():
            return False
        while index < len(tokens) and tokens[index] == "OR":
            index += 1
            if not and_expr():
                return False
        return True

    if re.search(r"\s\+", expression):
        return False
    return bool(tokens) and or_expr() and index == len(tokens)


def _matching_names(pattern: str, names: list[str], flavor: str) -> list[str]:
    raw = pattern.strip().replace("\\", "/")
    if not raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        return []
    while raw.startswith("./"):
        raw = raw[2:]
    parts = raw.split("/")
    if ".." in parts:
        return []
    pat = "/".join(p for p in parts if p != ".")
    if not pat:
        return []
    if flavor == "sdist":
        infos = [n for n in names if n == "PKG-INFO" or n.endswith("/PKG-INFO")]
        if infos:
            info = min(infos, key=lambda n: n.count("/"))
            roots = [info.rsplit("/", 1)[0] if "/" in info else ""]
        else:
            roots = [""] + list(dict.fromkeys(n.split("/", 1)[0] for n in names if "/" in n))
        candidates = [(root + "/" if root else "") + pat for root in roots]
    else:
        dirs = list(dict.fromkeys(n.split("/")[0] for n in names if re.fullmatch(r"[^/]+\.dist-info/METADATA", n)))
        if not dirs:
            dirs = ["*.dist-info"]
        candidates = [d + suffix + pat for d in dirs for suffix in ("/licenses/", "/")]
        if flavor == "installed":
            candidates.append("*.egg-info/" + pat)
    def matches(name, candidate, literal):
        n_parts, c_parts = name.split("/"), candidate.split("/")
        if flavor == "installed" and len(n_parts) > len(c_parts):
            n_parts = n_parts[-len(c_parts):]
        if len(n_parts) != len(c_parts):
            return False
        # Layout wildcards remain wildcards during the literal ref pass.
        prefix_len = len(c_parts) - len(pat.split("/"))
        return all((a == b if literal and i >= prefix_len else fnmatch.fnmatchcase(a, b)) for i, (a, b) in enumerate(zip(n_parts, c_parts)))
    members = [n for n in names if not n.endswith("/")]
    literal = [n for n in members if any(matches(n, c, True) for c in candidates)]
    return literal or [n for n in members if any(matches(n, c, False) for c in candidates)]


def _ref_matches(pattern: str, names: list[str], flavor: str) -> bool:
    return bool(_matching_names(pattern, names, flavor))


def check_dist(source: str, meta: Message, names: list[str], flavor: str = "wheel", *, sizes: dict[str, int] | None = None) -> LicenseCheck:
    check = LicenseCheck(source=source)
    expressions = [v for v in (_present(x) for x in (meta.get_all("License-Expression") or [])) if v]
    check.license_expression = expressions[0] if expressions else None
    check.license_text = next((v for v in (_present(x) for x in (meta.get_all("License") or [])) if v), None)
    for classifier in meta.get_all("Classifier") or []:
        normalized = re.sub(r"\s*::\s*", " :: ", classifier.strip()).lower()
        if normalized.startswith("license :: ") and normalized != "license :: do not upload":
            check.license_classifiers.append(classifier)
    check.license_file_refs = list(dict.fromkeys(r.strip() for r in (meta.get_all("License-File") or []) if r.strip()))
    check.license_files_found = [n for n in find_license_files(names) if sizes is None or sizes.get(n) != 0]
    for ref in check.license_file_refs:
        matches = _matching_names(ref, names, flavor)
        if not matches:
            check.missing_refs.append(ref)
        elif sizes is not None and all(sizes.get(n) == 0 for n in matches):
            check.empty_refs.append(ref)
    if len(expressions) > 1 or (expressions and not _expression_valid(expressions[0])):
        check.verdict = INVALID_LICENSE_EXPRESSION
        check.detail = "duplicate License-Expression headers" if len(expressions) > 1 else "invalid License-Expression syntax"
    elif check.missing_refs or check.empty_refs:
        check.verdict = LICENSE_FILE_MISSING
        parts = []
        if check.missing_refs:
            parts.append("License-File reference(s) not found in the distribution: " + ", ".join(repr(r) for r in check.missing_refs))
        if check.empty_refs:
            parts.append("License-File reference(s) resolve only to empty files: " + ", ".join(repr(r) for r in check.empty_refs))
        check.detail = "; ".join(parts)
    elif expressions and re.search(r"\b(?:LicenseRef|AdditionRef)-[A-Za-z0-9.-]+", expressions[0], re.I) and not check.license_file_refs:
        check.verdict = LICENSE_FILE_MISSING
        check.detail = "custom license reference has no License-File"
    elif expressions:
        check.verdict = LICENSE_OK
        check.detail = f"License-Expression: {expressions[0]}; " + (f"{len(check.license_file_refs)} License-File reference(s) present" if check.license_file_refs else "no License-File references")
        if check.license_text:
            check.detail += "; legacy License field is also present"
    elif check.license_text or check.license_classifiers or check.license_files_found:
        check.verdict = LEGACY_LICENSE
        parts = []
        if check.license_text:
            parts.append(f"License: {check.license_text!r} (free text, not SPDX)")
        if check.license_classifiers:
            parts.append("license classifier(s): " + ", ".join(check.license_classifiers))
        if check.license_files_found:
            parts.append("license text file(s) present but undeclared: " + ", ".join(check.license_files_found[:3]) + ("..." if len(check.license_files_found) > 3 else ""))
        parts.append("no License-Expression (PEP 639)")
        check.detail = "; ".join(parts)
    else:
        check.detail = "no License, License-Expression, or License-File metadata, and no license text files in the distribution"
    return check


def is_problem(check: LicenseCheck, require_spdx: bool = False) -> bool:
    return check.verdict in (MISSING_LICENSE, LICENSE_FILE_MISSING, INVALID_LICENSE_EXPRESSION) or (check.verdict == LEGACY_LICENSE and require_spdx)
