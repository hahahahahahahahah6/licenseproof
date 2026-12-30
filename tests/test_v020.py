"""Regression coverage for 0.2.0 artifact handling."""
import io
import json
import re
import tarfile
import zipfile
from pathlib import Path

import pytest

from licenseproof import __version__
from licenseproof.checker import check_dist, is_problem
from licenseproof.cli import main
from licenseproof.dist import DistReadError, find_license_files, parse_metadata, read_sdist_detailed, read_wheel_detailed


def meta(*headers):
    return parse_metadata("Metadata-Version: 2.4\n" + "\n".join(headers) + "\n")


@pytest.mark.parametrize("value", ["", "UNKNOWN", "None", "N/A", "NA", "null", " nOnE "])
@pytest.mark.parametrize("field", ["License", "License-Expression"])
def test_placeholders(field, value):
    assert check_dist("x", meta(field + ": " + value), []).verdict == "MISSING_LICENSE"


@pytest.mark.parametrize("value", ["MIT OR", "AND MIT", "MIT or Apache-2.0", "(MIT OR)", "(MIT", "MIT)", "MIT Apache", "MIT!", "MIT/Apache", "MIT:foo", '"MIT"', "(MIT) WITH Foo", "MIT +", "+MIT", "MIT WITH", "MIT OR OR Apache", "MIT WITH exception+", "MIT AND (OR Apache)"])
def test_invalid_expressions(value):
    result = check_dist("x", meta("License-Expression: " + value), [])
    assert result.verdict == "INVALID_LICENSE_EXPRESSION"
    assert is_problem(result)


@pytest.mark.parametrize("value", ["MIT", "FooBar-1.0", "MIT+ AND (Apache-2.0 OR BSD-3-Clause)", "MIT WITH Exception-1.0"])
def test_valid_expressions(value):
    assert check_dist("x", meta("License-Expression: " + value), []).verdict == "LICENSE_OK"


def test_duplicate_custom_and_legacy():
    result = check_dist("x", meta("License-Expression: MIT", "License-Expression: MIT"), [])
    assert result.verdict == "INVALID_LICENSE_EXPRESSION" and "duplicate" in result.detail
    for identifier in ("LicenseRef-custom", "MIT WITH AdditionRef-custom"):
        result = check_dist("x", meta("License-Expression: " + identifier), [])
        assert result.verdict == "LICENSE_FILE_MISSING" and "custom" in result.detail
    result = check_dist("x", meta("License-Expression: MIT", "License: MIT"), [])
    assert result.verdict == "LICENSE_OK" and "legacy License" in result.detail


def test_classifiers():
    assert check_dist("x", meta("Classifier: license:: do not upload"), []).verdict == "MISSING_LICENSE"
    assert check_dist("x", meta("Classifier: license :: other/proprietary license"), []).verdict == "LEGACY_LICENSE"


def test_license_file_names_and_sizes():
    good = ["LICENSE", "LICENSE-MIT", "LICENSE.txt", "LICENSE.md", "COPYING.LESSER", "NOTICE", "LICENSE-APACHE-2.0", "LICENSES/MIT.txt", "licences/Apache"]
    bad = ["x/license.py", "docs/NOTICE-board.png", "LICENSE.txt.bak", "LICENSES/a.json", "LICENSE/", "LICENSEfoo", "LICENSES/sub/foo.txt"]
    assert find_license_files(good + bad + good) == good
    result = check_dist("x", meta("License-Expression: MIT", "License-File: LICENSE"), ["d.dist-info/licenses/LICENSE"], sizes={"d.dist-info/licenses/LICENSE": 0})
    assert result.verdict == "LICENSE_FILE_MISSING" and result.empty_refs == ["LICENSE"] and not result.license_files_found
    assert check_dist("x", meta(), ["LICENSE"], sizes={"LICENSE": 0}).verdict == "MISSING_LICENSE"


def test_reference_resolution():
    def verdict(ref, names, flavor="wheel"):
        return check_dist("x", meta("License-Expression: MIT", "License-File: " + ref), names, flavor).verdict
    assert verdict("LICENSE[MIT].txt", ["d.dist-info/licenses/LICENSE[MIT].txt"]) == "LICENSE_OK"
    assert verdict(r"foo\LICENSE", ["d.dist-info/licenses/foo/LICENSE"]) == "LICENSE_OK"
    assert verdict("././.LICENSE", ["d.dist-info/licenses/.LICENSE"]) == "LICENSE_OK"
    assert verdict("foo/*", ["d.dist-info/licenses/foo/sub/LICENSE"]) == "LICENSE_FILE_MISSING"
    assert verdict("foo/*", ["d.dist-info/licenses/foo/bar/"]) == "LICENSE_FILE_MISSING"
    assert verdict("LICENSE", ["PKG-INFO", "LICENSE", "wrong/LICENSE"], "sdist") == "LICENSE_OK"
    assert verdict("LICENSE", ["PKG-INFO", "wrong/LICENSE"], "sdist") == "LICENSE_FILE_MISSING"
    assert verdict("LICENSE", ["d.dist-info/METADATA", "other.dist-info/licenses/LICENSE"]) == "LICENSE_FILE_MISSING"
    assert verdict("LICENSE", ["/path/d.dist-info/licenses/LICENSE"], "installed") == "LICENSE_OK"
    for invalid in ("../LICENSE", "/LICENSE", r"\LICENSE", "C:/LICENSE"):
        assert verdict(invalid, ["d.dist-info/licenses/LICENSE"]) == "LICENSE_FILE_MISSING"
    result = check_dist("x", meta("License-File: X", "License-File: X", "License-File:  "), [])
    assert result.license_file_refs == ["X"]


