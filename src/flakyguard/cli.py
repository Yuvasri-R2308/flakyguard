import argparse
import csv
from glob import glob
import json
from io import StringIO
import math
import os
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory

from .core import TestResult, analyze, explain_flaky_test, parse_report
from .core import AllureParseError, TestResult, analyze, parse_report
from .config import ConfigError, load_config
from .html_report import render_report


def colorize(text: str, color_code: str, use_color: bool) -> str:
    """Format text with ANSI color code unless color is disabled."""
    if not use_color:
        return text
    return f"\033[{color_code}m{text}\033[0m"


def render_markdown(flaky: list[dict]) -> str:
    """Render flaky tests as a GitHub-flavored Markdown table."""
    show_retries = any(row.get("retries", 0) > 0 for row in flaky)
    if show_retries:
        lines = [
            "| Score | Pass | Fail | Retries | Avg duration | Test |",
            "| ---: | ---: | ---: | ---: | ---: | --- |",
        ]
    else:
        lines = [
            "| Score | Pass | Fail | Avg duration | Test |",
            "| ---: | ---: | ---: | ---: | --- |",
        ]
    for row in flaky:
        name = str(row["name"]).replace("\\", "\\\\").replace("|", "\\|")
        name = name.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
        if row.get("new"):
            name += " (new)"
        retry_cell = f"| {row.get('retries', 0)} " if show_retries else ""
        lines.append(
            f"| {row['flake_score']} | {row['passes']} | {row['fails']} "
            f"{retry_cell}| {row['avg_duration']:.2f}s | {name} |"
        )
    return "\n".join(lines)


def render_badge(count: int) -> str:
    """Render a standalone SVG badge with the filtered flaky count."""
    label_width = 78
    count_width = 16 + 8 * len(str(count))
    width = label_width + count_width
    color = "#1a7f37" if count == 0 else "#c62828"
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="20" role="img">
  <title>Flaky tests: {count}</title>
  <rect width="{label_width}" height="20" fill="#555"/>
  <rect x="{label_width}" width="{count_width}" height="20" fill="{color}"/>
  <g fill="#fff" font-family="Verdana, sans-serif" font-size="11" text-anchor="middle">
    <text x="{label_width // 2}" y="14">flaky tests</text>
    <text x="{label_width + count_width // 2}" y="14">{count}</text>
  </g>
