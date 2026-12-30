# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

import io
import math
import re
import stat
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from ossie_ost import run
from ossie_ost.cli import output_path, run_main

PASS = "plus(1, 2);\n> 3 : int\n"
FAIL = "plus(1, 2);\n> 4 : int\n"


@pytest.fixture
def cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    return tmp_path


def no_outside_dir() -> Path:
    raise AssertionError("outside directory not expected")


def test_help(capsys):
    with pytest.raises(SystemExit) as e:
        run_main(["--help"])
    assert e.value.code == 0
    assert "usage: ost" in capsys.readouterr().out


def test_no_files(capsys):
    with pytest.raises(SystemExit) as e:
        run_main([])
    assert e.value.code == 2


def test_pass(cwd, capsys):
    (cwd / "a.ost").write_text(PASS)
    assert run_main(["a.ost"]) == 0
    assert capsys.readouterr().out == ""
    assert (cwd / "target/ost/a.ost").read_text() == PASS


def test_fail(cwd, capsys):
    (cwd / "tests").mkdir()
    (cwd / "tests/a.ost").write_text(FAIL)
    assert run_main(["tests/a.ost"]) == 1
    out = capsys.readouterr().out
    assert out.startswith(
        "ost: there were failures\ndiff -u tests/a.ost target/ost/tests/a.ost\n--- tests/a.ost\n+++ target/ost/tests/a.ost\n"
    )
    assert "-> 4 : int\n+> 3 : int\n" in out
    assert (cwd / "tests/a.ost").read_text() == FAIL
    assert (cwd / "target/ost/tests/a.ost").read_text() == PASS


def test_fail_twice(cwd, capsys):
    (cwd / "a b.ost").write_text(FAIL)
    (cwd / "c.ost").write_text(FAIL)
    assert run_main(["a b.ost", "c.ost"]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert [line for line in lines if line[:1] not in "-+@ >"] == [
        "ost: there were failures",
        "diff -u 'a b.ost' 'target/ost/a b.ost'",
        "diff -u c.ost target/ost/c.ost",
    ]


def test_update(cwd):
    (cwd / "a.ost").write_text(FAIL)
    assert run_main(["--update", "a.ost"]) == 1
    assert (cwd / "a.ost").read_text() == PASS
    assert run_main(["a.ost"]) == 0


def test_verbose(cwd, capsys):
    (cwd / "a.ost").write_text(PASS)
    (cwd / "b.ost").write_text(FAIL)
    (cwd / "c.ost").write_text("plus(1, 2;\n")
    (cwd / "d.ost").write_text(PASS)
    assert run_main(["-v", "a.ost", "b.ost", "c.ost", "d.ost"]) == 2
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert [line for line in lines if line[:1] not in "-+@ >"] == [
        "a.ost: passed",
        "ost: there were failures",
        "diff -u b.ost target/ost/b.ost",
        "b.ost: failed",
        "c.ost: malformed",
        "d.ost: passed",
        "ost: 4 scripts, 2 passed, 1 failed, 1 malformed",
    ]
    assert captured.err == "c.ost:1:1: unterminated command (open '(' at 1:5)\n"


def test_verbose_pass(cwd, capsys):
    (cwd / "a.ost").write_text(PASS)
    assert run_main(["--verbose", "a.ost"]) == 0
    assert capsys.readouterr().out == ("a.ost: passed\nost: 1 script, 1 passed, 0 failed\n")


def test_verbose_no_scripts(cwd, capsys):
    (cwd / "d").mkdir()
    assert run_main(["-v", "d"]) == 0
    assert capsys.readouterr().out == "ost: 0 scripts, 0 passed, 0 failed\n"


def test_verbose_stdin(cwd, capsys, monkeypatch):
    # Standard output is the regenerated script, so verbose output goes
    # to standard error.
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(PASS.encode()), encoding="utf-8"))
    assert run_main(["-v", "-"]) == 0
    captured = capsys.readouterr()
    assert captured.out == PASS
    assert captured.err == "-: passed\nost: 1 script, 1 passed, 0 failed\n"


