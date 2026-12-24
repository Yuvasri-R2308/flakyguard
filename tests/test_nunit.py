import gzip
import json
from pathlib import Path
import xml.etree.ElementTree as ET
import zipfile

import pytest

from flakyguard import parse_nunit_xml
from flakyguard.cli import main
from flakyguard.core import TestResult, parse_report


SAMPLE = Path(__file__).parents[1] / "examples" / "nunit-report.xml"
EXPECTED = [
    TestResult("Example.Tests.CheckoutTests.Pay(1)", "passed", 0.15),
    TestResult("Example.Tests.CheckoutTests.Pay(2)", "failed", 0.30),
    TestResult("Example.Tests.CheckoutTests.Refund", "skipped", 0.0),
    TestResult("Example.Tests.CheckoutTests.Cancel", "skipped", 0.0),
]


def test_nunit_sample_detected_by_root():
    assert parse_report(str(SAMPLE)) == EXPECTED
    assert parse_nunit_xml(str(SAMPLE)) == EXPECTED


def test_nunit_namespaced_gzip_report(tmp_path, monkeypatch):
    body = SAMPLE.read_text(encoding="utf-8").replace(
        '<test-run ', '<test-run xmlns="urn:nunit" ', 1
    )
    path = tmp_path / "nunit.xml.gz"
    path.write_bytes(gzip.compress(body.encode("utf-8")))

    def fail_parse(*args, **kwargs):
        raise AssertionError("NUnit must use streaming iterparse")

    monkeypatch.setattr(ET, "parse", fail_parse)
    assert parse_report(str(path)) == EXPECTED


def test_nunit_name_fallbacks_keep_classes_and_parameters_distinct(tmp_path):
    path = tmp_path / "nunit.xml"
    path.write_text("""<test-run><test-suite>
      <test-case classname="CardTest" name="Pay(1)" methodname="Pay" result="Passed"/>
      <test-case classname="CashTest" name="Pay(1)" methodname="Pay" result="Failed"/>
      <test-case name="Pay(2)" result="Passed"/>
      <test-case fullname="Custom.Name" name="DisplayName" result="Passed"/>
    </test-suite></test-run>""", encoding="utf-8")
    assert parse_report(str(path)) == [
        TestResult("CardTest::Pay(1)", "passed"),
        TestResult("CashTest::Pay(1)", "failed"),
        TestResult("Pay(2)", "passed"),
        TestResult("Custom.Name", "passed"),
    ]


@pytest.mark.parametrize("attributes, status", [
    ('result="Failed" label="Error"', "failed"),
    ('result="Failed" label="Invalid"', "failed"),
    ('result="Skipped" label="Explicit"', "skipped"),
    ('result="Inconclusive"', "skipped"),
    ('result="Unexpected"', "skipped"),
    ('', "skipped"),
])
def test_nunit_results_never_infer_a_pass(tmp_path, attributes, status):
    path = tmp_path / "nunit.xml"
    path.write_text(f'<test-run><test-case name="t" {attributes}/></test-run>')
    assert parse_report(str(path)) == [TestResult("t", status)]


@pytest.mark.parametrize("duration", ["", "bad", "NaN", "Infinity", "-1"])
def test_nunit_invalid_duration_defaults_to_zero(tmp_path, duration):
    path = tmp_path / "nunit.xml"
    path.write_text(
        f'<test-run><test-case name="t" result="Passed" duration="{duration}"/></test-run>'
    )
    assert parse_report(str(path)) == [TestResult("t", "passed", 0.0)]


def test_nunit_cli_flags_only_the_case_that_flips(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    second = tmp_path / "second.xml"
    third = tmp_path / "third.xml"
    tree = ET.parse(SAMPLE)
    case = next(c for c in tree.iter("test-case") if c.get("name") == "Pay(2)")
    case.set("result", "Passed")
    case.set("id", "1-9999")  # IDs may differ between runs.
    case.remove(case.find("failure"))
    tree.getroot().set("passed", "2")
    tree.getroot().set("failed", "0")
    tree.getroot().set("result", "Passed")
    for suite in tree.iter("test-suite"):
        suite.set("result", "Passed")
    tree.write(second, encoding="utf-8")
    tree.write(third, encoding="utf-8")

    assert main([str(SAMPLE), str(second), str(third), "--json", "--fail-on-flaky"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert len(result["flaky"]) == 1
    row = result["flaky"][0]
    assert row["name"] == "Example.Tests.CheckoutTests.Pay(2)"
    assert (row["passes"], row["fails"], row["skips"], row["runs"]) == (2, 1, 0, 3)
    assert row["avg_duration"] == 0.3
    assert len(result["all"]) == 4


def test_nunit_cli_rejects_truncated_xml(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "broken.xml"
    path.write_text('<test-run><test-case name="t" result="Passed"/>')
    assert main([str(path), "--json"]) == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert "could not parse XML report" in captured.err


def test_nunit_zip_dispatches_plain_gzip_and_other_xml_formats(tmp_path):
    archive = tmp_path / "reports.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("a-nunit.xml", SAMPLE.read_bytes())
        bundle.writestr("b-nunit.xml.gz", gzip.compress(SAMPLE.read_bytes()))
        bundle.writestr(
            "c-junit.xml",
            '<testsuite><testcase classname="Other" name="test" time="0.1"/></testsuite>',
        )
    assert parse_report(str(archive)) == EXPECTED * 2 + [
        TestResult("Other::test", "passed", 0.1),
    ]
