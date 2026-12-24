from pathlib import Path

from flakyguard.core import TestResult, analyze, flake_score, parse_junit_xml, parse_testng_xml

JUNIT = """<?xml version="1.0"?>
<testsuite name="suite">
  <testcase classname="LoginTest" name="validLogin" time="0.5"/>
  <testcase classname="LoginTest" name="flakyLogin" time="1.2">
    <failure message="timeout"/>
  </testcase>
  <testcase classname="LoginTest" name="skippedOne"><skipped/></testcase>
</testsuite>
"""

TESTNG = """<?xml version="1.0"?>
<testng-results>
  <suite name="Suite"><test name="Test"><class name="CheckoutTest">
    <test-method name="pay" status="PASS" duration-ms="800"/>
    <test-method name="setUp" status="PASS" duration-ms="10" is-config="true"/>
  </class></test></suite>
</testng-results>
"""


def test_parse_junit(tmp_path):
    p = tmp_path / "junit.xml"
    p.write_text(JUNIT)
    results = parse_junit_xml(str(p))
    assert [(r.name, r.status) for r in results] == [
        ("LoginTest::validLogin", "passed"),
        ("LoginTest::flakyLogin", "failed"),
        ("LoginTest::skippedOne", "skipped"),
    ]


def test_parse_testng_skips_config(tmp_path):
    p = tmp_path / "testng-results.xml"
    p.write_text(TESTNG)
    results = parse_testng_xml(str(p))
    assert len(results) == 1
    assert results[0].name == "CheckoutTest::pay" and results[0].status == "passed"


def test_testng_keeps_same_named_methods_in_different_classes_separate(tmp_path):
    p = tmp_path / "testng-results.xml"
    p.write_text("""<testng-results xmlns="urn:testng">
      <suite><test>
        <class name="CardTest"><test-method name="pay" status="PASS"/></class>
        <class name="CashTest"><test-method name="pay" status="FAIL"/></class>
      </test></suite>
    </testng-results>""")
    rows = analyze(parse_testng_xml(str(p)), min_runs=2)
    assert {(r["name"], r["passes"], r["fails"]) for r in rows} == {
        ("CardTest::pay", 1, 0),
        ("CashTest::pay", 0, 1),
    }


def test_testng_falls_back_to_method_name_without_a_class_name(tmp_path):
    p = tmp_path / "testng-results.xml"
    p.write_text('<testng-results><class><test-method name="pay" status="PASS"/></class></testng-results>')
    assert parse_testng_xml(str(p))[0].name == "pay"


def test_testng_retries_count_attempts_without_promoting_ordinary_skips():
    path = Path(__file__).parents[1] / "examples" / "testng-retries.xml"
    results = parse_testng_xml(str(path))
    rows = {r["name"]: r for r in analyze(results, min_runs=2)}
    assert set(rows) == {f"CheckoutTest::{name}" for name in ("pay", "refund", "cancel", "login")}
    pay = rows["CheckoutTest::pay"]
    assert (pay["passes"], pay["fails"], pay["skips"]) == (1, 1, 0)
    assert pay["flaky"] and pay["flake_score"] == 1.0
    assert pay["avg_duration"] == 1.0
    refund = rows["CheckoutTest::refund"]
    cancel = rows["CheckoutTest::cancel"]
    login = rows["CheckoutTest::login"]
    assert refund["fails"] == 2 and not refund["flaky"]
    assert cancel["skips"] == 1 and cancel["runs"] == 0
    assert login["runs"] == 1 and not login["flaky"]
    assert not any(r["flaky"] for r in analyze(results))  # default minimum is three


def test_flake_score():
    assert flake_score(10, 0) == 0.0
    assert flake_score(5, 5) == 1.0
    assert 0 < flake_score(9, 1) < 1


def test_analyze_flags_only_mixed_results():
    results = (
        [TestResult("stable", "passed")] * 5
        + [TestResult("flaky", "passed")] * 3
        + [TestResult("flaky", "failed")] * 2
        + [TestResult("broken", "failed")] * 5
    )
    report = {r["name"]: r for r in analyze(results)}
    assert report["flaky"]["flaky"] is True
    assert report["stable"]["flaky"] is False
    assert report["broken"]["flaky"] is False  # always failing is broken, not flaky


