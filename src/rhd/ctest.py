"""Package names for CTest results.

Jenkins' xunit plugin gives every CTest result the class "projectroot[.<subdir>]" and drops the
package. The package is still in the test's output, because ament's run_test.py starts by printing
the build directory it runs in. It is stored in front of the class ("rclpy/projectroot"), so tests
of the same name in different packages stay apart and the Jenkins class is kept for links.
"""

import re

_RUN_TEST = re.compile(r"run_test\.py: invoking following command in '[^'\n]*[/\\]([\w\-]+)[/\\]?'")
_RESULT_FILE = re.compile(r"[/\\]test_results[/\\]([\w\-]+)[/\\]")
_QUALIFIED = re.compile(r"([\w\-]+)/(projectroot(?:\..*)?)")


def _is_ctest(cls: str) -> bool:
    return cls == "projectroot" or cls.startswith("projectroot.")


def qualify(cls: str, output: str) -> str:
    """The class to store: with the package in front for a CTest result whose output names it."""
    if not _is_ctest(cls):
        return cls
    m = _RUN_TEST.search(output) or _RESULT_FILE.search(output)
    return f"{m[1]}/{cls}" if m else cls


def split(cls: str) -> tuple[str | None, str]:
    """(package, Jenkins class) of a stored class; the package is None unless qualify() added it."""
    m = _QUALIFIED.fullmatch(cls)
    return (m[1], m[2]) if m else (None, cls)
