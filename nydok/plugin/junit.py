"""Collection of test results from JUnit XML files (`*.junit.xml`)."""

import os
import re
from collections.abc import Iterator
from typing import TYPE_CHECKING

import lxml.etree  # type: ignore
import pytest

from ..exception import FailedTestCaseException
from ..patterns import JUNIT_PATTERN
from ..schema import TestCase
from .options import get_option

if TYPE_CHECKING:
    from _pytest._code.code import TerminalRepr, TracebackStyle


class JUnitFile(pytest.File):
    """A JUnit XML file, with one JUnitItem per test case whose name matches the JUnit regex."""

    def collect(self) -> Iterator["JUnitItem"]:
        """Yield one JUnitItem per matching test case name in each test suite, choosing among repeated reports."""
        # Binary, so lxml decodes with the file's declared encoding rather than the locale's
        with open(self.path, "rb") as f:
            root = lxml.etree.parse(f).getroot()
        # Every <testsuite>: the root may be one, and suites may be nested
        testsuites = root.iter("testsuite")

        pattern = re.compile(get_option(self.config, "nydok-junit-regex") or JUNIT_PATTERN)

        for testsuite in testsuites:
            # A test suite may report the same test case several times. The first failing one
            # is used, else the first one that ran, else the first (skipped) one.
            chosen_testcases: dict[str, JUnitItem] = {}
            for testcase in testsuite.findall("testcase"):
                name = testcase.attrib["name"]
                classname = testcase.attrib.get("classname", "")

                # <error> is a test that crashed, so it fails like a <failure>.
                # Either may have only a message attribute and no text.
                failures: list[str] = [
                    failure.text or failure.get("message") or ""
                    for failure in [*testcase.findall("failure"), *testcase.findall("error")]
                ]
                skip = testcase.find("skipped")
                skipped = None if skip is None else (skip.text or skip.get("message") or "")

                for match in pattern.finditer(name):
                    groups = match.groupdict()
                    test_case = TestCase(
                        ids=groups["req_id"].split(","),
                        testcase_id=None,
                        desc=groups.get("desc") or "",
                        io=None,
                        func_name=classname,
                        func_src=None,
                        ref_ids=groups["refs"].split(",") if groups.get("refs") else [],
                        skip=False,
                        passed=not failures and skipped is None,
                    )
                    item = JUnitItem.from_parent(
                        self, name=name, test_case=test_case, failures=failures, skipped=skipped
                    )
                    if name not in chosen_testcases or item.rank > chosen_testcases[name].rank:
                        chosen_testcases[name] = item

            yield from chosen_testcases.values()


class JUnitItem(pytest.Item):
    """A test case from a JUnit file: fails on a reported failure or error, and is skipped if it didn't run.

    A skipped test case doesn't pass, so neither do its requirements.
    """

    def __init__(
        self,
        name: str,
        parent: pytest.Collector,
        test_case: TestCase,
        failures: list[str],
        skipped: str | None = None,
    ) -> None:
        """Create the item for a JUnit test case.

        Args:
            name: The test case's name in the JUnit file.
            parent: The JUnit file.
            test_case: The test case.
            failures: The texts of its failures and errors.
            skipped: The reason it was skipped ("" if none given); None if it ran.
        """
        super().__init__(name, parent)
        self.test_case = test_case
        self.failures = failures
        self.skipped = skipped

    @property
    def rank(self) -> int:
        """Precedence among reports of the same test case in a suite: failed, then passed, then skipped."""
        if self.failures:
            return 2
        return 0 if self.skipped is not None else 1

    def runtest(self) -> None:
        """Fail on a reported failure or error, and skip a test case reported as skipped."""
        if self.failures:
            raise FailedTestCaseException()
        if self.skipped is not None:
            pytest.skip(self.skipped or "Reported as skipped in the JUnit file")

    def repr_failure(
        self, excinfo: pytest.ExceptionInfo[BaseException], style: "TracebackStyle | None" = None
    ) -> "str | TerminalRepr":
        """Give the failure and error texts from the JUnit file."""
        if isinstance(excinfo.value, FailedTestCaseException):
            return f"JUnit testcase '{self.test_case.desc}' is reported as failed: \n" + "\n".join(self.failures)
        return super().repr_failure(excinfo, style)

    def reportinfo(self) -> tuple[os.PathLike[str] | str, int | None, str]:
        """Locate the item at its JUnit file, which has no line numbers."""
        return self.path, None, f"JUnitTestCase: {self.name}"
