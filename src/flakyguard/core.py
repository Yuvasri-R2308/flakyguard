from __future__ import annotations

from contextlib import contextmanager
import gzip
import hashlib
import json
import math
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import zipfile


@dataclass(frozen=True)
class TestResult:
    __test__ = False
    name: str
    status: str  # passed | failed | skipped
    duration: float = 0.0
    retried: bool = False


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


@contextmanager
def _open_report(path: str):
    """Open plain XML or gzip-compressed XML (.xml.gz) as a binary stream."""
    with open(path, "rb") as raw:
        magic = raw.read(2)
        raw.seek(0)
        if magic == b"\x1f\x8b" or str(path).lower().endswith(".gz"):
            with gzip.GzipFile(fileobj=raw, mode="rb") as gz:
                yield gz
            return
        yield raw


def _parse_junit_time(elem: ET.Element) -> float:
    try:
        return float(elem.get("time", 0) or 0)
    except ValueError:
        return 0.0


def _parse_junit_iter(iterator, *, initial_stack: list[ET.Element] | None = None) -> list[TestResult]:
    """Stream JUnit ``<testcase>`` elements from an ``ET.iterparse`` start/end iterator."""
    results: list[TestResult] = []
    stack: list[ET.Element] = list(initial_stack or ())
    for event, elem in iterator:
        if event == "start":
            stack.append(elem)
            continue
        if stack:
            stack.pop()
        if _local(elem.tag) != "testcase":
            continue
        name = elem.get("name", "unknown")
        classname = elem.get("classname", "")
        full = f"{classname}::{name}" if classname else name
        status = "passed"
        retry_durations: list[float] = []
        for child in elem:
            tag = _local(child.tag)
            if tag in ("failure", "error"):
                status = "failed"
            elif tag == "skipped":
                status = "skipped"
            elif tag in ("flakyFailure", "flakyError", "rerunFailure", "rerunError"):
                retry_durations.append(_parse_junit_time(child))
        duration = _parse_junit_time(elem)
        for retry_duration in retry_durations:
            results.append(TestResult(full, "failed", retry_duration, retried=True))
        results.append(TestResult(full, status, duration))
        elem.clear()
        parent = stack[-1] if stack else None
        if parent is not None:
            parent.remove(elem)
    return results


def _parse_testng_iter(iterator) -> list[TestResult]:
    """Stream TestNG ``<test-method>`` elements from an ``ET.iterparse`` start/end iterator."""
    results: list[TestResult] = []
    classname = ""
    parent = None
    for event, method in iterator:
        tag = _local(method.tag)
        if tag == "class":
            classname = method.get("name", "") if event == "start" else ""
        if event != "start" or tag != "test-method":
            continue
        if method.get("is-config") == "true":
            method.clear()
            if parent is not None:
                parent.remove(method)
            continue
        name = method.get("name", "unknown")
        if classname:
            name = f"{classname}::{name}"
        outcome = (method.get("status") or "").upper()
        # TestNG reports unsuccessful attempts that will be retried as SKIP.
        retried = (method.get("retried") or "").lower() == "true"
        if outcome == "SKIP" and retried:
            outcome = "FAIL"
        status = {"PASS": "passed", "FAIL": "failed", "SKIP": "skipped"}.get(outcome, "skipped")
        try:
            duration = float(method.get("duration-ms", 0) or 0) / 1000.0
        except ValueError:
            duration = 0.0
        results.append(TestResult(name, status, duration, retried=retried))
        method.clear()
        if parent is not None:
            parent.remove(method)
    return results


def _trx_duration(value: str) -> float:
    """Convert the TRX TimeSpan format ([days.]hh:mm:ss[.fraction]) to seconds."""
    match = re.fullmatch(r"(?:(\d+)\.)?(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,7}))?", value)
    if not match:
        return 0.0
    days, hours, minutes, seconds, fraction = match.groups()
    try:
        hour, minute, second = int(hours), int(minutes), int(seconds)
        if hour >= 24 or minute >= 60 or second >= 60:
            return 0.0
        return (
            int(days or 0) * 86400 + hour * 3600 + minute * 60
            + second + float("0." + (fraction or "0"))
        )
    except (ValueError, OverflowError):
        return 0.0


