# Sample Reports

This directory contains sample test reports that demonstrate how FlakyGuard handles different test report formats and flaky test scenarios.

## JUnit Reports

- `run1.xml` to `run5.xml`: Five JUnit test runs demonstrating a flaky test scenario. The `LoginTest::validLoginTimesOut` test passes three times and fails twice, showing how inconsistent test results can be identified.

## NUnit Report

- `nunit-report.xml`: A synthetic NUnit 3 report demonstrating passed, failed, skipped, and inconclusive test cases.

## Maven Surefire Report

- `surefire-reruns.xml`: Demonstrates Maven Surefire report entries, including `flakyFailure`, `flakyError`, and `rerunFailure` scenarios.

## TestNG Report

- `testng-retries.xml`: Demonstrates TestNG retry behaviour, including retried test methods that fail initially and later pass.

## Running FlakyGuard

From the repository root, install FlakyGuard in editable mode:

```bash
pip install -e .
```

Run FlakyGuard on the five JUnit sample reports:

```bash
flakyguard examples/run1.xml examples/run2.xml examples/run3.xml examples/run4.xml examples/run5.xml
```
