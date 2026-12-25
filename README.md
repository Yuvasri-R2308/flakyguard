# FlakyGuard

**Find your flaky tests before they find your release.**

FlakyGuard compares JUnit / TestNG / NUnit XML, MSTest TRX and Allure JSON from repeated CI runs.
It ranks tests by how often they flip between pass and fail. A test that always fails is
broken. A test that sometimes passes is flaky — and that's the one quietly
eating your team's trust in CI.

Built by an SDET with 10+ years of Selenium/TestNG/Cucumber work in financial
services, where a flaky suite means a missed release window.

```
$ flakyguard run1.xml run2.xml run3.xml run4.xml run5.xml

FLAKE  PASS  FAIL  AVG      TEST
0.971  3     2     1.20s    LoginTest::validLoginTimesOut

1 flaky test(s) out of 3 tracked.
```

## Install

```bash
git clone https://github.com/karthik1219/flakyguard
cd flakyguard
pip install -e .
flakyguard examples/run1.xml examples/run2.xml examples/run3.xml examples/run4.xml examples/run5.xml
```

### Docker

Build the image from the repository root and mount the reports read-only:

```bash
docker build -t flakyguard:local .
docker run --rm -v "$PWD/examples:/reports:ro" flakyguard:local \
  run1.xml run2.xml run3.xml run4.xml run5.xml
```

The CLI is the image entry point; use its usual options, such as
`--json` or `--fail-on-flaky`. With no arguments the container prints help.
Relative paths are resolved in `/reports`. The container runs as a non-root
user. To save a report in a host-mounted directory, provide a writable mount
and, if necessary, use Docker's `--user` option with your host UID/GID.

## Usage

Pass reports from several runs of the same suite.

```bash
flakyguard run1.xml run2.xml run3.xml run4.xml run5.xml
```

```
FLAKE  PASS  FAIL  AVG      TEST
0.971  3     2     1.20s    LoginTest::validLoginTimesOut

1 flaky test(s) out of 3 tracked.
```

Use `-` once to read a complete XML report from standard input. You can
combine it with files from earlier runs:

```bash
flakyguard run1.xml run2.xml - < run3.xml
```

Works with reports from:

- **TestNG** (`testng-results.xml`)
- **JUnit / Surefire** (Maven, Gradle)
- **pytest** (`--junitxml`)
- **Jest, Go, .NET** and anything else emitting JUnit XML
- **MSTest / VSTest** (`.trx`, generated with `dotnet test --logger trx`)
- **NUnit** (NUnit 3-format XML)
- **Allure** (`*-result.json` files or results directories)

Show  the  10  highest-scoring  tests,  sorted  by  failure  count  (--sort  score|name|fails|duration):

    flakyguard  run1.xml  run2.xml  run3.xml  --top  10  --sort  fails
  
### MSTest / VSTest results

Pass a TRX report for each run, or a directory containing the reports:

```bash
flakyguard run-1.trx run-2.trx run-3.trx --fail-on-flaky
```

TRX test names use `Class::testName` when the test definition provides a
class, otherwise the result's test name. Test IDs can change between runs.
Passed (including PassedButRunAborted) counts as passed; Failed, Error and
Timeout count as failed. NotExecuted, inconclusive and other non-definitive
outcomes count as skipped. TimeSpan durations are converted to seconds;
missing or invalid durations become zero. For a data-driven aggregate,
only the top-level result counts, not the same execution's nested rows.
Gzipped TRX and TRX reports inside ZIP archives work like XML reports.

### NUnit results

Pass one NUnit 3-format XML report per run, just like JUnit or TestNG
reports. See [the synthetic example](examples/nunit-report.xml).

```bash
flakyguard nunit-run1.xml nunit-run2.xml nunit-run3.xml --fail-on-flaky
```

NUnit cases are identified by their full names (including parameterized case
names); the report's per-run numeric IDs are ignored. Failed cases count as
failures, and skipped or inconclusive cases do not count toward the pass/fail
score. Durations are measured in seconds. Legacy NUnit 2 XML and xUnit XML
are not supported by this parser.

### Allure results