</svg>
'''


def name_pattern(value: str) -> re.Pattern[str]:
    try:
        return re.compile(value)
    except re.error as exc:
        raise argparse.ArgumentTypeError(f"invalid regular expression: {exc}") from exc


class BaselineError(ValueError):
    """A --baseline file that is not a previous flakyguard JSON report."""


def load_baseline(path: str) -> set[str]:
    """Names of the flaky tests in a previous ``--json`` report.

    Only the ``flaky`` list counts: a test that was merely tracked (stable)
    in the baseline and is flaky now is a new flaky test.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise BaselineError(f"baseline file not found: {path}") from None
    except OSError as exc:
        raise BaselineError(f"could not read baseline {path}: {exc.strerror or exc}") from None
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise BaselineError(f"invalid baseline {path}: not valid JSON ({exc})") from None
    rows = data.get("flaky") if isinstance(data, dict) else None
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or not isinstance(row.get("name"), str) for row in rows
    ):
        raise BaselineError(
            f"invalid baseline {path}: expected a flakyguard --json report "
            'with a "flaky" list of tests'
        )
    return {row["name"] for row in rows}


def render_ctrf(
    last_run: list[TestResult],
    matching: list[dict],
    report_count: int,
    package_version: str,
) -> str:
    """Report one run, with the cross-run ranking in a CTRF extension."""
    summary = dict.fromkeys(("passed", "failed", "skipped", "pending", "other"), 0)
    tests = []
    for result in last_run:
        milliseconds = result.duration * 1000
        if not math.isfinite(milliseconds) or milliseconds < 0:
            milliseconds = 0
        tests.append({
            "name": result.name or "unknown",
            "status": result.status,
            "duration": milliseconds,
        })
        summary[result.status] += 1
    # Input run timestamps are unavailable; match the junit-to-ctrf convention.
    summary.update(tests=len(tests), start=0, stop=0)
    fields = ("name", "runs", "passes", "fails", "skips", "flake_score", "flaky")
    if any(row.get("retries", 0) > 0 for row in matching):
        fields = (*fields, "retries")
    return json.dumps({
        "reportFormat": "CTRF",
        "specVersion": "0.3.0",
        "results": {
            "tool": {"name": "flakyguard", "version": package_version},
            "summary": summary,
            "tests": tests,
            "extra": {
                "flakyguard.history": {
                    "reportCount": report_count,
                    "tests": [{field: row[field] for field in fields} for row in matching],
                },
            },
        },
    }, indent=2, allow_nan=False)


def same_path(left: Path, right: Path) -> bool:
    if left.resolve() == right.resolve():
        return True
    try:
        return left.samefile(right)
    except FileNotFoundError:
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="flakyguard",
        description="Find flaky tests by comparing JUnit/TestNG/NUnit XML, TRX or Allure JSON from repeated runs.",
    )
    try:
        package_version = version("flakyguard")
    except PackageNotFoundError:
        from . import __version__ as package_version

    parser.add_argument("--version", action="version", version=f"%(prog)s {package_version}")
    parser.add_argument(
        "reports", nargs="+",
        help="XML/TRX reports (.xml, .xml.gz, .trx, .trx.gz, .zip), Allure *-result.json files, directories or glob patterns (use - once for XML stdin)",
    )
    parser.add_argument("--min-runs", type=int, default=None, help="minimum runs before a test can be called flaky (default 3, or [tool.flakyguard] min_runs)")
    parser.add_argument(
        "--min-score",
        type=float,
        default=None,
        metavar="SCORE",
        help="only report tests with a score at least SCORE (0 to 1, default 0; or [tool.flakyguard] min_score)",
    )
    parser.add_argument(
        "--min-fails",
        type=int,
        default=None,
        metavar="N",
        help="only report tests that failed at least N times",
    )
    parser.add_argument(
        "--include", type=name_pattern, metavar="REGEX",
        help="only track tests whose full name matches REGEX",
    )
    parser.add_argument(
        "--exclude", type=name_pattern, metavar="REGEX",
        help="ignore tests whose full name matches REGEX",
    )
    parser.add_argument(
        "--top",
        type=int,
        metavar="N",
        help="show only the N highest flake scores (default: show all)",
    )
    parser.add_argument(
        "--baseline",
        metavar="FILE",
        help="previous flakyguard --json report; flaky tests absent from it are marked new",
    )
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--csv", action="store_true", help="output matching flaky tests as CSV")
    output.add_argument("--html", type=Path, metavar="PATH", help="write a standalone HTML report")
    output.add_argument("--json", action="store_true", help="output JSON instead of a table")
    output.add_argument("--ctrf", action="store_true", help="output CTRF JSON for the last input report")
    output.add_argument("--markdown", action="store_true", help="output matching flaky tests as a Markdown table")
    parser.add_argument(
        "--output", type=Path, metavar="FILE",
        help="write the table, JSON, CSV, or Markdown report to FILE",
    )
    parser.add_argument(
        "--badge-output", type=Path, metavar="FILE",
        help="write an SVG badge showing the filtered flaky test count to FILE",
    )
    parser.add_argument("--fail-on-flaky", action=argparse.BooleanOptionalAction, default=None, help="exit 1 if any flaky test is found (for CI gates; or [tool.flakyguard] fail_on_flaky)")
    parser.add_argument(
        "--history", type=Path, metavar="FILE",
        help="append one JSONL summary to FILE after generating the report",
    )
  
    parser.add_argument(
        "--max-flaky",
        type=int,
        default=None,
        metavar="N",
        help="exit 1 if more than N flaky tests are found (CI flaky budget; or [tool.flakyguard] max_flaky)",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="print only flaky test names and the summary instead of a table",
    )
    parser.add_argument(
        "--show-all",
        action="store_true",
        help="table also lists stable tests, not only flaky ones",
    )
    parser.add_argument(
        "--sort", choices=("score", "name", "fails", "duration"), default=None,
        help="table order: highest score (default), alphabetical name, most failures, or slowest average duration",
    )
    parser.add_argument(
        "--explain",
        action="store_true",
        help="show plain-text explanation of inputs and score calculation for flagged flaky tests",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="disable ANSI color formatting in terminal output",
    )
    args = parser.parse_args(argv)
    # [tool.flakyguard] in ./pyproject.toml supplies defaults; flags win.
    try:
        config = load_config()
    except ConfigError as exc:
        parser.error(str(exc))
    if args.min_runs is None:
        args.min_runs = config.get("min_runs", 3)
    if args.min_score is None:
        args.min_score = config.get("min_score", 0.0)
    if args.max_flaky is None:
        args.max_flaky = config.get("max_flaky")
    if args.fail_on_flaky is None:
        args.fail_on_flaky = config.get("fail_on_flaky", False)
    if args.sort is None:
        args.sort = config.get("sort", "score")
    if args.output is not None and (args.html is not None or args.ctrf):
        parser.error("--output cannot be combined with --html or --ctrf")
    if not 0 <= args.min_score <= 1:
        parser.error("--min-score must be between 0 and 1")
    if args.min_fails is not None and args.min_fails < 1:
        parser.error("--min-fails must be 1 or greater")
    if args.top is not None and args.top < 1:
        parser.error("--top must be 1 or greater")
    if args.max_flaky is not None and args.max_flaky < 0:
        parser.error("--max-flaky must be 0 or greater")
    if args.min_runs < 1:
        parser.error("--min-runs must be 1 or greater")

    if args.reports.count("-") > 1:
        parser.error("standard input (-) can only be read once")

    baseline: set[str] | None = None
    if args.baseline is not None:
        try:
            baseline = load_baseline(args.baseline)
        except BaselineError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    reports = []
    for argument in args.reports:
        if argument == "-":
            reports.append(argument)
            continue
        directory = Path(argument)
        if directory.is_dir():
            files = sorted(
                path
                for path in (
                    *directory.glob("*.xml"),
                    *directory.glob("*.xml.gz"),
                    *directory.glob("*.trx"),
                    *directory.glob("*.trx.gz"),
                    *directory.glob("*.zip"),
                )
                if path.is_file()
            )
            # Allure writes one file per test, so a results directory is one run.
            if any(p.is_file() for p in directory.glob("*-result.json")):
                # XML attachments and environment metadata are not test reports.
                files = [
                    p for p in files if p.name != "environment.xml" and not p.name.endswith("-attachment.xml")
                ]
                files.append(directory)
            if not files:
                parser.error(f"No XML reports found in {directory} and no TRX or Allure *-result.json files")
            reports.extend(str(path) for path in files)
        elif not os.path.lexists(argument) and any(char in argument for char in "*?["):
            # Shells such as cmd.exe pass patterns through literally.
            matches = sorted({path for path in glob(argument, recursive=True)
                              if Path(path).is_file()})
            if not matches:
                print(f"error: No report files match pattern: {argument}", file=sys.stderr)
                return 2
            reports.extend(matches)
        else:
            reports.append(argument)

    if args.history is not None:
        other_paths = [Path(path) for path in reports if path != "-"]
        other_paths.extend(path for path in (args.output, args.html) if path is not None)
        try:
            if any(same_path(args.history, path) for path in other_paths):
                parser.error("--history must use a different file from input and output reports")
        except (OSError, RuntimeError) as exc:
            print(f"error: could not check history path {args.history}: {exc}", file=sys.stderr)
            return 2

    if args.badge_output is not None:
        summary_path = os.getenv("GITHUB_STEP_SUMMARY")
        try:
            other_paths = [Path(path) for path in reports if path != "-"]
            # Allure directories are one run, but their result files are inputs too.
            for path in list(other_paths):
                if path.is_dir():
                    other_paths.extend(p for p in path.glob("*-result.json") if p.is_file())
            other_paths.extend(path for path in (args.output, args.html, args.history) if path is not None)
            other_paths.extend(Path(path) for path in (args.baseline, summary_path) if path)
            if any(same_path(args.badge_output, path) for path in other_paths):
                parser.error(
                    "--badge-output must use a different file from input and output "
                    "reports, baseline, history and step summary"
                )
        except (OSError, RuntimeError) as exc:
            print(f"error: could not check badge path {args.badge_output}: {exc}", file=sys.stderr)
            return 2

    results = []
    last_run = []
    skipped_in_all: set[str] | None = None
    for path in reports:
        try:
            if path == "-":
                # Detection and parsing both open the report. Give them a
                # reusable file without keeping the whole stream in memory.
                with TemporaryDirectory() as folder:
                    report_path = Path(folder) / "stdin.xml"
                    with report_path.open("wb") as target:
                        copyfileobj(sys.stdin.buffer, target)
                    last_run = parse_report(str(report_path))
            else:
                last_run = parse_report(path)
        except FileNotFoundError:
            print(f"error: report file not found: {path}", file=sys.stderr)
            return 2
        except IsADirectoryError:
            print(f"error: report path is a directory, not a file: {path}", file=sys.stderr)
            return 2
        except AllureParseError as exc:
            print(f"error: could not parse Allure result {exc}", file=sys.stderr)
            return 2
        except ET.ParseError as exc:
            print(f"error: could not parse XML report {path}: {exc}", file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"error: could not read report {path}: {exc.strerror or exc}", file=sys.stderr)
            return 2
        except (EOFError, zipfile.BadZipFile) as exc:
            print(f"error: could not read report {path}: {exc}", file=sys.stderr)
            return 2
        results.extend(last_run)
        skipped = {result.name for result in last_run if result.status == "skipped"}
        if skipped_in_all is None:
            skipped_in_all = skipped
        else:
            skipped_in_all.intersection_update(skipped)

    if args.include or args.exclude:
        results = [
            result for result in results
            if (not args.include or args.include.search(result.name))
            and (not args.exclude or not args.exclude.search(result.name))
        ]

    report = analyze(results, min_runs=args.min_runs)
    always_skipped = sorted(
        row["name"] for row in report
        if skipped_in_all and row["name"] in skipped_in_all and row["runs"] == 0
    )
    if not args.quiet:
        for name in always_skipped:
            print(f"warning: {name!r} was skipped in all {len(reports)} reports", file=sys.stderr)
    matching = [
        r
        for r in report
        if r["flake_score"] >= args.min_score
        and (args.min_fails is None or r["fails"] >= args.min_fails)
    ]
    flaky = [r for r in matching if r["flaky"]]
    if baseline is not None:
        for row in matching:
            row["new"] = bool(row["flaky"]) and row["name"] not in baseline

    no_color = args.no_color or bool(os.getenv("NO_COLOR"))
    report_buffer = StringIO(newline="") if args.output is not None else None
    stream = report_buffer if report_buffer is not None else sys.stdout
    use_color = not no_color and stream.isatty()

    if args.csv:
        writer = csv.writer(stream, lineterminator="\n")
        fields = ("flake_score", "passes", "fails", "skips", "runs")
        if any(row.get("retries", 0) > 0 for row in flaky):
            fields = (*fields, "retries")
        if baseline is not None:
            fields = (*fields, "new")
        writer.writerow((*fields, "test"))
        for row in flaky:
            writer.writerow([row[field] for field in fields] + [row["name"]])
    elif args.markdown:
        print(render_markdown(flaky), file=stream)
    elif args.json:
        if args.explain:
            for r in matching:
                p = r["passes"] / r["runs"] if r["runs"] > 0 else 0.0
                explanation = {
                    "passes": r["passes"],
                    "fails": r["fails"],
                    "runs": r["runs"],
                    "pass_rate": round(p, 4),
                    "inputs": f"passes={r['passes']}, fails={r['fails']}, runs={r['runs']}",
                    "flake_score": r["flake_score"],
                    "reason": (
                        f"Flagged flaky because test has both passes ({r['passes']}) "
                        f"and fails ({r['fails']}) across {r['runs']} runs"
                        if r["flaky"]
                        else "Not flagged as flaky"
                    ),
                }
                if r.get("retries", 0) > 0:
                    explanation["retries"] = r["retries"]
                r["explanation"] = explanation
        print(json.dumps({"flaky": flaky, "all": matching}, indent=2), file=stream)
    elif args.ctrf:
        print(render_ctrf(last_run, matching, len(reports), package_version))
    elif args.html is not None:
        try:
            args.html.write_text(render_report(flaky, len(reports)), encoding="utf-8")
        except OSError as exc:
            print(f"error: could not write HTML report {args.html}: {exc.strerror or exc}", file=sys.stderr)
            return 2
    else:
        show_all = args.show_all and not args.quiet
        table_rows = matching if show_all else flaky
        shown = table_rows if args.top is None else table_rows[: args.top]
        if not table_rows:
            print(f"No flaky tests found across {len(reports)} report(s).", file=stream)
        else:
            show_retries = any(row.get("retries", 0) > 0 for row in shown)
            if not args.quiet:
                retry_hdr = f"{'RETRY':<7}" if show_retries else ""
                header = f"{'FLAKE':<7}{'PASS':<6}{'FAIL':<6}{retry_hdr}{'AVG':<9}TEST"
                print(colorize(header, "1", use_color), file=stream)
            if args.sort == "name":
                shown.sort(key=lambda row: row["name"])
            elif args.sort == "fails":
                shown.sort(key=lambda row: row["fails"], reverse=True)
            elif args.sort == "duration":
                shown.sort(key=lambda row: row["avg_duration"], reverse=True)
            for r in shown:
                if args.quiet:
                    print(r["name"], file=stream)
                    continue
                duration = f"{r['avg_duration']:.2f}s"
                score_str = f"{r['flake_score']:<7}"
                colored_score = colorize(score_str, "31" if r["flaky"] else "32", use_color)
                retry_col = f"{r.get('retries', 0):<7}" if show_retries else ""
                marker = " (new)" if r.get("new") else ""
                print(f"{colored_score}{r['passes']:<6}{r['fails']:<6}{retry_col}{duration:<9}{r['name']}{marker}", file=stream)
                if args.explain:
                    print(explain_flaky_test(r, len(reports)), file=stream)
            if not args.quiet:
                print(file=stream)
            if len(shown) < len(table_rows):
                print(
                    f"Showing top {len(shown)} of {len(table_rows)} "
                    f"{'tracked' if show_all else 'flaky'} test(s) "
                    f"out of {len(report)} tracked.", file=stream
                )
            else:
                print(f"{len(flaky)} flaky test(s) out of {len(report)} tracked.", file=stream)

    if report_buffer is not None:
        try:
            args.output.write_text(report_buffer.getvalue(), encoding="utf-8", newline="")
        except OSError as exc:
            print(f"error: could not write report {args.output}: {exc.strerror or exc}", file=sys.stderr)
            return 2
        if not args.quiet:
            print(f"Wrote report to {args.output}", file=sys.stderr)

    if args.badge_output is not None:
        try:
            args.badge_output.write_text(render_badge(len(flaky)), encoding="utf-8")
        except OSError as exc:
            print(f"error: could not write badge {args.badge_output}: {exc.strerror or exc}", file=sys.stderr)
            return 2

    summary_path = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_path:
        heading = f"{len(flaky)} flaky test(s) found across {len(reports)} report(s)."
        if not flaky:
            heading = f"No flaky tests found across {len(reports)} report(s)."
        try:
            with Path(summary_path).open("a", encoding="utf-8", newline="\n") as summary:
                summary.write(f"\n### FlakyGuard\n\n{heading}\n\n{render_markdown(flaky)}\n")
        except OSError as exc:
            print(
                f"warning: could not write GitHub Actions step summary: {exc}",
                file=sys.stderr,
            )
    if args.history is not None:
        summary = {
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "reports": len(reports),
            "total_tests": len(report),
            "flaky_tests": len(flaky),
        }
        try:
            with args.history.open("a+b") as history:
                # Do not join a new JSON record to a partially written one.
                if history.tell():
                    history.seek(-1, os.SEEK_END)
                    if history.read(1) != b"\n":
                        raise ValueError("existing history must end with a newline")
                history.write((json.dumps(summary) + "\n").encode("utf-8"))
        except (OSError, ValueError) as exc:
            print(f"error: could not append history {args.history}: {exc}", file=sys.stderr)
            return 2

    if args.fail_on_flaky and flaky:
        return 1
    if args.max_flaky is not None and len(flaky) > args.max_flaky:
        if not args.quiet:
            print(
                f"error: {len(flaky)} flaky test(s) exceed --max-flaky budget of {args.max_flaky}",
                file=sys.stderr,
            )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
