import csv
import io
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from flakyguard.cli import main
from flakyguard.core import TestResult

RUNS = [
    # run 1: coin fails, mostly passes
    """<?xml version="1.0"?>
<testsuite name="suite">
  <testcase classname="S" name="coin"><failure message="boom"/></testcase>
  <testcase classname="S" name="mostly"/>
  <testcase classname="S" name="stable"/>
</testsuite>
""",
    # run 2: coin passes, mostly passes
    """<?xml version="1.0"?>
<testsuite name="suite">
  <testcase classname="S" name="coin"/>
  <testcase classname="S" name="mostly"/>
  <testcase classname="S" name="stable"/>
</testsuite>
""",
    # run 3: coin fails, mostly passes
    """<?xml version="1.0"?>
<testsuite name="suite">
  <testcase classname="S" name="coin"><failure message="boom"/></testcase>
  <testcase classname="S" name="mostly"/>
  <testcase classname="S" name="stable"/>
</testsuite>
""",
    # run 4: coin passes, mostly fails
    """<?xml version="1.0"?>
<testsuite name="suite">
  <testcase classname="S" name="coin"/>
  <testcase classname="S" name="mostly"><failure message="boom"/></testcase>
  <testcase classname="S" name="stable"/>
</testsuite>
""",
]


def write_reports(tmp_path):
    paths = []
    for i, body in enumerate(RUNS):
        p = tmp_path / f"run{i}.xml"
        p.write_text(body)
        paths.append(str(p))
    return paths


