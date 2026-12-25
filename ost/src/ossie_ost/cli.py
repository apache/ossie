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

"""The ``ost`` command. See ``docs/ost.md``."""

from __future__ import annotations

import argparse
import difflib
import math
import shlex
import sys
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

from ossie_ost.parser import Problem, ScriptError, split_lines
from ossie_ost.runner import run


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ost",
        description="Run Ossie SQL Test (.ost) scripts. Each command's output "
        "is compared with its expected output, and the regenerated script "
        "is written to the output directory. For each script that fails, "
        "prints a diff command and its output, a unified diff between the "
        "script and the regenerated script.",
        epilog="Exit status is 0 if every script passed, 1 if at least one failed, 2 for a usage error or a malformed script.",
    )
    parser.add_argument(
        "files",
        nargs="+",
        metavar="file",
        help="a script, a directory (runs every .ost file under it), or '-' to read a script from standard input",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help="overwrite each script that fails with the regenerated script",
    )
    parser.add_argument(
        "-d",
        dest="dir",
        metavar="dir",
        default=".",
        help="directory that the paths of regenerated scripts are relative "
        "to, and the only directory whose files a script may read or write "
        "(default: %(default)s)",
    )
    parser.add_argument(
        "--output-dir",
        metavar="dir",
        default="target/ost",
        help="directory for regenerated scripts, relative to the -d directory (default: %(default)s)",
    )
    parser.add_argument(
        "--echo",
        action="store_true",
        help="write the regenerated script to standard output as each command completes",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="print each script and whether it passed, and summarize scripts and skipped commands",
    )
    parser.add_argument(
        "--timeout",
        metavar="seconds",
        type=_timeout_seconds,
        default=60,
        help="interrupt any command that runs longer than this (default: %(default)g)",
    )
    return parser


def _timeout_seconds(value: str) -> float:
    """Parse a finite, non-negative command timeout."""
    try:
        seconds = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a number of seconds") from error
    if not math.isfinite(seconds) or seconds < 0 or seconds > threading.TIMEOUT_MAX:
        raise argparse.ArgumentTypeError("must be non-negative and within the supported timer range")
    return seconds + 0.0


def main() -> None:
    sys.exit(run_main(sys.argv[1:]))