def test_parse_report_streams_large_junit_and_testng_reports(tmp_path, monkeypatch):
    import xml.etree.ElementTree as ET
    from flakyguard.core import parse_report

    monkeypatch.setattr(
        ET,
        "parse",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("ET.parse must not be used")),
    )

    # Large JUnit XML report (>5000 testcases across multiple suites, multi-MB)
    junit_path = tmp_path / "large-junit.xml"
    with junit_path.open("w", encoding="utf-8") as fh:
        fh.write('<?xml version="1.0"?>\n<testsuites>\n')
        for s in range(5):
            fh.write(f'  <testsuite name="suite-{s}">\n')
            for i in range(1200):
                idx = s * 1200 + i
                if idx % 300 == 0:
                    fh.write(
                        f'    <testcase classname="S{s}" name="t{idx}" time="0.25">'
                        f'<failure message="boom">{"x" * 256}</failure></testcase>\n'
                    )
                elif idx % 200 == 0:
                    fh.write(
                        f'    <testcase classname="S{s}" name="t{idx}" time="0.01"><skipped/></testcase>\n'
                    )
                else:
                    fh.write(
                        f'    <testcase classname="S{s}" name="t{idx}" time="0.05"/>\n'
                    )
            fh.write("  </testsuite>\n")
        fh.write("</testsuites>\n")

    junit_results = parse_report(str(junit_path))
    assert len(junit_results) == 6000
    assert junit_results[0].name == "S0::t0" and junit_results[0].status == "failed"
    assert junit_results[1].name == "S0::t1" and junit_results[1].status == "passed"
    assert junit_results[200].status == "skipped"

    # Large TestNG XML report
    testng_path = tmp_path / "large-testng.xml"
    with testng_path.open("w", encoding="utf-8") as fh:
        fh.write('<?xml version="1.0"?>\n<testng-results><suite name="S"><test name="T"><class name="C">\n')
        for i in range(2500):
            fh.write(f'  <test-method name="m{i}" status="PASS" duration-ms="10"/>\n')
        fh.write('  <test-method name="cfg" status="PASS" is-config="true" duration-ms="5"/>\n')
        fh.write("</class></test></suite></testng-results>\n")

    testng_results = parse_report(str(testng_path))
    assert len(testng_results) == 2500
    assert testng_results[0].name == "C::m0" and testng_results[0].status == "passed"


def test_parse_gzipped_junit_and_testng_reports(tmp_path):
    import gzip
    from flakyguard.core import parse_report

    junit_gz = tmp_path / "junit.xml.gz"
    junit_gz.write_bytes(gzip.compress(JUNIT.encode("utf-8")))
    junit_xml = tmp_path / "junit.xml"
    junit_xml.write_text(JUNIT, encoding="utf-8")
    assert parse_report(str(junit_gz)) == parse_report(str(junit_xml))

    testng_gz = tmp_path / "testng-results.xml.gz"
    testng_gz.write_bytes(gzip.compress(TESTNG.encode("utf-8")))
    testng_xml = tmp_path / "testng-results.xml"
    testng_xml.write_text(TESTNG, encoding="utf-8")
    assert parse_report(str(testng_gz)) == parse_report(str(testng_xml))


def test_parse_zip_archive_junit_testng_and_ignores_non_xml(tmp_path):
    import gzip
    import zipfile
    from flakyguard.core import parse_report

    archive = tmp_path / "ci-artifacts.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("nested/junit.xml", JUNIT)
        zf.writestr("reports/testng.xml.gz", gzip.compress(TESTNG.encode("utf-8")))
        zf.writestr("notes/README.txt", "not xml")
        zf.writestr("screenshots/fail.png", b"\x89PNG\r\n")
        zf.writestr("__MACOSX/._junit.xml", "<broken")

    results = parse_report(str(archive))
    assert [(r.name, r.status) for r in results] == [
        ("LoginTest::validLogin", "passed"),
        ("LoginTest::flakyLogin", "failed"),
        ("LoginTest::skippedOne", "skipped"),
        ("CheckoutTest::pay", "passed"),
    ]


def test_parse_zip_with_only_non_xml_returns_empty(tmp_path):
    import zipfile
    from flakyguard.core import parse_report

    archive = tmp_path / "logs.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("console.log", "build ok")
    assert parse_report(str(archive)) == []