def test_warns_only_when_a_test_is_skipped_in_every_report(tmp_path, capsys):
    always = '<testcase name="always"><skipped/></testcase>'
    sometimes = '<testcase name="sometimes"><skipped/></testcase>'
    missing = '<testcase name="missing"><skipped/></testcase>'
    first = tmp_path / "first.xml"
    second = tmp_path / "second.xml"
    first.write_text(f"<testsuite>{always}{sometimes}{missing}{missing}</testsuite>")
    second.write_text(f'<testsuite>{always}<testcase name="sometimes"/></testsuite>')

    assert main([str(first), str(second), "--json", "--fail-on-flaky"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["flaky"] == []
    assert "always" in captured.err
    assert "skipped in all 2 reports" in captured.err
    assert "sometimes" not in captured.err
    assert "missing" not in captured.err

    assert main([str(first), str(second), "--exclude", "^always$"]) == 0
    assert capsys.readouterr().err == ""


def test_table_shows_average_seconds_without_changing_json(monkeypatch, capsys):
    records = [TestResult("slow", "failed", 1.234)] + [TestResult("slow", "passed", 1.234)] * 2
    monkeypatch.setattr("flakyguard.cli.parse_report", lambda path: records)
    assert main(["report.xml"]) == 0
    header, row = capsys.readouterr().out.splitlines()[:2]
    assert header.index("AVG") == row.index("1.23s")
    assert header.index("TEST") == row.index("slow")
    assert main(["report.xml", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["flaky"][0]["avg_duration"] == 1.234
def test_version_uses_package_metadata_without_reports(monkeypatch, capsys):
    monkeypatch.setattr("flakyguard.cli.version", lambda name: "2.3.4")
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out == "flakyguard 2.3.4\n"


def test_quiet_prints_only_flagged_names_and_summary(tmp_path, capsys):
    paths = write_reports(tmp_path)
    assert main([*paths, "--quiet", "--show-all", "--explain", "--fail-on-flaky"]) == 1
    captured = capsys.readouterr()
    assert captured.out == "S::coin\nS::mostly\n2 flaky test(s) out of 3 tracked.\n"
    assert captured.err == ""

    assert main([*paths, "--quiet", "--top", "1", "--max-flaky", "1"]) == 1
    captured = capsys.readouterr()
    assert captured.out == "S::coin\nShowing top 1 of 2 flaky test(s) out of 3 tracked.\n"
    assert captured.err == ""


def test_quiet_output_file_preserves_gate_status_without_console_output(tmp_path, capsys):
    paths = write_reports(tmp_path)
    target = tmp_path / "report.txt"
    assert main([*paths, "--quiet", "--output", str(target), "--fail-on-flaky"]) == 1
    assert target.read_text(encoding="utf-8") == "S::coin\nS::mostly\n2 flaky test(s) out of 3 tracked.\n"
    assert capsys.readouterr() == ("", "")


def test_quiet_with_no_flaky_tests_and_skips(tmp_path, capsys):
    report = tmp_path / "skipped.xml"
    report.write_text('<testsuite><testcase name="always"><skipped/></testcase></testsuite>')
    assert main([str(report), "--quiet"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "No flaky tests found across 1 report(s).\n"
    assert captured.err == ""


def test_quiet_preserves_json_and_input_errors(tmp_path, capsys):
    paths = write_reports(tmp_path)
    assert main([*paths, "--json"]) == 0
    report = capsys.readouterr().out
    assert main([*paths, "--json", "--quiet"]) == 0
    assert capsys.readouterr().out == report

    assert main([str(tmp_path / "missing.xml"), "--quiet"]) == 2
    assert "report file not found" in capsys.readouterr().err


def test_top_limits_table_rows(tmp_path, capsys):
    paths = write_reports(tmp_path)
    assert main([*paths, "--top", "1"]) == 0
    out = capsys.readouterr().out
    assert "S::coin" in out
    assert "S::mostly" not in out
    assert "Showing top 1 of 2 flaky test(s) out of 3 tracked." in out


def test_default_shows_all_flaky_tests(tmp_path, capsys):
    paths = write_reports(tmp_path)
    assert main(paths) == 0
    out = capsys.readouterr().out
    assert "S::coin" in out and "S::mostly" in out
    assert "2 flaky test(s) out of 3 tracked." in out


@pytest.mark.parametrize(
    ("threshold", "expected"),
    [
        ("0", ["S::coin", "S::mostly"]),
        ("0.5", ["S::coin", "S::mostly"]),
        ("0.8113", ["S::coin", "S::mostly"]),
        ("0.8114", ["S::coin"]),
        ("1", ["S::coin"]),
    ],
)
def test_min_score_filters_both_json_lists(tmp_path, capsys, threshold, expected):
    paths = write_reports(tmp_path)
    assert main([*paths, "--json"]) == 0
    baseline = json.loads(capsys.readouterr().out)

    assert main([*paths, "--json", "--min-score", threshold]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [row["name"] for row in payload["flaky"]] == expected
    assert payload["all"] == [
        row for row in baseline["all"] if row["flake_score"] >= float(threshold)
    ]


def test_min_score_filters_table_and_csv(tmp_path, capsys):
    paths = write_reports(tmp_path)
    args = [*paths, "--min-score", "0.9", "--top", "1", "--fail-on-flaky"]

    assert main(args) == 1
    out = capsys.readouterr().out
    assert "S::coin" in out and "S::mostly" not in out
    assert "1 flaky test(s) out of 3 tracked." in out

    assert main([*args, "--csv"]) == 1
    rows = list(csv.reader(capsys.readouterr().out.splitlines()))
    assert [row[-1] for row in rows] == ["test", "S::coin"]


def test_min_score_excludes_below_threshold_from_ci_gate(tmp_path, capsys):
    paths = write_reports(tmp_path)[1:]
    assert main([*paths, "--fail-on-flaky"]) == 1
    capsys.readouterr()

    assert main([*paths, "--fail-on-flaky", "--min-score", "1", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["flaky"] == []
    assert payload["all"] == []


@pytest.mark.parametrize("value", ["-0.1", "1.1", "nan", "inf", "-inf", "not-a-score"])
def test_min_score_rejects_invalid_values(capsys, value):
    with pytest.raises(SystemExit) as excinfo:
        main(["report.xml", f"--min-score={value}"])
    assert excinfo.value.code == 2
    error = capsys.readouterr().err
    assert "error:" in error and "--min-score" in error
    if value != "not-a-score":
        assert "between 0 and 1" in error


def test_top_keeps_full_json_output(tmp_path, capsys):
    paths = write_reports(tmp_path)
    assert main([*paths, "--top", "1", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [r["name"] for r in payload["flaky"]] == ["S::coin", "S::mostly"]
    assert len(payload["all"]) == 3


def test_top_zero_is_rejected(tmp_path, capsys):
    paths = write_reports(tmp_path)
    with pytest.raises(SystemExit) as excinfo:
        main([*paths, "--top", "0"])
    assert excinfo.value.code == 2
    assert "--top must be 1 or greater" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ([], ["beta", "gamma", "alpha"]),
        (["--sort", "score"], ["beta", "gamma", "alpha"]),
        (["--sort", "name"], ["alpha", "beta", "gamma"]),
        (["--sort", "fails"], ["gamma", "beta", "alpha"]),
    ],
)
def test_table_order(options, expected, monkeypatch, capsys):
    records = [
        TestResult(name, "failed" if i < fails else "passed")
        for name, fails in [("alpha", 1), ("beta", 2), ("gamma", 3)]
        for i in range(4)
    ]
    monkeypatch.setattr("flakyguard.cli.parse_report", lambda path: records)
    assert main(["report.xml", "--fail-on-flaky", *options]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[-1] for line in lines[1:4]] == expected

    assert main(["report.xml", "--json", *options]) == 0
    result = json.loads(capsys.readouterr().out)
    assert [row["name"] for row in result["flaky"]] == ["beta", "gamma", "alpha"]


def test_top_selects_by_score_before_sorting(tmp_path, capsys):
    paths = write_reports(tmp_path)
    assert main([*paths, "--top", "1", "--sort", "fails", "--fail-on-flaky"]) == 1
    out = capsys.readouterr().out
    assert "S::coin" in out and "S::mostly" not in out
    assert main([*paths, "--top", "1", "--sort", "fails", "--json"]) == 0
    assert [r["name"] for r in json.loads(capsys.readouterr().out)["flaky"]] == [
        "S::coin", "S::mostly"
    ]


def test_equal_failure_counts_keep_score_order(monkeypatch, capsys):
    records = [
        TestResult(name, "failed" if i == 0 else "passed")
        for name, runs in [("alpha", 5), ("beta", 3)]
        for i in range(runs)
    ]
    monkeypatch.setattr("flakyguard.cli.parse_report", lambda path: records)
    assert main(["report.xml", "--sort", "fails"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[-1] for line in lines[1:3]] == ["beta", "alpha"]


def test_sort_duration_orders_slowest_first_and_ties_by_score(monkeypatch, capsys):
    records = [
        # beta: score 1.0 (2 fails / 4 runs), avg_duration 1.5s
        *[TestResult("beta", "failed" if i < 2 else "passed", 1.5) for i in range(4)],
        # alpha: score ~0.9183 (2 fails / 3 runs), avg_duration 3.0s
        *[TestResult("alpha", "failed" if i < 2 else "passed", 3.0) for i in range(3)],
        # gamma: score ~0.8113 (1 fail / 4 runs), avg_duration 1.5s
        *[TestResult("gamma", "failed" if i == 0 else "passed", 1.5) for i in range(4)],
    ]
    monkeypatch.setattr("flakyguard.cli.parse_report", lambda path: records)

    assert main(["report.xml", "--sort", "duration"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[-1] for line in lines[1:4]] == ["alpha", "beta", "gamma"]

    assert main(["report.xml", "--top", "2", "--sort", "duration"]) == 0
    top_lines = capsys.readouterr().out.splitlines()
    # --top 2 selects the two highest flake scores (beta=1.0, alpha=0.9183) before sorting by duration
    assert [line.split()[-1] for line in top_lines[1:3]] == ["alpha", "beta"]

    assert main(["report.xml", "--sort", "duration", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [row["name"] for row in payload["flaky"]] == ["beta", "alpha", "gamma"]


def test_directory_reads_only_immediate_xml_files(tmp_path, capsys):
    paths = write_reports(tmp_path)
    (tmp_path / "ignored.txt").write_text("not XML")
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "bad.xml").write_text("not XML")
    (tmp_path / "folder.xml").mkdir()
    assert main([*paths, "--json"]) == 0
    expected = json.loads(capsys.readouterr().out)
    assert main([str(tmp_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == expected


def test_directory_and_explicit_file_count_individual_reports(tmp_path, capsys):
    folder = tmp_path / "reports"
    folder.mkdir()
    write_reports(folder)
    extra = tmp_path / "extra.xml"
    extra.write_text(RUNS[0])
    assert main([str(folder), str(extra), "--min-runs", "6"]) == 0
    assert "across 5 report(s)" in capsys.readouterr().out


def test_directory_without_xml_is_a_usage_error(tmp_path, capsys):
    (tmp_path / "notes.txt").touch()
    with pytest.raises(SystemExit) as exc:
        main([str(tmp_path)])
    assert exc.value.code == 2
    assert f"No XML reports found in {tmp_path}" in capsys.readouterr().err
def test_csv_preserves_score_order_and_exit_code(tmp_path, capsys):
    paths = write_reports(tmp_path)
    for path in tmp_path.glob("*.xml"):
        path.write_text(path.read_text().replace("coin", "coin,flip"))
    assert main([*paths, "--csv", "--fail-on-flaky", "--top", "1"]) == 1
    rows = list(csv.reader(capsys.readouterr().out.splitlines()))
    assert rows[0] == ["flake_score", "passes", "fails", "skips", "runs", "test"]
    assert rows[1] == ["1.0", "2", "2", "0", "4", "S::coin,flip"]
    assert [row[-1] for row in rows[1:]] == ["S::coin,flip", "S::mostly"]


def test_csv_empty_report_has_only_header(tmp_path, capsys):
    assert main([write_reports(tmp_path)[0], "--csv"]) == 0
    assert capsys.readouterr().out.splitlines() == ["flake_score,passes,fails,skips,runs,test"]


def test_csv_conflicts_with_json():
    with pytest.raises(SystemExit) as exc:
        main(["report.xml", "--json", "--csv"])
    assert exc.value.code == 2
def test_stdin_mixes_with_files(tmp_path, monkeypatch, capsys):
    paths = write_reports(tmp_path)
    assert main([*paths, "--json"]) == 0
    expected = json.loads(capsys.readouterr().out)
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(RUNS[0].encode())))
    assert main(["-", *paths[1:], "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == expected


def test_stdin_preserves_report_encoding(monkeypatch, capsys):
    report = (
        '<?xml version="1.0" encoding="ISO-8859-1"?>'
        '<testng-results><test-method name="café" status="PASS"/></testng-results>'
    )
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(report.encode("latin-1"))))
    assert main(["-", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["all"][0]["name"] == "café"


def test_stdin_malformed_report(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"<broken>")))
    assert main(["-"]) == 2
    assert "could not parse XML report -" in capsys.readouterr().err


def test_repeated_stdin_is_rejected(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["-", "-"])
    assert exc.value.code == 2
    assert "standard input (-) can only be read once" in capsys.readouterr().err


def test_missing_report_file_is_a_friendly_error(tmp_path, capsys):
    missing = tmp_path / "nope.xml"
    assert main([str(missing)]) == 2
    captured = capsys.readouterr()
    assert "Traceback" not in captured.err
    assert str(missing) in captured.err


def test_directory_as_report_is_a_friendly_error(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc: main([str(tmp_path)])
    captured = capsys.readouterr()
    assert "Traceback" not in captured.err
    assert str(tmp_path) in captured.err and exc.value.code == 2


def test_malformed_xml_report_is_a_friendly_error(tmp_path, capsys):
    bad = tmp_path / "bad.xml"
    bad.write_text("this is not xml")
    assert main([str(bad)]) == 2
    captured = capsys.readouterr()
    assert "Traceback" not in captured.err
    assert str(bad) in captured.err


def test_markdown_table_escapes_pipes_in_test_names(tmp_path, capsys):
    paths = write_reports(tmp_path)
    for path in tmp_path.glob("*.xml"):
        path.write_text(path.read_text().replace("coin", "coin|flip"))
    assert main([*paths, "--markdown", "--fail-on-flaky"]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "| Score | Pass | Fail | Avg duration | Test |"
    assert lines[1] == "| ---: | ---: | ---: | ---: | --- |"
    assert lines[2] == "| 1.0 | 2 | 2 | 0.00s | S::coin\\|flip |"
    assert lines[3].endswith("| S::mostly |")
    assert len(lines) == 4


def test_markdown_empty_report_has_header_and_separator(tmp_path, capsys):
    assert main([write_reports(tmp_path)[0], "--markdown"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "| Score | Pass | Fail | Avg duration | Test |",
        "| ---: | ---: | ---: | ---: | --- |",
    ]


def test_markdown_conflicts_with_json_and_csv():
    for other in ("--json", "--csv"):
        with pytest.raises(SystemExit) as exc:
            main(["report.xml", "--markdown", other])
        assert exc.value.code == 2


@pytest.mark.parametrize("value", ["0", "-1", "-5"])
def test_min_fails_rejects_values_below_one(capsys, value):
    with pytest.raises(SystemExit) as exc:
        main(["report.xml", "--min-fails", value])
    assert exc.value.code == 2
    assert "--min-fails must be 1 or greater" in capsys.readouterr().err


def test_min_fails_filters_table_json_csv_and_composes_with_min_score(tmp_path, capsys):
    paths = write_reports(tmp_path)

    # Boundary: --min-fails 1 keeps both S::coin (2 fails) and S::mostly (1 fail), drops S::stable (0)
    assert main([*paths, "--min-fails", "1", "--json"]) == 0
    payload1 = json.loads(capsys.readouterr().out)
    assert [r["name"] for r in payload1["flaky"]] == ["S::coin", "S::mostly"]
    assert [r["name"] for r in payload1["all"]] == ["S::coin", "S::mostly"]

    # Boundary: --min-fails 2 keeps only S::coin across table, JSON, and CSV
    assert main([*paths, "--min-fails", "2", "--fail-on-flaky"]) == 1
    table_out = capsys.readouterr().out
    assert "S::coin" in table_out and "S::mostly" not in table_out
    assert "1 flaky test(s) out of 3 tracked." in table_out

    assert main([*paths, "--min-fails", "2", "--json"]) == 0
    payload2 = json.loads(capsys.readouterr().out)
    assert [r["name"] for r in payload2["flaky"]] == ["S::coin"]
    assert [r["name"] for r in payload2["all"]] == ["S::coin"]

    assert main([*paths, "--min-fails", "2", "--csv"]) == 0
    csv_rows = list(csv.reader(capsys.readouterr().out.splitlines()))
    assert [row[-1] for row in csv_rows] == ["test", "S::coin"]

    # Boundary: --min-fails 3 excludes all tests and clears --fail-on-flaky
    assert main([*paths, "--min-fails", "3", "--fail-on-flaky"]) == 0
    assert "No flaky tests found across 4 report(s)." in capsys.readouterr().out


def test_min_fails_composes_with_min_score(monkeypatch, capsys):
    records = [
        # alpha: 1 fail / 4 runs (score ~0.8113)
        *[TestResult("alpha", "failed" if i == 0 else "passed") for i in range(4)],
        # beta: 2 fails / 4 runs (score 1.0)
        *[TestResult("beta", "failed" if i < 2 else "passed") for i in range(4)],
        # gamma: 3 fails / 4 runs (score ~0.8113)
        *[TestResult("gamma", "failed" if i < 3 else "passed") for i in range(4)],
    ]
    monkeypatch.setattr("flakyguard.cli.parse_report", lambda path: records)

    assert main(["report.xml", "--min-fails", "2", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [r["name"] for r in payload["flaky"]] == ["beta", "gamma"]

    assert main(["report.xml", "--min-fails", "2", "--min-score", "0.9", "--json"]) == 0
    composed = json.loads(capsys.readouterr().out)
    assert [r["name"] for r in composed["flaky"]] == ["beta"]


def test_max_flaky_budget_gate(tmp_path, capsys):
    paths = write_reports(tmp_path)
    # Two flaky tests in the fixture: budget 2 passes, budget 1 fails.
    assert main([*paths, "--max-flaky", "2"]) == 0
    capsys.readouterr()
    assert main([*paths, "--max-flaky", "1"]) == 1


def test_max_flaky_rejects_negative(tmp_path):
    paths = write_reports(tmp_path)
    with pytest.raises(SystemExit):
        main([*paths, "--max-flaky", "-1"])


def test_show_all_lists_stable_tests(tmp_path, capsys):
    paths = write_reports(tmp_path)
    assert main([*paths, "--show-all"]) == 0
    out = capsys.readouterr().out
    assert "S::stable" in out
    assert "2 flaky test(s) out of 3 tracked." in out


def test_table_hides_stable_tests_by_default(tmp_path, capsys):
    paths = write_reports(tmp_path)
    assert main(paths) == 0
    assert "S::stable" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("filters", "names"),
    [
        (["--include", "coin$"], {"S::coin"}),
        (["--exclude", "coin$"], {"S::mostly", "S::stable"}),
        (["--include", "^S::", "--exclude", "mostly"], {"S::coin", "S::stable"}),
        (["--include", "missing"], set()),
        (["--exclude", "missing"], {"S::coin", "S::mostly", "S::stable"}),
    ],
)
def test_name_filters_select_tracked_tests(tmp_path, capsys, filters, names):
    paths = write_reports(tmp_path)
    assert main([*paths, "--json", *filters]) == 0
    data = json.loads(capsys.readouterr().out)
    assert {row["name"] for row in data["all"]} == names
    assert {row["name"] for row in data["flaky"]} == names - {"S::stable"}


def test_exclusion_takes_precedence_for_ci_gate(tmp_path, capsys):
    paths = write_reports(tmp_path)
    assert main([*paths, "--include", "coin", "--exclude", "coin", "--fail-on-flaky"]) == 0
    assert "S::coin" not in capsys.readouterr().out


@pytest.mark.parametrize("flag", ["--include", "--exclude"])
def test_name_filter_reports_invalid_pattern(flag, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["report.xml", flag, "["])
    assert exc.value.code == 2
    assert f"{flag}: invalid regular expression" in capsys.readouterr().err
def test_ctrf_exports_last_run_with_cross_run_history(tmp_path, capsys):
    paths = write_reports(tmp_path)
    final = tmp_path / "run3.xml"
    final.write_text(
        final.read_text()
        .replace('name="coin"/>', 'name="coin" time="0.25"/>')
        .replace('name="stable"/>', 'name="stable"><skipped/></testcase>')
    )
    assert main([*paths, "--ctrf", "--min-score", "0.9", "--fail-on-flaky"]) == 1
    output = capsys.readouterr()
    assert not output.err
    payload = json.loads(output.out)
    assert payload["reportFormat"] == "CTRF"
    assert payload["specVersion"] == "0.3.0"
    results = payload["results"]
    assert results["tool"]["name"] == "flakyguard"
    assert results["summary"] == {
        "tests": 3, "passed": 1, "failed": 1, "skipped": 1,
        "pending": 0, "other": 0, "start": 0, "stop": 0,
    }
    assert results["tests"] == [
        {"name": "S::coin", "status": "passed", "duration": 250},
        {"name": "S::mostly", "status": "failed", "duration": 0},
        {"name": "S::stable", "status": "skipped", "duration": 0},
    ]
    history = results["extra"]["flakyguard.history"]
    assert history == {
        "reportCount": 4,
        "tests": [{
            "name": "S::coin", "runs": 4, "passes": 2, "fails": 2, "skips": 0,
            "flake_score": 1.0, "flaky": True,
        }],
    }


def test_ctrf_empty_report(tmp_path, capsys):
    report = tmp_path / "empty.xml"
    report.write_text("<testsuite/>")
    assert main([str(report), "--ctrf"]) == 0
    results = json.loads(capsys.readouterr().out)["results"]
    assert results["summary"]["tests"] == 0
    assert results["tests"] == []
    assert results["extra"]["flakyguard.history"] == {"reportCount": 1, "tests": []}


def test_ctrf_conflicts_with_json(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["report.xml", "--json", "--ctrf"])
    assert exc.value.code == 2
    assert "not allowed with argument --json" in capsys.readouterr().err


def test_explain_flag_table_and_json_output(tmp_path, capsys):
    r1 = tmp_path / "r1.xml"
    r2 = tmp_path / "r2.xml"
    r3 = tmp_path / "r3.xml"

    r1.write_text('<testsuite><testcase name="testA" time="0.1"><failure/></testcase></testsuite>')
    r2.write_text('<testsuite><testcase name="testA" time="0.1"/></testsuite>')
    r3.write_text('<testsuite><testcase name="testA" time="0.1"/></testsuite>')

    # Table output with --explain
    assert main([str(r1), str(r2), str(r3), "--explain", "--no-color"]) == 0
    out = capsys.readouterr().out
    assert "Explanation for testA:" in out
    assert "Pass count: 2 | Fail count: 1 | Total runs seen: 3" in out
    assert "Score calculation inputs:" in out
    assert "Flaky score formula:" in out

    # JSON output with --explain
    assert main([str(r1), str(r2), str(r3), "--json", "--explain"]) == 0
    json_out = json.loads(capsys.readouterr().out)
    assert len(json_out["flaky"]) == 1
    exp = json_out["flaky"][0]["explanation"]
    assert exp["passes"] == 2
    assert exp["fails"] == 1
    assert exp["runs"] == 3


def test_no_color_flag_and_env_var(tmp_path, capsys, monkeypatch):
    r1 = tmp_path / "r1.xml"
    r2 = tmp_path / "r2.xml"
    r3 = tmp_path / "r3.xml"

    r1.write_text('<testsuite><testcase name="testA" time="0.1"><failure/></testcase></testsuite>')
    r2.write_text('<testsuite><testcase name="testA" time="0.1"/></testsuite>')
    r3.write_text('<testsuite><testcase name="testA" time="0.1"/></testsuite>')

    # --no-color flag
    assert main([str(r1), str(r2), str(r3), "--no-color"]) == 0
    out_flag = capsys.readouterr().out
    assert "\033[" not in out_flag

    # NO_COLOR environment variable
    monkeypatch.setenv("NO_COLOR", "1")
    assert main([str(r1), str(r2), str(r3)]) == 0
    out_env = capsys.readouterr().out
    assert "\033[" not in out_env


@pytest.mark.parametrize("flags", [[], ["--json"], ["--csv"], ["--markdown"], ["--show-all", "--top", "1", "--explain"], ["--json", "--explain"]])
def test_output_file_matches_standard_output(tmp_path, capsys, flags):
    paths = write_reports(tmp_path)
    target = tmp_path / "report"
    assert main([*paths, *flags]) == 0
    expected = capsys.readouterr().out
    assert expected
    assert main([*paths, *flags, "--output", str(target)]) == 0
    assert target.read_bytes() == expected.encode("utf-8")
    assert capsys.readouterr() == ("", f"Wrote report to {target}\n")


def test_output_file_preserves_gate_status(tmp_path, capsys):
    paths = write_reports(tmp_path)
    target = tmp_path / "report.json"
    assert main([*paths, "--json", "--output", str(target), "--fail-on-flaky"]) == 1
    assert json.loads(target.read_text(encoding="utf-8"))["flaky"]
    assert capsys.readouterr() == ("", f"Wrote report to {target}\n")


def test_output_file_reports_write_failure(tmp_path, capsys):
    paths = write_reports(tmp_path)
    assert main([*paths, "--csv", "--output", str(tmp_path)]) == 2
    result = capsys.readouterr()
    assert result.out == ""
    assert "could not write report" in result.err
    assert "Traceback" not in result.err


def write_baseline(tmp_path, flaky_names, tracked_names=()):
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps({
        "flaky": [{"name": name, "flaky": True} for name in flaky_names],
        "all": [{"name": name, "flaky": name in flaky_names}
                for name in (*flaky_names, *tracked_names)],
    }))
    return str(path)


def test_baseline_marks_only_flaky_tests_absent_from_it_as_new(tmp_path, capsys):
    paths = write_reports(tmp_path)
    # S::coin was already flaky; S::mostly was only tracked (stable) then,
    # so becoming flaky now still counts as new.
    baseline = write_baseline(tmp_path, ["S::coin"], tracked_names=["S::mostly", "S::stable"])

    assert main([*paths, "--baseline", baseline, "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert {row["name"]: row["new"] for row in payload["flaky"]} == {
        "S::coin": False, "S::mostly": True,
    }
    assert {row["name"]: row["new"] for row in payload["all"]}["S::stable"] is False

    assert main([*paths, "--baseline", baseline]) == 0
    out = capsys.readouterr().out
    assert "S::mostly (new)" in out and "S::coin (new)" not in out

    assert main([*paths, "--baseline", baseline, "--csv"]) == 0
    rows = list(csv.reader(capsys.readouterr().out.splitlines()))
    assert rows[0][-2:] == ["new", "test"]
    assert {row[-1]: row[-2] for row in rows[1:]} == {"S::coin": "False", "S::mostly": "True"}

    assert main([*paths, "--baseline", baseline, "--markdown"]) == 0
    out = capsys.readouterr().out
    assert "S::mostly (new)" in out and "S::coin (new)" not in out


def test_baseline_with_no_flaky_tests_marks_every_flaky_test_new(tmp_path, capsys):
    paths = write_reports(tmp_path)
    baseline = write_baseline(tmp_path, [])
    assert main([*paths, "--baseline", baseline, "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [row["new"] for row in payload["flaky"]] == [True, True]


def test_missing_baseline_is_an_error(tmp_path, capsys):
    paths = write_reports(tmp_path)
    assert main([*paths, "--baseline", str(tmp_path / "nope.json")]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "baseline file not found" in captured.err


@pytest.mark.parametrize("body", [
    "not json",
    "[]",
    '{"all": []}',
    '{"flaky": "S::coin"}',
    '{"flaky": [{"flaky": true}]}',
    '{"flaky": [{"name": 3}]}',
])
def test_invalid_baseline_is_an_error(tmp_path, capsys, body):
    paths = write_reports(tmp_path)
    baseline = tmp_path / "baseline.json"
    baseline.write_text(body)
    assert main([*paths, "--baseline", str(baseline)]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "invalid baseline" in captured.err
def test_github_step_summary_appends_filtered_table(tmp_path, monkeypatch, capsys):
    paths = write_reports(tmp_path)
    summary = tmp_path / "step.md"
    summary.write_text("### Earlier step\n", encoding="utf-8")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    assert main([*paths, "--json", "--min-score", "0.9", "--fail-on-flaky"]) == 1
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert [row["name"] for row in payload["flaky"]] == ["S::coin"]
    assert captured.err == ""

    job_summary = summary.read_text(encoding="utf-8")
    assert job_summary.startswith("### Earlier step\n\n")
    assert "### FlakyGuard" in job_summary
    assert "| Score | Pass | Fail | Avg duration | Test |" in job_summary
    assert "| S::coin |" in job_summary
    assert "S::mostly" not in job_summary
    assert "S::stable" not in job_summary


def test_github_step_summary_mentions_no_flakes(tmp_path, monkeypatch):
    paths = write_reports(tmp_path)
    summary = tmp_path / "step.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    assert main([paths[0], "--quiet", "--fail-on-flaky"]) == 0
    job_summary = summary.read_text(encoding="utf-8")
    assert "No flaky tests found across 1 report(s)." in job_summary
    assert "| Score | Pass | Fail | Avg duration | Test |" in job_summary


def test_missing_github_step_summary_preserves_output(tmp_path, monkeypatch, capsys):
    paths = write_reports(tmp_path)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    assert main([*paths, "--quiet"]) == 0
    captured = capsys.readouterr()
    assert captured.out == (
        "S::coin\nS::mostly\n2 flaky test(s) out of 3 tracked.\n"
    )
    assert captured.err == ""
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "run0.xml", "run1.xml", "run2.xml", "run3.xml",
    ]


def test_failed_github_step_summary_write_preserves_gate_exit(tmp_path, monkeypatch, capsys):
    paths = write_reports(tmp_path)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "missing" / "step.md"))

    assert main([*paths, "--quiet", "--fail-on-flaky"]) == 1
    assert "could not write GitHub Actions step summary" in capsys.readouterr().err

    assert main([*paths, "--quiet"]) == 0
    assert "could not write GitHub Actions step summary" in capsys.readouterr().err

def test_gzipped_and_plain_xml_reports_combine_via_cli_and_directory(tmp_path, capsys):
    import gzip

    plain_paths = write_reports(tmp_path)
    gz_dir = tmp_path / "gz_only"
    gz_dir.mkdir()

    # Mix plain .xml (runs 0, 1) with .xml.gz (runs 2, 3) on explicit paths
    mixed = [plain_paths[0], plain_paths[1]]
    for i in (2, 3):
        gz_file = tmp_path / f"run{i}.xml.gz"
        gz_file.write_bytes(gzip.compress(RUNS[i].encode("utf-8")))
        mixed.append(str(gz_file))

    assert main([*mixed, "--json", "--fail-on-flaky"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert [row["name"] for row in data["flaky"]] == ["S::coin", "S::mostly"]

    # Directory containing both .xml and .xml.gz reports
    for i, body in enumerate(RUNS):
        if i % 2 == 0:
            (gz_dir / f"run{i}.xml.gz").write_bytes(gzip.compress(body.encode("utf-8")))
        else:
            (gz_dir / f"run{i}.xml").write_text(body, encoding="utf-8")

    assert main([str(gz_dir), "--json", "--fail-on-flaky"]) == 1
    dir_data = json.loads(capsys.readouterr().out)
    assert [row["name"] for row in dir_data["flaky"]] == ["S::coin", "S::mostly"]


def test_corrupt_gzipped_report_exits_2_cleanly(tmp_path, capsys):
    bad = tmp_path / "broken.xml.gz"
    bad.write_bytes(b"not a gzip stream")
    assert main([str(bad)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "could not read report" in captured.err
    assert "Traceback" not in captured.err

def test_history_creates_and_appends_filtered_summary(tmp_path, capsys):
    from datetime import datetime, timezone

    paths = write_reports(tmp_path)
    target = tmp_path / "history.jsonl"
    assert main([*paths, "--json", "--history", str(target)]) == 0
    first = target.read_bytes()
    assert first.endswith(b"\n")
    assert len(first.splitlines()) == 1
    row = json.loads(first)
    assert datetime.fromisoformat(row.pop("timestamp")).tzinfo == timezone.utc
    assert row == {"reports": 4, "total_tests": 3, "flaky_tests": 2}
    assert len(json.loads(capsys.readouterr().out)["flaky"]) == 2

    assert main([*paths, "--history", str(target), "--min-fails", "2",
                 "--top", "1", "--fail-on-flaky"]) == 1
    second = target.read_bytes()
    assert second.startswith(first)
    rows = [json.loads(line) for line in second.splitlines()]
    assert len(rows) == 2
    assert rows[1]["total_tests"] == 3
    assert rows[1]["flaky_tests"] == 1


def test_history_does_not_record_bad_input(tmp_path):
    target = tmp_path / "history.jsonl"
    assert main([str(tmp_path / "missing.xml"), "--history", str(target)]) == 2
    assert not target.exists()


def test_history_write_error_has_friendly_diagnostic(tmp_path, capsys):
    assert main([*write_reports(tmp_path), "--history", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert "could not append history" in err
    assert "Traceback" not in err


def test_history_cannot_share_output_file(tmp_path, capsys):
    paths = write_reports(tmp_path)
    target = tmp_path / "history.jsonl"
    target.write_text('{}\n')
    with pytest.raises(SystemExit) as error:
        main([*paths, "--history", str(target), "--output", str(target)])
    assert error.value.code == 2
    assert "--history must use a different file" in capsys.readouterr().err
    assert target.read_text() == '{}\n'


def test_history_cannot_append_to_input_report(tmp_path, capsys):
    paths = write_reports(tmp_path)
    with pytest.raises(SystemExit) as error:
        main([*paths, "--history", paths[0]])
    assert error.value.code == 2
    assert "--history must use a different file" in capsys.readouterr().err


def test_history_does_not_join_an_unterminated_line(tmp_path, capsys):
    target = tmp_path / "history.jsonl"
    target.write_bytes(b'{"partial":')
    assert main([*write_reports(tmp_path), "--history", str(target)]) == 2
    assert "existing history must end with a newline" in capsys.readouterr().err
    assert target.read_bytes() == b'{"partial":'


@pytest.mark.parametrize(("flags", "count", "color", "status"), [
    (["--quiet", "--include", "stable", "--fail-on-flaky"], 0, "#1a7f37", 0),
    (["--quiet", "--top", "1", "--max-flaky", "1"], 2, "#c62828", 1),
    (["--json", "--min-fails", "2", "--fail-on-flaky"], 1, "#c62828", 1),
])
def test_badge_uses_filtered_count_before_table_truncation(
    tmp_path, capsys, flags, count, color, status,
):
    paths = write_reports(tmp_path)
    badge_path = tmp_path / "badge.svg"
    baseline = write_baseline(tmp_path, ["S::coin"])
    history = tmp_path / "history.jsonl"
    assert main([
        *paths, *flags, "--baseline", baseline, "--history", str(history),
        "--badge-output", str(badge_path),
    ]) == status
    captured = capsys.readouterr()
    assert captured.err == ""
    if "--top" in flags:
        assert captured.out == "S::coin\nShowing top 1 of 2 flaky test(s) out of 3 tracked.\n"
    elif "--json" in flags:
        assert [(row["name"], row["new"]) for row in json.loads(captured.out)["flaky"]] == [
            ("S::coin", False),
        ]
    else:
        assert captured.out == "No flaky tests found across 4 report(s).\n"
    assert json.loads(history.read_text(encoding="utf-8"))["flaky_tests"] == count

    badge = ET.parse(badge_path).getroot()
    svg = "{http://www.w3.org/2000/svg}"
    assert badge.tag == f"{svg}svg"
    assert badge.findtext(f"{svg}title") == f"Flaky tests: {count}"
    assert [text.text for text in badge.findall(f".//{svg}text")] == ["flaky tests", str(count)]
    count_background = badge.findall(f"{svg}rect")[1]
    assert count_background.get("fill") == color


def test_badge_is_not_written_on_report_input_error(tmp_path, capsys):
    paths = write_reports(tmp_path)
    badge = tmp_path / "badge.svg"
    assert main([*paths, str(tmp_path / "missing.xml"), "--badge-output", str(badge)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "report file not found" in captured.err
    assert not badge.exists()


@pytest.mark.parametrize("collision", ["xml", "allure", "--output", "--html", "--history", "--baseline", "summary"])
def test_badge_cannot_overwrite_another_file(tmp_path, monkeypatch, capsys, collision):
    paths = write_reports(tmp_path)
    if collision == "xml":
        target = Path(paths[0])
    elif collision == "allure":
        directory = tmp_path / "allure"
        directory.mkdir()
        target = directory / "case-result.json"
        target.write_text('{"name": "case", "status": "passed"}', encoding="utf-8")
        paths.append(str(directory))
    elif collision == "--baseline":
        target = Path(write_baseline(tmp_path, ["S::coin"]))
    else:
        target = tmp_path / "existing"
        target.write_bytes(b"original\n")
    if collision.startswith("--"):
        paths.extend([collision, str(target)])
    if collision == "summary":
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(target))

    original = target.read_bytes()
    with pytest.raises(SystemExit) as error:
        main([*paths, "--badge-output", str(target)])
    assert error.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "--badge-output must use a different file" in captured.err
    assert target.read_bytes() == original


def test_badge_reports_write_failure_before_gate_exit(tmp_path, capsys):
    paths = write_reports(tmp_path)
    assert main([*paths, "--quiet", "--fail-on-flaky", "--badge-output", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == "S::coin\nS::mostly\n2 flaky test(s) out of 3 tracked.\n"
    assert f"error: could not write badge {tmp_path}:" in captured.err
    assert "Traceback" not in captured.err
def test_zip_archives_combine_via_cli_and_directory(tmp_path, capsys):
    import zipfile

    zip_dir = tmp_path / "zips"
    zip_dir.mkdir()
    for i, body in enumerate(RUNS):
        arc = zip_dir / f"run{i}.zip"
        with zipfile.ZipFile(arc, "w") as zf:
            zf.writestr(f"artifacts/run{i}.xml", body)
            zf.writestr("meta/summary.txt", "ignored")

    assert main([str(zip_dir), "--json", "--fail-on-flaky"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert [row["name"] for row in data["flaky"]] == ["S::coin", "S::mostly"]

    # Single zip archive bundling multiple repeated runs
    bundle = tmp_path / "all-runs.zip"
    with zipfile.ZipFile(bundle, "w") as zf:
        for i, body in enumerate(RUNS):
            zf.writestr(f"run{i}/junit.xml", body)
        zf.writestr("report.html", "<html>ignored</html>")

    assert main([str(bundle), "--json"]) == 0
    bundle_data = json.loads(capsys.readouterr().out)
    assert [row["name"] for row in bundle_data["flaky"]] == ["S::coin", "S::mostly"]


def test_corrupt_zip_archive_exits_2_cleanly(tmp_path, capsys):
    bad = tmp_path / "broken.zip"
    bad.write_bytes(b"not a zip archive")
    assert main([str(bad)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "could not read report" in captured.err
    assert "Traceback" not in captured.err