Pass one results directory per run, in run order. You can also pass individual
[`*-result.json` files](https://allurereport.org/docs/how-it-works-test-result-file/).

```bash
flakyguard run1/allure-results run2/allure-results run3/allure-results --json
```

FlakyGuard groups tests by `fullName` (falling back to `name`). Parameterized
cases get a short hash of their non-excluded parameters so different inputs
stay separate without printing parameter values. `broken` counts as failed.
`unknown` and missing statuses count as skipped. Durations come from `stop`
minus `start` in milliseconds, converted to seconds.

### CTRF export

Pass reports in run order and use `--ctrf` to write
[Common Test Report Format](https://www.ctrf.io/docs/specification/overview) JSON:

```bash
flakyguard run1.xml run2.xml run3.xml --ctrf > ctrf-report.json
```

The standard `results.tests` and `results.summary` describe only the last
input report; durations are in milliseconds and unavailable run timestamps
are zero. Two separate runs are not retries of the same test. The comparison
across all input reports is in `results.extra["flakyguard.history"]`. Its
`tests` use the same score and failure filters as `--json`; the standard
last-run results stay unfiltered. In a directory, XML and TRX reports are
processed in filename order, followed by all Allure results as one report.
CI gate flags still use the cross-run comparison.

### CI gate

Fail the build when flakiness crosses your line:

```bash
flakyguard reports/*.xml --fail-on-flaky
```
#### GitHub Actions

In the same workflow, have an existing `test` job run the tests repeatedly (for
example, as a matrix). Upload one XML report per repetition (at least three), even when a test
fails, as a uniquely named artifact such as `junit-1` or `junit-2`. Add this
job under `jobs:` in a repository containing the FlakyGuard source:

```yaml
flaky-gate:
  needs: test
  if: ${{ !cancelled() }}
  runs-on: ubuntu-latest
  steps:
    - uses: actions/checkout@v4
    - uses: actions/download-artifact@v4
      with: { pattern: "junit-*", path: reports }
    - run: python -m pip install .
    - run: |
        mapfile -d '' reports < <(find reports -type f -name '*.xml' -print0)
        (( ${#reports[@]} >= 3 )) || { echo "Expected at least three XML reports" >&2; exit 1; }
        flakyguard "${reports[@]}" --fail-on-flaky
```

The gate runs after failed tests too, fails if fewer than three reports are
available, and exits nonzero when FlakyGuard finds a flaky test. It does not
turn an upstream test failure into a success. Three reports are enough for the gate to
run, but do not prove that every repetition uploaded a report. If every report
is required, compare the number of XML files with the expected repetition count.

When GitHub Actions provides `GITHUB_STEP_SUMMARY`, FlakyGuard also appends
a Markdown table of matching flaky tests to that step's job summary. This
works with other output formats and shows results even when the flaky gate
fails. Outside GitHub Actions, output is unchanged unless you set that
environment variable yourself.

#### Jenkins

Add this `Jenkinsfile` to the root of the FlakyGuard checkout (or adapt it to
your own pytest project). The Jenkins agent needs a POSIX shell, Python 3.10+
with `venv`, and the ability to install Python packages. The job runs the
same suite three times so each run produces its own JUnit XML report. It
compares the reports even when an individual test run fails.

```groovy
pipeline {
    agent any
    stages {
        stage('Flaky test gate') {
            steps {
                sh '''
                    set -eu
                    python3 -m venv .venv
                    .venv/bin/python -m pip install . pytest
                    mkdir -p reports
                    result=0
                    for run in 1 2 3; do
                        report="reports/run-$run.xml"
                        rm -f "$report"
                        .venv/bin/python -m pytest --junitxml="$report" || result=$?
                    done
                    .venv/bin/flakyguard reports/run-1.xml reports/run-2.xml reports/run-3.xml --fail-on-flaky || exit $?
                    exit "$result"
                '''
            }
        }
    }
    post {
        always {
            archiveArtifacts artifacts: 'reports/run-*.xml', allowEmptyArchive: true
        }
    }
}
```

FlakyGuard exits nonzero if it detects flaky tests or cannot read a required
report. The saved pytest exit code also fails the build for consistently
failing tests. Jenkins archives the generated XML reports even when the gate
fails, so you can inspect them later. For an existing Jenkins test pipeline,
replace the pytest command with your own JUnit-compatible test runner and
install FlakyGuard from your chosen package source. Alternatively, use
`stash` / `unstash` (or `copyArtifacts`) to collect reports from separate
runs and invoke the same gate on the collected XML files.

#### GitLab CI

Add this job to `.gitlab-ci.yml` in the FlakyGuard checkout. It runs the
same suite three times and writes one JUnit report per run. A failed
test still produces a report, so the comparison runs before the job fails.

```yaml
flaky-gate:
  image: python:3.12
  script:
    - python -m pip install . pytest
    - |
      result=0
      for run in 1 2 3; do
        python -m pytest --junitxml="run-$run.xml" || result=$?
      done
      flakyguard run-1.xml run-2.xml run-3.xml --fail-on-flaky || exit $?
      exit "$result"
```

#### Azure DevOps

Use this job under `jobs:` in `azure-pipelines.yml`. It checks out FlakyGuard
and compares three JUnit reports from the same job. If the suite fails
consistently, the saved pytest exit code still fails the job.

```yaml
- job: flaky_gate
  pool:
    vmImage: ubuntu-latest
  steps:
    - task: UsePythonVersion@0
      inputs:
        versionSpec: '3.12'
    - bash: |
        set -e
        python -m pip install . pytest
        result=0
        for run in 1 2 3; do
          python -m pytest --junitxml="run-$run.xml" || result=$?
        done
        flakyguard run-1.xml run-2.xml run-3.xml --fail-on-flaky || exit $?
        exit "$result"
```

You can mix directories and individual report paths. Each XML or TRX report
directly inside a directory counts as one run. If Allure results are present,
FlakyGuard ignores `environment.xml` and `*-attachment.xml`. Subdirectories
are skipped when passing a directory directly.

To expand filename patterns inside FlakyGuard (including in Windows shells),
quote the pattern, for example:

```bash
flakyguard "reports/**/TEST-*.xml" --fail-on-flaky
```

Each pattern is expanded recursively to matching files in sorted order, while
the order of arguments is preserved. A pattern with no matching files is an
input error. Existing literal paths take precedence over patterns.

### JSON output

```bash
flakyguard reports/*.xml --json
```

### Marking new flaky tests

Save a JSON report, then pass it back as a baseline on a later run. Flaky
tests that were not flaky in the baseline are marked `(new)` in the table,
Markdown and HTML output, and get `"new": true` in JSON (and a `new` column
in CSV); flaky tests already in the baseline get `"new": false`.

```bash
flakyguard reports/*.xml --json > baseline.json
flakyguard later/*.xml --baseline baseline.json
```

A missing or invalid baseline file is an error (exit 2), never silently
treated as an empty baseline.

### Markdown output

```bash
flakyguard reports/*.xml --markdown
```

Prints a GitHub-flavored Markdown table (score, passes, fails, average
duration, test) that can be pasted into a pull request comment. Pipes in
test names are escaped.

### HTML report

```sh
flakyguard reports/*.xml --html report.html
```

Open the report in a browser or keep the file as a CI artifact. It needs no
external assets and includes every matching flaky test, highest score first.
`--min-score` and `--fail-on-flaky` still apply.

### pre-commit

Add this to `.pre-commit-config.yaml`. Replace the placeholder with a commit
or release tag that contains `.pre-commit-hooks.yaml`; `v0.2.0` does not
include the hook.

```yaml
repos:
  - repo: https://github.com/karthik1219/flakyguard
    rev: <commit-or-tag-containing-the-hook>
    hooks:
      - id: flakyguard
        stages: [manual]
```

After generating at least three XML reports from repeated runs of the same
suite, pass them all to the hook, even if they are not staged:

```bash
pre-commit run flakyguard --hook-stage manual --verbose --files reports/run1.xml reports/run2.xml reports/run3.xml
```

The hook reports flaky tests without failing by default. To fail when it finds
one, add `args: [--fail-on-flaky]` under the hook entry.

### Configuration

Set defaults in a `[tool.flakyguard]` table in `pyproject.toml` in the
working directory, so CI does not need to repeat flags:

```toml
[tool.flakyguard]
min_runs = 5
min_score = 0.5
max_flaky = 0
fail_on_flaky = true
sort = "name"
```

Command-line flags take precedence over the config file (use
`--no-fail-on-flaky` to override `fail_on_flaky = true`). Unknown keys,
wrong types, and invalid TOML are reported as errors.

### Track runs over time

```bash
flakyguard reports/*.xml --history flaky-history.jsonl --fail-on-flaky
```

Each invocation that finishes reporting appends one JSON line to a separate
history file, including when the flaky-test gate exits with code 1. The line
contains the UTC `timestamp`, number of input `reports`, number of distinct
`total_tests` after name filters, and `flaky_tests` counted by the gate (before
table truncation). Invalid inputs do not add a row. Use the same filters
across runs if you want to compare counts.

### SVG badge

```bash
flakyguard reports/*.xml --badge-output badge.svg
```

Embed the generated file with `![Flaky test count](badge.svg)` in a README or
publish it as a CI artifact. The badge shows the same filtered count as the CI
gate, regardless of `--top`: green for zero, red otherwise. It is written
alongside the normal report, even when a flaky-test gate exits with code 1.
Use a separate path from the input reports and any other report or summary files.

### Options

| Flag | Meaning |
|---|---|
| `--history FILE` | Create or append a JSONL summary without altering the usual report. |
| `--badge-output FILE` | Write an SVG badge with the filtered flaky test count, before `--top` truncation. |
| `--version` | Print the package version and exit without reading reports |
| `--min-runs N` | Runs required before a test can be called flaky (default 3) |
| `--include REGEX` | Track only tests whose full name matches a Python regular expression, e.g. `--include '^LoginTest::'`. |
| `--exclude REGEX` | Ignore matching tests, e.g. `--exclude 'slow$'`. Exclusions win if both patterns match. Both filters apply before scoring and CI checks. |
| `--min-score SCORE` | Filter reports and the CI gate to scores at or above this value, from 0 to 1 (default 0). This also filters JSON’s `all` list. |
| `--min-fails N` | Only report tests that failed at least N times (N ≥ 1). Composes with `--min-score` across table, JSON, CSV, Markdown, HTML, and `--fail-on-flaky`. |
| `--top N` | Select the N highest scores before sorting the table. Does not limit JSON, CSV, Markdown, or HTML. |
| `--sort score\|name\|fails\|duration` | Table order by highest score (default), name A-Z, or most failures. Ties retain score order. Exports are unchanged. `duration` sorts slowest first. |
| `--csv` | Export matching flaky tests in descending score order, including a header. Mutually exclusive with JSON, Markdown, and HTML. |
| `--html PATH` | Write a standalone HTML report, highest score first. Mutually exclusive with CSV, JSON, and Markdown. |
| `--json` | Machine-readable output |
| `--markdown` | GitHub-flavored Markdown table for PR comments. Mutually exclusive with CSV, JSON, and HTML. |
| `--fail-on-flaky` | Exit 1 if any flaky test meets the minimum score |
| `--max-flaky N` | Exit 1 if more than N flaky tests are found (CI flaky budget; N ≥ 0) |
| `--show-all` | Table also lists stable tests, not only flaky ones |
| `--quiet` | Print only flagged test names and the summary instead of a table. Omit skip warnings and budget messages. CI exit codes, input errors and exported reports are unchanged. |
| `--baseline FILE` | Previous `--json` report; flaky tests absent from it are marked new |

## How the score works

Flake score is the entropy of a test's pass/fail split: `0` means perfectly


stable (always passes *or* always fails), `1` means a coin flip. Tests are
only flagged flaky if they both passed and failed across at least `--min-runs`
runs.

TestNG methods are grouped by `Class::method` when the class name is available.
Each attempt counts as a run. A `SKIP` marked `retried="true"`
counts as a failed attempt. Ordinary skips stay out of the score, and
configuration methods are ignored. A failure followed by a successful retry
scores 1.0, but still needs a third attempt to meet the default threshold.
Try `flakyguard examples/testng-retries.xml --min-runs 2` to see `CheckoutTest::pay`
flagged while `CheckoutTest::refund` (two failed attempts) stays off the list.

Maven Surefire reports generated with `rerunFailingTestsCount` work the same
way: `<flakyFailure>` / `<flakyError>` children add failed retry attempts before
the passing run (and `<rerunFailure>` / `<rerunError>` record failed reruns).
Try `flakyguard examples/surefire-reruns.xml --min-runs 2`.

FlakyGuard warns on stderr when a tracked test appears in every input report
and all its results are skips. The warning leaves the report and exit status
unchanged.

## Roadmap

- [ ] Quarantine list export (TestNG suite XML / pytest markers)
- [ ] Flakiness trend over time (is it getting worse?)
- [x] Retry-aware parsing (TestNG `retried` status)
- [ ] GitHub Action wrapper
- [x] HTML report

## Contributing

Contributions welcome — especially new report formats and real-world report
samples (anonymized). See [CONTRIBUTING.md](CONTRIBUTING.md). Issues labeled
`good first issue` are a great place to start.
Good-first-issues are open — please take one at a time so more people can contribute.


## License

MIT

Save the default table with `flakyguard reports/*.xml --output report.txt`, or add
`--json`, `--csv`, or `--markdown` to select a format. The report goes to the file
and a confirmation goes to stderr; the standard output stays empty.