def run_main(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    directory = Path(args.dir)
    output_dir = Path(args.output_dir)
    verbose_file = sys.stderr if "-" in args.files else sys.stdout
    status = 0
    failed = False
    # The number of scripts that passed, failed, and were malformed.
    counts = [0, 0, 0]
    skipped = 0

    # A run writes the regenerated scripts that are outside the -d
    # directory in a new directory that only the user can write to,
    # created when it is first needed. Another user cannot plant a
    # symbolic link in it, and two runs do not write the same files.
    outside: list[Path] = []

    def outside_dir() -> Path:
        if not outside:
            outside.append(Path(tempfile.mkdtemp(prefix="ost-")))
        return outside[0]

    for name in args.files:
        if name == "-":
            script_status, script_skipped = run_stdin(args)
            _verbose(args, "-", script_status, script_skipped, verbose_file)
            skipped += script_skipped
            counts[script_status] += 1
            status = max(status, script_status)
            continue
        path = Path(name)
        if path.is_dir():
            scripts = sorted(
                p
                for p in path.rglob("*.ost")
                if p.is_file() and not _is_under(p, directory / output_dir) and not any(_is_under(p, d) for d in outside)
            )
        elif path.is_file():
            scripts = [path]
        else:
            print(f"ost: {name}: no such file or directory", file=sys.stderr)
            status = 2
            continue
        for script in scripts:
            out = output_path(script, directory, output_dir, outside_dir)
            script_status, script_skipped = run_file(script, out, args, failed)
            _verbose(args, script, script_status, script_skipped, verbose_file)
            skipped += script_skipped
            failed = failed or script_status == 1
            counts[script_status] += 1
            status = max(status, script_status)
    if args.verbose:
        print(f"ost: {_summary(*counts, skipped)}", file=verbose_file)
    return status


def _summary(passed: int, failed: int, malformed: int, skipped: int) -> str:
    """Return a summary, such as "3 scripts, 2 passed, 1 failed"."""
    total = passed + failed + malformed
    s = f"{total} script{'' if total == 1 else 's'}, {passed} passed, {failed} failed"
    if malformed:
        s += f", {malformed} malformed"
    if skipped:
        s += f", {skipped} command{'' if skipped == 1 else 's'} skipped"
    return s


# The word that verbose mode prints for each status of a script.
STATUS_WORDS = ("passed", "failed", "malformed")


def run_file(path: Path, out: Path, args: argparse.Namespace, failed: bool) -> tuple[int, int]:
    """Run a script, and write the regenerated script to ``out``.

    Return the status and number of skipped commands. The status is 0
    on success, 1 on failure or if ``out`` is the script itself, and 2
    for a malformed script.

    ``failed`` is whether an earlier script failed; if not, a failure
    first prints a line saying that there were failures.
    """
    if _same_file(path, out):
        if not failed:
            print("ost: there were failures")
        print(f"ost: {path}: output file {out} is the same file as the script")
        return 1, 0
    try:
        text = _decode_script(path.read_bytes(), str(path))
        result = run(
            text,
            str(path),
            timeout=args.timeout,
            echo=_echo(args),
            root=args.dir,
            script_dir=path.parent,
        )
    except ScriptError as e:
        sys.stdout.flush()
        print(e, file=sys.stderr)
        return 2, 0
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(result.output.encode("utf-8"))
    if result.passed:
        return 0, result.skipped
    if not failed:
        print("ost: there were failures")
    for line, message in result.fatal_errors:
        # The whole message; later lines, such as DuckDB's "LINE 1: ..."
        # and its caret, are verbatim.
        print(f"{path}:{line}: {message}")
    print(f"diff -u {shlex.quote(str(path))} {shlex.quote(str(out))}")
    sys.stdout.writelines(_diff(text, result.output, str(path), str(out)))
    if args.update:
        path.write_bytes(result.output.encode("utf-8"))
        print(f"ost: updated {path}")
    return 1, result.skipped


def run_stdin(args: argparse.Namespace) -> tuple[int, int]:
    try:
        text = _decode_script(sys.stdin.buffer.read(), "-")
        result = run(text, "-", timeout=args.timeout, echo=_echo(args), root=args.dir)
    except ScriptError as e:
        print(e, file=sys.stderr)
        return 2, 0
    if not args.echo:
        sys.stdout.write(result.output)
    if result.passed:
        return 0, result.skipped
    for line, message in result.fatal_errors:
        print(f"-:{line}: {message}", file=sys.stderr)
    sys.stderr.writelines(_diff(text, result.output, "-", "-"))
    return 1, result.skipped


def _decode_script(data: bytes, path: str) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as e:
        prefix = data[: e.start].decode("utf-8")
        line = prefix.count("\n") + 1
        column = len(prefix) - prefix.rfind("\n")
        raise ScriptError(path, [Problem(line, column, "invalid UTF-8")]) from None


def _verbose(args: argparse.Namespace, path: Path | str, status: int, skipped: int, file) -> None:
    """In verbose mode, prints a script's path and whether it passed."""
    if args.verbose:
        suffix = f" ({skipped} skipped)" if skipped else ""
        print(f"{path}: {STATUS_WORDS[status]}{suffix}", file=file, flush=True)


def _echo(args: argparse.Namespace):
    if not args.echo:
        return None

    def echo(s: str) -> None:
        sys.stdout.write(s)
        sys.stdout.flush()

    return echo


def _diff(a: str, b: str, a_name: str, b_name: str) -> list[str]:
    lines = difflib.unified_diff(split_lines(a), split_lines(b), a_name, b_name)
    return [line if line.endswith("\n") else line + "\n" for line in lines]


def output_path(path: Path, directory: Path, output_dir: Path, outside_dir: Callable[[], Path]) -> Path:
    """Return the path of the regenerated script for the script at ``path``.

    A script under ``directory`` is written under ``directory /
    output_dir`` at its path relative to ``directory``. Any other script
    is written under ``outside_dir()`` at its absolute path, as if
    ``directory`` were the root directory.
    """
    resolved = path.resolve()
    try:
        return directory / output_dir / resolved.relative_to(directory.resolve())
    except ValueError:
        return outside_dir() / resolved.relative_to(resolved.anchor)


def _same_file(a: Path, b: Path) -> bool:
    """Whether two paths are the same file.

    Compares the files' identities, not their paths, so detects symbolic
    links, hard links and case-insensitive file systems.
    """
    try:
        return a.samefile(b)
    except FileNotFoundError:
        return False


def _is_under(path: Path, directory: Path) -> bool:
    return path.resolve().is_relative_to(directory.resolve())
