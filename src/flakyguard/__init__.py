"""FlakyGuard: find flaky tests from JUnit/TestNG/NUnit XML and Allure JSON reports."""
from .core import (
    TestResult,
    analyze,
    parse_allure_json,
    parse_junit_xml,
    parse_nunit_xml,
    parse_testng_xml,
)

__version__ = "0.2.0"
__all__ = [
    "TestResult",
    "analyze",
    "parse_allure_json",
    "parse_junit_xml",
    "parse_nunit_xml",
    "parse_testng_xml",
]
