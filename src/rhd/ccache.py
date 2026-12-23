"""Read what ccache did for one build from the two `ccache -s` reports in a ros2/ci console."""

import re

# Colours, and the encoded notes Jenkins hides in its progressive log (ESC[8mha:////...ESC[0m).
ANSI = re.compile(r"\x1b\[8m.*?\x1b\[0m|\x1b\[[0-9;]*m")
BEFORE, AFTER, END = "ccache stats (before)", "ccache stats (after)", "# END SUBSECTION"
_AGENT = re.compile(r"Building remotely on (\S+)")
_SIZE = re.compile(r"^\s*Cache size \((GB|GiB)\):\s+([\d.]+)\s*/\s*([\d.]+)", re.M)


def _section(text: str, title: str) -> str | None:
    start = text.rfind(title)
    if start < 0:
        return None
    end = text.find(END, start)
    return text[start:end] if end >= 0 else None  # cut off: do not trust it


def _count(section: str, name: str) -> int | None:
    """The first (overall, not per-storage) count with this name."""
    m = re.search(rf"^\s*{name}:\s+(\d+)", section, re.M)
    return int(m.group(1)) if m else None


def parse(head: str, tail: str) -> dict | None:
    """-> the fields of a CcacheStats, or None when the console does not say. `ccache -s` counts since
    the counters were last reset, so subtract the first report unless the job reset them (ccache -z)."""
    head, tail = ANSI.sub("", head), ANSI.sub("", tail)
    before, after = _section(head, BEFORE), _section(tail, AFTER)
    if before is None or after is None:
        return None
    reset = "Statistics zeroed" in before
    out: dict = {}
    for key, name in (("hits", "Hits"), ("misses", "Misses"), ("cleanups", "Cleanups")):
        now = _count(after, name)
        if now is None and name != "Cleanups":  # Cleanups is only printed when there were any
            return None
        out[key] = (now or 0) - (0 if reset else _count(before, name) or 0)
        if out[key] < 0:  # someone else reset the counters during the build
            return None
    size = _SIZE.search(after)
    scale = 1.073741824 if size and size.group(1) == "GiB" else 1
    out["size_gb"] = round(float(size.group(2)) * scale, 1) if size else None
    out["limit_gb"] = round(float(size.group(3)) * scale, 1) if size else None
    return out


def agent(head: str) -> str | None:
    m = _AGENT.search(ANSI.sub("", head))
    return m.group(1) if m else None