def _parse_trx_iter(iterator, root: ET.Element) -> list[TestResult]:
    """Read TRX results and resolve class names from the later test definitions."""
    results: list[tuple[str, TestResult]] = []
    classes: dict[str, str] = {}
    stack = [root]
    for event, elem in iterator:
        if event == "start":
            stack.append(elem)
            continue
        stack.pop()
        tag = _local(elem.tag)
        parent = stack[-1] if stack else None
        # A data-driven aggregate may already include its inner rows.
        # Count the top-level result once, not both aggregate and children.
        if tag == "UnitTestResult" and len(stack) == 2 and _local(parent.tag) == "Results":
            outcome = (elem.get("outcome") or "").lower()
            if outcome in ("passed", "passedbutrunaborted"):
                status = "passed"
            elif outcome in ("failed", "error", "timeout"):
                status = "failed"
            else:
                status = "skipped"
            results.append((
                elem.get("testId", ""),
                TestResult(elem.get("testName") or "unknown", status,
                           _trx_duration(elem.get("duration", ""))),
            ))
            elem.clear()
            parent.remove(elem)
        elif tag == "UnitTest" and len(stack) == 2 and _local(parent.tag) == "TestDefinitions":
            method = next((child for child in elem if _local(child.tag) == "TestMethod"), None)
            test_id = elem.get("id")
            class_name = method.get("className") if method is not None else None
            if test_id and class_name:
                classes[test_id] = class_name
            elem.clear()
            parent.remove(elem)
    return [
        TestResult(
            f"{classes[test_id]}::{result.name}" if test_id in classes else result.name,
            result.status, result.duration,
        )
        for test_id, result in results
    ]


def _parse_nunit_iter(iterator, *, initial_stack: list[ET.Element] | None = None) -> list[TestResult]:
    """Stream NUnit 3-format XML, retaining individual parameterized cases."""
    results: list[TestResult] = []
    stack: list[ET.Element] = list(initial_stack or ())
    for event, case in iterator:
        if event == "start":
            stack.append(case)
            continue
        stack.pop()
        if _local(case.tag) != "test-case":
            continue
        # Full names include the fixture, method and parameterized case name.
        # NUnit's numeric IDs describe a single run, not a stable identity.
        name = case.get("fullname")
        if not name:
            name = case.get("name") or "unknown"
            classname = case.get("classname")
            if classname:
                name = f"{classname}::{name}"
        # Inconclusive and unknown outcomes are not evidence of pass or fail.
        status = {"Passed": "passed", "Failed": "failed"}.get(
            case.get("result"), "skipped"
        )
        try:
            duration = float(case.get("duration") or 0)
        except ValueError:
            duration = 0.0
        if not math.isfinite(duration) or duration < 0:
            duration = 0.0
        results.append(TestResult(name, status, duration))
        case.clear()
        parent = stack[-1] if stack else None
        if parent is not None:
            parent.remove(case)
    return results


def parse_nunit_xml(path: str) -> list[TestResult]:
    """Parse an NUnit 3-format XML report."""
    with _open_report(path) as fh:
        return _parse_nunit_iter(ET.iterparse(fh, events=("start", "end")))


def _parse_xml_stream(fh) -> list[TestResult]:
    """Detect JUnit, TestNG, NUnit or TRX by root tag and stream-parse the remaining events."""
    iterator = ET.iterparse(fh, events=("start", "end"))
    for event, elem in iterator:
        if event == "start":
            if _local(elem.tag) == "testng-results":
                return _parse_testng_iter(iterator)
            if _local(elem.tag) == "TestRun":
                return _parse_trx_iter(iterator, elem)
            if _local(elem.tag) == "test-run":
                return _parse_nunit_iter(iterator, initial_stack=[elem])
            return _parse_junit_iter(iterator, initial_stack=[elem])
    return []


def parse_junit_xml(path: str) -> list[TestResult]:
    """Parse a JUnit XML report (Surefire, pytest, Jest, Go, ...)."""
    with _open_report(path) as fh:
        return _parse_junit_iter(ET.iterparse(fh, events=("start", "end")))


def parse_testng_xml(path: str) -> list[TestResult]:
    """Parse a TestNG testng-results.xml report."""
    with _open_report(path) as fh:
        return _parse_testng_iter(ET.iterparse(fh, events=("start", "end")))


class AllureParseError(ValueError):
    """An invalid Allure result, including the filename within its run."""


def _allure_result(data: dict) -> TestResult:
    if not isinstance(data, dict):
        raise ValueError("expected a test result object")
    name = data.get("fullName") or data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("expected a test name")

    # analyze() groups by name. Distinguish parameter sets without printing
    # potentially hidden values or depending on their order in the report.
    params = []
    for param in data.get("parameters") or []:
        if not isinstance(param, dict) or "name" not in param or "value" not in param:
            raise ValueError("expected a parameter name and value")
        if not param.get("excluded"):
            params.append((param["name"], param["value"]))
    if params:
        key = json.dumps(sorted(params)).encode()
        name += f"[{hashlib.sha256(key).hexdigest()[:12]}]"

    status = data.get("status")
    if status == "broken":
        status = "failed"
    elif status in ("unknown", None):
        status = "skipped"
    elif status not in ("passed", "failed", "skipped"):
        raise ValueError("invalid test status")

    start, stop = data.get("start"), data.get("stop")
    duration = 0.0
    if type(start) is int and type(stop) is int and stop >= start:
        duration = (stop - start) / 1000
    return TestResult(name, status, duration)