@pytest.mark.parametrize("files", [("-", "a.ost"), ("a.ost", "-")])
def test_verbose_stdin_with_file(cwd, capsys, monkeypatch, files):
    (cwd / "a.ost").write_text(PASS)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(PASS.encode()), encoding="utf-8"))

    assert run_main(["-v", *files]) == 0

    captured = capsys.readouterr()
    assert captured.out == PASS
    assert captured.err == "\n".join(f"{name}: passed" for name in files) + "\nost: 2 scripts, 2 passed, 0 failed\n"


def test_directory_skips_output_dir(cwd):
    (cwd / "d/e").mkdir(parents=True)
    (cwd / "d/a.ost").write_text(PASS)
    (cwd / "d/e/b.ost").write_text(PASS)
    (cwd / "d/out").mkdir()
    (cwd / "d/out/c.ost").write_text(FAIL)
    assert run_main(["--output-dir", "d/out", "d"]) == 0
    assert (cwd / "d/out/d/e/b.ost").read_text() == PASS


@pytest.mark.parametrize("script", [PASS, FAIL])
def test_output_dir_is_script_dir(cwd, capsys, script):
    # The regenerated script would overwrite the script.
    (cwd / "a.ost").write_text(script)
    assert run_main(["--output-dir", ".", "a.ost"]) == 1
    assert capsys.readouterr().out == ("ost: there were failures\nost: a.ost: output file a.ost is the same file as the script\n")
    assert (cwd / "a.ost").read_text() == script


def test_output_file_is_script_via_symlink(cwd, capsys):
    # The output directory "out" is a symbolic link to the -d directory,
    # so out/d/a.ost is d/a.ost, although the paths differ.
    (cwd / "d").mkdir()
    (cwd / "d/a.ost").write_text(FAIL)
    (cwd / "out").symlink_to(cwd)
    assert run_main(["--output-dir", "out", "d/a.ost"]) == 1
    assert capsys.readouterr().out == (
        "ost: there were failures\nost: d/a.ost: output file out/d/a.ost is the same file as the script\n"
    )
    assert (cwd / "d/a.ost").read_text() == FAIL


def test_output_file_is_script_via_hard_link(cwd, capsys):
    (cwd / "a.ost").write_text(FAIL)
    (cwd / "target/ost").mkdir(parents=True)
    (cwd / "target/ost/a.ost").hardlink_to(cwd / "a.ost")
    assert run_main(["a.ost"]) == 1
    assert "a.ost is the same file as the script" in capsys.readouterr().out
    assert (cwd / "a.ost").read_text() == FAIL


def test_output_path_independent_of_cwd(cwd, monkeypatch):
    out = output_path(Path("a/b/c.ost"), Path("."), Path("target/ost"), no_outside_dir)
    assert out == Path("target/ost/a/b/c.ost")
    (cwd / "a").mkdir()
    monkeypatch.chdir(cwd / "a")
    out2 = output_path(Path("b/c.ost"), Path(".."), Path("target/ost"), no_outside_dir)
    assert out2 == Path("../target/ost/a/b/c.ost")
    assert out2.resolve() == (cwd / "target/ost/a/b/c.ost").resolve()


def test_output_path_absolute_output_dir(cwd):
    out = output_path(Path("a/c.ost"), Path("."), cwd / "out", no_outside_dir)
    assert out == cwd / "out/a/c.ost"


def test_output_path_outside_dir(cwd):
    (cwd / "d").mkdir()
    x = cwd / "x/test.ost"
    y = cwd / "y/test.ost"
    outside = cwd / "outside"
    out_x = output_path(x, Path("d"), Path("target/ost"), lambda: outside)
    out_y = output_path(y, Path("d"), Path("target/ost"), lambda: outside)
    assert out_x == outside / x.resolve().relative_to(x.resolve().anchor)
    assert out_y == outside / y.resolve().relative_to(y.resolve().anchor)
    assert out_x != out_y


