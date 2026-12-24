"""Synthetic MSTest TRX formats; no .NET runtime needed."""
import gzip
import json
from pathlib import Path
import zipfile

import pytest

from flakyguard.cli import main
from flakyguard.core import TestResult, parse_report


SAMPLE = Path(__file__).with_name("sample.trx")
EXPECTED = [
    TestResult("Sample.First::Ready", "passed", 1.2345678),
    TestResult("Fails", "failed", 0.001),
    TestResult("Pending", "skipped", 0.0),
    TestResult("Slow", "failed", 93784.5),
    TestResult("InvalidDuration", "passed", 0.0),
    TestResult("Sample.Second::Ready", "passed", 0.25),
]


def test_trx_names_outcomes_and_durations():
    assert parse_report(str(SAMPLE)) == EXPECTED


@pytest.mark.parametrize("outcome,status", [
    ("Error", "failed"), ("PassedButRunAborted", "passed"),
    ("Inconclusive", "skipped"), ("Aborted", "skipped"),
    ("NotRunnable", "skipped"), ("", "skipped"), ("Unknown", "skipped"),
])
def test_trx_outcomes_without_namespace(tmp_path, outcome, status):
    path = tmp_path / "run.trx"
    path.write_text(f'<TestRun><Results><UnitTestResult testName="Case" outcome="{outcome}" duration="00:00:00"/></Results></TestRun>')
    assert parse_report(str(path)) == [TestResult("Case", status)]


def test_trx_data_rows_do_not_count_aggregate_and_child(tmp_path):
    path = tmp_path / "run.trx"
    path.write_text('<TestRun><Results><UnitTestResult testName="Case" outcome="Failed"><InnerResults><UnitTestResult testName="row" outcome="Passed"/></InnerResults></UnitTestResult></Results></TestRun>')
    assert parse_report(str(path)) == [TestResult("Case", "failed")]


def test_trx_archive(tmp_path):
    compressed = tmp_path / "run.trx.gz"
    compressed.write_bytes(gzip.compress(SAMPLE.read_bytes()))
    assert parse_report(str(compressed)) == EXPECTED
    archive = tmp_path / "report.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("a.trx", SAMPLE.read_bytes())
        bundle.writestr("b.trx.gz", compressed.read_bytes())
        bundle.writestr("__MACOSX/ignore.trx", b"not XML")
    assert parse_report(str(archive)) == EXPECTED * 2


def test_trx_compare_three_runs_through_directory_cli(tmp_path, capsys):
    report = SAMPLE.read_text(encoding="utf-8")
    (tmp_path / "1.trx").write_text(report, encoding="utf-8")
    # Execution/test IDs may differ; class + test name should still match.
    (tmp_path / "2.trx").write_text(report.replace('outcome="Passed" duration="00:00:01.2345678"', 'outcome="Failed" duration="00:00:01.2345678"').replace('10000000-', '20000000-'), encoding="utf-8")
    (tmp_path / "3.trx.gz").write_bytes(gzip.compress(report.encode()))
    assert main([str(tmp_path), "--json", "--fail-on-flaky"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert [r["name"] for r in data["flaky"]] == ["Sample.First::Ready"]
    assert data["flaky"][0]["passes"] == 2
    assert data["flaky"][0]["fails"] == 1

@pytest.mark.parametrize("duration", ["-00:00:00.1", "00:60:00", "24:00:00", "00:00:60", "00:00:00.12345678", "9" * 400 + ".00:00:00"])
def test_trx_invalid_duration_is_zero(tmp_path, duration):
    path = tmp_path / "run.trx"
    path.write_text(f'<TestRun><Results><UnitTestResult testName="Case" outcome="Passed" duration="{duration}"/></Results></TestRun>')
    assert parse_report(str(path)) == [TestResult("Case", "passed")]


def test_trx_can_be_mixed_with_other_xml_formats(tmp_path, capsys):
    junit = tmp_path / "run.xml"
    junit.write_text('<testsuite><testcase classname="Sample.First" name="Ready"><failure/></testcase></testsuite>')
    assert main([str(SAMPLE), str(junit), "--min-runs", "2", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [r["name"] for r in data["flaky"]] == ["Sample.First::Ready"]