def test_readers(tmp_path):
    assert parse_metadata("\ufeffLicense: MIT\n")["License"] == "MIT"
    path = tmp_path / "demo-1.tar.xz"
    with tarfile.open(path, "w:xz") as archive:
        for name, data in [("./demo-1/PKG-INFO", b"Name: correct\n"), ("./demo-1/src/pkg/PKG-INFO", b"Name: wrong\n"), ("./demo-1/LICENSE", b"x")]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    m, names, sizes = read_sdist_detailed(str(path))
    assert m["Name"] == "correct" and "demo-1/LICENSE" in names and sizes["demo-1/LICENSE"] == 1
    path = tmp_path / "demo-1-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("vendor/other.dist-info/METADATA", "Name: nested\n")
        archive.writestr("other-1.dist-info/METADATA", "Name: wrong\n")
        archive.writestr("demo-1.dist-info/METADATA", "Name: correct\n")
    assert read_wheel_detailed(str(path))[0]["Name"] == "correct"
    path = tmp_path / "unknown-1.whl"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("a.dist-info/METADATA", "Name: a\n")
        archive.writestr("b.dist-info/METADATA", "Name: b\n")
    with pytest.raises(DistReadError):
        read_wheel_detailed(str(path))


def test_multi_cli(tmp_path, capsys):
    paths = []
    for i, license in enumerate(("MIT", "None")):
        path = tmp_path / ("demo%d-1-py3-none-any.whl" % i)
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("demo%d-1.dist-info/METADATA" % i, "License-Expression: " + license + "\n")
        paths.append(str(path))
    args = ["check", "--wheel", paths[0], "--wheel", paths[1]]
    assert main(args) == 1
    out = capsys.readouterr().out
    assert out.index(paths[0]) < out.index(paths[1]) and "1 problem(s) in 2 artifact(s)" in out
    assert main(args + ["--format", "json"]) == 1
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 2 and rows[0]["empty_refs"] == []
    assert main(args + ["--wheel", str(tmp_path / "missing.whl")]) == 2
    captured = capsys.readouterr()
    assert "error" in captured.err and "LICENSE_OK" in captured.out
    assert main(["check", "--wheel", paths[0], "--wheel", paths[0]]) == 0
    assert "clean (2 artifacts)" in capsys.readouterr().out


def test_version_sync():
    text = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text()
    assert __version__ == re.search(r'^version\s*=\s*"([^"]+)"', text, re.M).group(1) == "0.2.0"


def test_broken_pipe_is_quiet(monkeypatch, tmp_path):
    import sys
    class BrokenOutput:
        def write(self, text):
            raise BrokenPipeError()
        def flush(self):
            raise BrokenPipeError()
    path = tmp_path / "demo-1.whl"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("demo-1.dist-info/METADATA", "License-Expression: MIT\n")
    monkeypatch.setattr(sys, "stdout", BrokenOutput())
    assert main(["check", "--wheel", str(path)]) == 2


def test_reader_errors_are_wrapped(tmp_path, monkeypatch):
    path = tmp_path / "demo-1.whl"
    path.write_bytes(b"bad")
    def broken(*args, **kwargs):
        raise RuntimeError("encrypted")
    monkeypatch.setattr(zipfile, "ZipFile", broken)
    with pytest.raises(DistReadError):
        read_wheel_detailed(str(path))


def test_mixed_sources_in_argument_order(tmp_path, capsys):
    wheel = tmp_path / "demo-1.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("demo-1.dist-info/METADATA", "License-Expression: MIT\n")
    sdist = tmp_path / "demo-1.zip"
    with zipfile.ZipFile(sdist, "w") as archive:
        archive.writestr("PKG-INFO", "License-Expression: MIT\n")
    assert main(["check", "--sdist", str(sdist), "--wheel", str(wheel), "--format", "json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [row["source"] for row in rows] == [str(sdist), str(wheel)]