def test_script_outside_dir(cwd, capsys):
    # The regenerated script of a script outside the -d directory is
    # written in a new temporary directory that only the user can write
    # to, and the diff command names it. Each run has its own directory.
    (cwd / "d").mkdir()
    (cwd / "x").mkdir()
    (cwd / "x/a.ost").write_text(FAIL)
    outs = []
    for _ in range(2):
        assert run_main(["-d", "d", "x/a.ost"]) == 1
        m = re.search(r"^diff -u x/a.ost (\S+)$", capsys.readouterr().out, re.MULTILINE)
        out = Path(m.group(1))
        assert out.read_text() == PASS
        top = out.parents[len(out.relative_to(cwd / "tmp").parts) - 2]
        assert top.parent == cwd / "tmp" and top.name.startswith("ost-")
        assert stat.S_IMODE(top.stat().st_mode) == 0o700
        outs.append(out)
    assert outs[0] != outs[1]


def test_script_inside_dir_makes_no_temporary_directory(cwd):
    (cwd / "a.ost").write_text(FAIL)
    assert run_main(["a.ost"]) == 1
    assert list((cwd / "tmp").iterdir()) == []


def test_file_access(cwd, capsys):
    # A script can read a file beside it, by relative path, if it is
    # under the -d directory, but not otherwise.
    (cwd / "scripts").mkdir()
    (cwd / "scripts/data.txt").write_text("x\n")
    (cwd / "other").mkdir()
    query = "select content from read_text('data.txt');\n"
    expected = run(query, root=cwd, script_dir=cwd / "scripts").output
    assert '"x\\n"' in expected
    (cwd / "scripts/a.ost").write_text(expected)
    assert run_main(["scripts/a.ost"]) == 0
    assert run_main(["-d", ".", "scripts/a.ost"]) == 0
    assert run_main(["-d", "other", "scripts/a.ost"]) == 1
    assert "Permission Error" in capsys.readouterr().out


def test_database_error(cwd, capsys):
    # A script with a database error fails, even if its expected output
    # is the error, and ost names the command.
    message = "Catalog Error: Table with name nonexistent does not exist!"
    text = f"{PASS}select * from nonexistent;\n> error: {message}\n"
    (cwd / "a.ost").write_text(text)
    assert run_main(["a.ost"]) == 1
    out = capsys.readouterr().out
    assert out.startswith(f"ost: there were failures\na.ost:3: database error: {message}\n")


def test_database_error_whole_message(cwd, capsys):
    # ost prints the whole message of a database error, not just its
    # first line; the script's output has only the first line.
    (cwd / "a.ost").write_text("select * fro emp;\n")
    assert run_main(["a.ost"]) == 1
    out = capsys.readouterr().out
    assert (
        'a.ost:1: database error: Parser Error: syntax error at or near "emp"\n'
        "\n"
        "LINE 1: select * fro emp\n"
        "                     ^^^\n"
    ) in out
    assert (cwd / "target/ost/a.ost").read_text() == ('select * fro emp;\n> error: Parser Error: syntax error at or near "emp"\n')