def parse_allure_json(path: str) -> list[TestResult]:
    """Read one Allure result file or a directory of results from one run."""
    source = Path(path)
    files = [source]
    if source.is_dir():
        files = sorted(p for p in source.glob("*-result.json") if p.is_file())
    results = []
    for file in files:
        try:
            results.append(_allure_result(json.loads(file.read_bytes())))
        except (ValueError, TypeError, OverflowError) as exc:
            raise AllureParseError(f"{file}: {exc}") from exc
    return results


def _is_zip_xml_member(filename: str) -> bool:
    """Return True if a zip entry is an XML/TRX or gzipped report and not metadata."""
    posix = PurePosixPath(filename)
    if "__MACOSX" in posix.parts or posix.name.startswith("._"):
        return False
    lower = posix.name.lower()
    return lower.endswith((".xml", ".xml.gz", ".trx", ".trx.gz"))


def parse_zip_reports(path: str) -> list[TestResult]:
    """Stream-parse JUnit, TestNG, NUnit and TRX reports stored inside a .zip archive."""
    results: list[TestResult] = []
    with zipfile.ZipFile(path, "r") as zf:
        for info in sorted(zf.infolist(), key=lambda i: i.filename):
            if info.is_dir() or not _is_zip_xml_member(info.filename):
                continue
            with zf.open(info, "r") as member:
                if info.filename.lower().endswith(".gz"):
                    with gzip.GzipFile(fileobj=member, mode="rb") as gz:
                        results.extend(_parse_xml_stream(gz))
                else:
                    results.extend(_parse_xml_stream(member))
    return results


def parse_report(path: str) -> list[TestResult]:
    """Recognize Allure result paths, .zip archives, then detect report format by root tag."""
    if str(path).endswith("-result.json") or Path(path).is_dir():
        return parse_allure_json(path)
    if str(path).lower().endswith(".zip") or zipfile.is_zipfile(path):
        return parse_zip_reports(path)
    with _open_report(path) as fh:
        return _parse_xml_stream(fh)


def flake_score(passes: int, fails: int) -> float:
    """0 = stable, 1 = coin flip. Entropy of the pass/fail split."""
    total = passes + fails
    if total == 0 or passes == 0 or fails == 0:
        return 0.0
    p = passes / total
    return -(p * math.log2(p) + (1 - p) * math.log2(1 - p))


def analyze(results: list[TestResult], min_runs: int = 3) -> list[dict]:
    """Rank tests by flakiness across repeated runs.

    A test is flaky only if it both passed and failed across runs.
    Returns dicts sorted by flake score, worst first.
    """
    by_name: dict[str, list[TestResult]] = defaultdict(list)
    for r in results:
        by_name[r.name].append(r)

    report = []
    for name, runs in by_name.items():
        passes = sum(r.status == "passed" for r in runs)
        fails = sum(r.status == "failed" for r in runs)
        skips = sum(r.status == "skipped" for r in runs)
        retries = sum(r.retried for r in runs)
        total = passes + fails
        report.append(
            {
                "name": name,
                "runs": total,
                "passes": passes,
                "fails": fails,
                "skips": skips,
                "retries": retries,
                "flake_score": round(flake_score(passes, fails), 4),
                "flaky": passes > 0 and fails > 0 and total >= min_runs,
                "avg_duration": round(
                    sum(r.duration for r in runs) / len(runs), 3
                ) if runs else 0.0,
            }
        )
    return sorted(report, key=lambda d: (-d["flake_score"], -d["fails"], d["name"]))


def explain_flaky_test(row: dict, total_reports: int = 0) -> str:
    """Return a plain wording explanation of why a test was flagged flaky and its score calculation inputs."""
    passes = row["passes"]
    fails = row["fails"]
    retries = row.get("retries", 0)
    runs = row["runs"]
    score = row["flake_score"]
    p = passes / runs if runs > 0 else 0.0

    reports_info = f" across {total_reports} report(s)" if total_reports > 0 else ""
    retries_info = f" | Retries: {retries}" if retries > 0 else ""
    lines = [
        f"  Explanation for {row['name']}:",
        f"    • Pass count: {passes} | Fail count: {fails}{retries_info} | Total runs seen: {runs}{reports_info}",
        f"    • Score calculation inputs: pass_rate (p) = {passes}/{runs} = {p:.4f}",
        f"    • Flaky score formula: Shannon entropy -(p * log2(p) + (1 - p) * log2(1 - p)) = {score:.4f}",
    ]
    if row.get("flaky"):
        lines.append(
            f"    • Reason: Flagged flaky because test has both passes ({passes}) and fails ({fails}) across {runs} runs."
        )
    else:
        lines.append("    • Reason: Not flagged as flaky.")
    return "\n".join(lines)
