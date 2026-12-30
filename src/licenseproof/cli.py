"""licenseproof CLI."""
from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from .checker import LicenseCheck, check_dist, is_problem
from .dist import DistReadError, read_installed_detailed, read_sdist_detailed, read_wheel_detailed


class _SourceAction(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        sources = getattr(namespace, "sources", None)
        if sources is None:
            sources = []
            namespace.sources = sources
        sources.append((self.dest, values))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="licenseproof", description="Check that a Python artifact carries usable license information.")
    p.add_argument("--version", action="version", version="licenseproof " + __version__)
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check", help="check wheels, sdists, or installed packages in argument order")
    for option, metavar, help_text in (("wheel", "FILE", "wheel file"), ("sdist", "FILE", "sdist file"), ("package", "NAME", "installed distribution")):
        c.add_argument("--" + option, metavar=metavar, action=_SourceAction, help=help_text + " to check (repeatable; checked in argument order)")
    c.add_argument("--require-spdx", action="store_true", help="treat legacy (non-SPDX) license info as a failure")
    c.add_argument("--format", choices=["text", "json"], default="text", help="output format (default text)")
    return p


def check_to_dict(check: LicenseCheck) -> dict:
    return {key: getattr(check, key) for key in ("source", "license_expression", "license_text", "license_classifiers", "license_file_refs", "license_files_found", "missing_refs", "empty_refs", "verdict", "detail")}


def format_text(check: LicenseCheck, require_spdx: bool) -> str:
    lines = [f"source:  {check.source}", f"verdict: {check.verdict}", f"detail:  {check.detail}", ""]
    lines.append("1 problem" if is_problem(check, require_spdx) else "clean")
    if check.verdict == "LEGACY_LICENSE" and not require_spdx:
        lines[-1] += " (legacy license info is a warning; use --require-spdx to fail)"
    return "\n".join(lines)


def cmd_check(args: argparse.Namespace) -> int:
    checks = []
    errors = False
    readers = {"wheel": read_wheel_detailed, "sdist": read_sdist_detailed, "package": read_installed_detailed}
    for flavor, value in args.sources:
        try:
            meta, names, sizes = readers[flavor](value)
            checks.append(check_dist("installed:" + value if flavor == "package" else value, meta, names, "installed" if flavor == "package" else flavor, sizes=sizes))
        except DistReadError as exc:
            print(f"licenseproof: error: {exc}", file=sys.stderr)
            errors = True
    problems = sum(is_problem(c, args.require_spdx) for c in checks)
    if checks:
        if args.format == "json":
            rows = [check_to_dict(c) for c in checks]
            print(json.dumps(rows[0] if len(args.sources) == 1 else rows, indent=2))
        elif len(args.sources) == 1:
            print(format_text(checks[0], args.require_spdx))
        else:
            blocks = ["\n".join(format_text(c, args.require_spdx).splitlines()[:3]) for c in checks]
            count = len(checks)
            blocks.append(f"{problems} problem(s) in {count} artifact(s)" if problems else f"clean ({count} artifacts)")
            print("\n\n".join(blocks))
    return 2 if errors else (1 if problems else 0)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "check":
        if not getattr(args, "sources", None):
            parser.error("check requires at least one --wheel, --sdist, or --package")
        try:
            result = cmd_check(args)
            sys.stdout.flush()
            return result
        except BrokenPipeError:
            # Prevent a second error during interpreter shutdown.
            try:
                sys.stdout = open(__import__("os").devnull, "w")
            except OSError:
                pass
            return 2
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
