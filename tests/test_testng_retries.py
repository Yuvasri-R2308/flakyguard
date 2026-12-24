import csv
import io
import json
from pathlib import Path

from flakyguard.cli import main, render_markdown
from flakyguard.core import TestResult, analyze, explain_flaky_test, parse_testng_xml
from flakyguard.html_report import render_report

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def test_parse_testng_marks_retried_attempts_and_counts_retries(tmp_path: Path):
    testng = EXAMPLES / "testng-retries.xml"
    results = parse_testng_xml(str(testng))
    by_name: dict[str, list[TestResult]] = {}
    for res in results:
        by_name.setdefault(res.name, []).append(res)

    assert [r.retried for r in by_name["CheckoutTest::pay"]] == [True, False]
    assert [r.retried for r in by_name["CheckoutTest::refund"]] == [True, False]
    assert [r.retried for r in by_name["CheckoutTest::cancel"]] == [False]
    assert [r.retried for r in by_name["CheckoutTest::login"]] == [False]

    multi = tmp_path / "multi-retry.xml"
    multi.write_text(
        '<testng-results><suite name="S"><test name="T">'
        '<class name="com.example.ShopTest">'
        '<test-method name="checkout" status="SKIP" retried="true" duration-ms="100"/>'
        '<test-method name="checkout" status="SKIP" retried="true" duration-ms="150"/>'
        '<test-method name="checkout" status="PASS" duration-ms="200"/>'
        "</class></test></suite></testng-results>",
        encoding="utf-8",
    )
    rows = {row["name"]: row for row in analyze(parse_testng_xml(str(multi)))}
    checkout = rows["com.example.ShopTest::checkout"]
    assert checkout["retries"] == 2
    assert checkout["passes"] == 1
    assert checkout["fails"] == 2
    assert checkout["flaky"] is True


def test_analyze_retries_default_zero_for_unretried_results():
    rows = analyze([
        TestResult("a", "passed", 0.1),
        TestResult("a", "failed", 0.2),
        TestResult("a", "passed", 0.1),
    ])
    assert rows[0]["retries"] == 0


def test_explain_flaky_test_includes_retry_count_only_when_positive():
    with_retries = explain_flaky_test(
        {
            "name": "pay",
            "passes": 2,
            "fails": 1,
            "retries": 2,
            "runs": 3,
            "flake_score": 0.9183,
            "flaky": True,
        }
    )
    assert "Retries: 2" in with_retries

    without_retries = explain_flaky_test(
        {
            "name": "pay",
            "passes": 2,
            "fails": 1,
            "retries": 0,
            "runs": 3,
            "flake_score": 0.9183,
            "flaky": True,
        }
    )
    assert "Retries:" not in without_retries


def test_cli_surfaces_retries_in_table_markdown_csv_html_json_and_ctrf(tmp_path: Path, capsys):
    testng = tmp_path / "testng-flaky.xml"
    testng.write_text(
        '<testng-results><suite name="S"><test name="T">'
        '<class name="com.example.RetrySuite">'
        '<test-method name="pay" status="SKIP" retried="true" duration-ms="100"/>'
        '<test-method name="pay" status="SKIP" retried="true" duration-ms="120"/>'
        '<test-method name="pay" status="PASS" duration-ms="200"/>'
        "</class></test></suite></testng-results>",
        encoding="utf-8",
    )

    assert main([str(testng), "--explain", "--no-color"]) == 0
    table_out = capsys.readouterr().out
    assert "RETRY" in table_out
    assert "Retries: 2" in table_out

    assert main([str(testng), "--markdown"]) == 0
    md_out = capsys.readouterr().out
    assert "| Score | Pass | Fail | Retries | Avg duration | Test |" in md_out
    assert "| 2 |" in md_out

    assert main([str(testng), "--csv"]) == 0
    csv_rows = list(csv.reader(io.StringIO(capsys.readouterr().out)))
    assert csv_rows[0] == ["flake_score", "passes", "fails", "skips", "runs", "retries", "test"]
    assert csv_rows[1][5] == "2"

    html_file = tmp_path / "report.html"
    assert main([str(testng), "--html", str(html_file)]) == 0
    html = html_file.read_text(encoding="utf-8")
    assert '<th scope="col">Retries</th>' in html
    assert "<td>2</td>" in html

    assert main([str(testng), "--json", "--explain"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["flaky"][0]["retries"] == 2
    assert payload["flaky"][0]["explanation"]["retries"] == 2

    assert main([str(testng), "--ctrf"]) == 0
    ctrf = json.loads(capsys.readouterr().out)
    assert ctrf["results"]["extra"]["flakyguard.history"]["tests"][0]["retries"] == 2


def test_render_helpers_omit_retry_column_when_zero():
    row = {
        "name": "t1",
        "passes": 2,
        "fails": 1,
        "skips": 0,
        "runs": 3,
        "retries": 0,
        "flake_score": 0.9183,
        "flaky": True,
        "avg_duration": 0.5,
    }
    md = render_markdown([row])
    assert "Retries" not in md
    html = render_report([row], 1)
    assert "Retries" not in html
