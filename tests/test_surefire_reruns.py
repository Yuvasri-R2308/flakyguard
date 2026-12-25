import gzip
import json
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from flakyguard.cli import main
from flakyguard.core import TestResult, analyze, parse_junit_xml, parse_report

SUREFIRE_EXAMPLE = Path(__file__).parents[1] / "examples" / "surefire-reruns.xml"


def test_surefire_example_counts_flaky_failure_and_error_reruns():
    results = parse_junit_xml(str(SUREFIRE_EXAMPLE))
    rows = {r["name"]: r for r in analyze(results, min_runs=2)}

    pay = rows["com.shop.PaymentTest::payWithTimeoutRetry"]
    assert (pay["passes"], pay["fails"], pay["retries"], pay["runs"]) == (1, 1, 1, 2)
    assert pay["flaky"] is True
    assert pay["flake_score"] == 1.0

    inv = rows["com.shop.PaymentTest::reserveInventoryAfterTransientError"]
    assert (inv["passes"], inv["fails"], inv["retries"], inv["runs"]) == (1, 1, 1, 2)
    assert inv["flaky"] is True

    always_fails = rows["com.shop.PaymentTest::captureAlwaysFails"]
    assert (always_fails["passes"], always_fails["fails"], always_fails["retries"]) == (0, 2, 1)
    assert always_fails["flaky"] is False

    coupon = rows["com.shop.PaymentTest::validateCoupon"]
    assert (coupon["passes"], coupon["fails"], coupon["retries"], coupon["runs"]) == (1, 0, 0, 1)
    assert coupon["flaky"] is False

    skipped = rows["com.shop.PaymentTest::legacyExport"]
    assert (skipped["skips"], skipped["runs"], skipped["retries"]) == (1, 0, 0)


def test_surefire_multiple_flaky_children_meets_default_min_runs(tmp_path):
    xml = tmp_path / "TEST-MultiRetry.xml"
    xml.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<testsuite xmlns="urn:maven:surefire" name="MultiRetry">
  <testcase classname="RetrySpec" name="flakyTwiceThenPass" time="1.5">
    <flakyFailure message="first attempt failed" time="0.4"/>
    <flakyError message="second attempt errored" time="not-a-number"/>
  </testcase>
  <testcase classname="RetrySpec" name="brokenOnAllReruns" time="2.0">
    <error message="initial boom"/>
    <rerunError message="rerun boom"/>
    <rerunFailure message="final boom" time="0.5"/>
  </testcase>
</testsuite>
""",
        encoding="utf-8",
    )

    results = parse_junit_xml(str(xml))
    assert results == [
        TestResult("RetrySpec::flakyTwiceThenPass", "failed", 0.4, retried=True),
        TestResult("RetrySpec::flakyTwiceThenPass", "failed", 0.0, retried=True),
        TestResult("RetrySpec::flakyTwiceThenPass", "passed", 1.5, retried=False),
        TestResult("RetrySpec::brokenOnAllReruns", "failed", 0.0, retried=True),
        TestResult("RetrySpec::brokenOnAllReruns", "failed", 0.5, retried=True),
        TestResult("RetrySpec::brokenOnAllReruns", "failed", 2.0, retried=False),
    ]

    rows = {r["name"]: r for r in analyze(results)}  # default min_runs=3
    flaky = rows["RetrySpec::flakyTwiceThenPass"]
    assert (flaky["passes"], flaky["fails"], flaky["retries"], flaky["runs"]) == (1, 2, 2, 3)
    assert flaky["flaky"] is True

    broken = rows["RetrySpec::brokenOnAllReruns"]
    assert (broken["passes"], broken["fails"], broken["retries"], broken["runs"]) == (0, 3, 2, 3)
    assert broken["flaky"] is False


def test_plain_junit_reports_are_unaffected(tmp_path):
    xml = tmp_path / "junit.xml"
    xml.write_text(
        """<?xml version="1.0"?>
<testsuite name="PlainSuite">
  <testcase classname="AuthTest" name="ok" time="0.3"/>
  <testcase classname="AuthTest" name="fail" time="0.7"><failure message="bad"/></testcase>
  <testcase classname="AuthTest" name="err" time="0.2"><error message="oops"/></testcase>
  <testcase classname="AuthTest" name="skip" time="0.0"><skipped/></testcase>
</testsuite>
""",
        encoding="utf-8",
    )
    results = parse_junit_xml(str(xml))
    assert results == [
        TestResult("AuthTest::ok", "passed", 0.3, retried=False),
        TestResult("AuthTest::fail", "failed", 0.7, retried=False),
        TestResult("AuthTest::err", "failed", 0.2, retried=False),
        TestResult("AuthTest::skip", "skipped", 0.0, retried=False),
    ]


def test_surefire_streaming_through_parse_report_gz_and_zip(tmp_path, monkeypatch):
    monkeypatch.setattr(
        ET,
        "parse",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("ET.parse must not be used")),
    )
    content = SUREFIRE_EXAMPLE.read_bytes()

    gz = tmp_path / "surefire.xml.gz"
    gz.write_bytes(gzip.compress(content))
    archive = tmp_path / "surefire.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("target/surefire-reports/TEST-OrderSuite.xml", content)

    expected = parse_junit_xml(str(SUREFIRE_EXAMPLE))
    assert parse_report(str(gz)) == expected
    assert parse_report(str(archive)) == expected


def test_cli_json_reports_surefire_retries(capsys):
    rc = main([str(SUREFIRE_EXAMPLE), "--min-runs", "2", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    names = {row["name"]: row for row in payload["flaky"]}
    assert set(names) == {
        "com.shop.PaymentTest::payWithTimeoutRetry",
        "com.shop.PaymentTest::reserveInventoryAfterTransientError",
    }
    assert names["com.shop.PaymentTest::payWithTimeoutRetry"]["retries"] == 1
    assert names["com.shop.PaymentTest::reserveInventoryAfterTransientError"]["retries"] == 1