def test_timeout(cwd, capsys):
    # A timeout fails the script, even if its expected output is the
    # error, and ost names the command.
    sql = "select count(*) as c from range(100000000000) as a(x);\n"
    (cwd / "a.ost").write_text(sql + "> error: ost: timeout after 0.1 seconds\n")
    assert run_main(["--timeout", "0.1", "a.ost"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("ost: there were failures\na.ost:1: timeout after 0.1 seconds\n")


@pytest.mark.parametrize(
    "timeout", ["nan", "inf", "-inf", "-0.1", "1e300", repr(math.nextafter(threading.TIMEOUT_MAX, math.inf))]
)
def test_invalid_timeout_is_a_usage_error(timeout, capsys):
    with pytest.raises(SystemExit) as error:
        run_main([f"--timeout={timeout}", "a.ost"])

    assert error.value.code == 2
    assert "within the supported timer range" in capsys.readouterr().err


def test_non_numeric_timeout_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as error:
        run_main(["--timeout=abc", "a.ost"])

    assert error.value.code == 2
    assert "must be a number of seconds" in capsys.readouterr().err


def test_largest_timeout_is_accepted(cwd):
    (cwd / "a.ost").write_text(PASS)

    assert run_main([f"--timeout={threading.TIMEOUT_MAX!r}", "a.ost"]) == 0


def test_negative_zero_timeout_is_reported_as_zero(cwd, capsys):
    (cwd / "a.ost").write_text("select 1;\n")

    assert run_main(["--timeout=-0.0", "a.ost"]) == 1
    assert "timeout after 0 seconds" in capsys.readouterr().out


def test_malformed(cwd, capsys):
    (cwd / "a.ost").write_text("plus(1, 2;\n")
    (cwd / "b.ost").write_text(FAIL)
    assert run_main(["a.ost", "b.ost"]) == 2
    assert capsys.readouterr().err == ("a.ost:1:1: unterminated command (open '(' at 1:5)\n")


def test_invalid_utf8(cwd, capsys):
    (cwd / "a.ost").write_bytes(b"plus(1, 2);\n\xff")
    assert run_main(["a.ost"]) == 2
    assert capsys.readouterr().err == "a.ost:2:1: invalid UTF-8\n"
    assert not (cwd / "target").exists()


def test_invalid_utf8_column_counts_characters(cwd, capsys):
    (cwd / "a.ost").write_bytes("café ".encode() + b"\xff")
    assert run_main(["a.ost"]) == 2
    assert capsys.readouterr().err == "a.ost:1:6: invalid UTF-8\n"
    assert not (cwd / "target").exists()


def test_byte_order_mark(cwd, capsys):
    (cwd / "a.ost").write_bytes(b"\xef\xbb\xbf" + PASS.encode("utf-8"))
    assert run_main(["a.ost"]) == 2
    assert capsys.readouterr().err == "a.ost:1:1: byte-order mark\n"
    assert not (cwd / "target").exists()


def test_missing_file(cwd, capsys):
    assert run_main(["nope.ost"]) == 2
    assert "nope.ost" in capsys.readouterr().err


def test_stdin(cwd, capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"plus(1, 2);\n"), encoding="utf-8"))
    assert run_main(["-"]) == 1
    assert capsys.readouterr().out == PASS
    assert not (cwd / "target").exists()


def test_stdin_invalid_utf8(cwd, capsys, monkeypatch):
    monkeypatch.setattr(
        sys,
        "stdin",
        io.TextIOWrapper(io.BytesIO(b"# caf\xe9\n" + PASS.encode()), encoding="utf-8"),
    )
    assert run_main(["-"]) == 2
    assert capsys.readouterr().err == "-:1:6: invalid UTF-8\n"


def test_verbose_skipped_commands(cwd, capsys):
    skipped = 'skip("later");\n# No output is checked.\n' + FAIL
    (cwd / "a.ost").write_text(skipped * 2)
    (cwd / "b.ost").write_text(skipped + FAIL)
    assert run_main(["-v", "a.ost", "b.ost"]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "a.ost: passed (2 skipped)"
    assert lines[-2:] == [
        "b.ost: failed (1 skipped)",
        "ost: 2 scripts, 1 passed, 1 failed, 3 commands skipped",
    ]


def test_skipped_stdin(cwd, capsys, monkeypatch):
    text = 'skip("later");\n' + FAIL
    for flags in ([], ["-v"]):
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(text.encode()), encoding="utf-8"))
        assert run_main([*flags, "-"]) == 0
        captured = capsys.readouterr()
        assert captured.out == text
        expected = "-: passed (1 skipped)\nost: 1 script, 1 passed, 0 failed, 1 command skipped\n"
        assert captured.err == (expected if flags else "")
