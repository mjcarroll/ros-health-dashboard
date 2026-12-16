"""Which tab each data set belongs on. Order is importance order."""

CI_SERVER = "ci.ros2.org"
BUILD_SERVER = "build.ros2.org"
DISTROS = [  # (distro, build.ros2.org view, label)
    ("rolling", "Rci", "Rolling"),
    ("lyrical", "Lci", "Lyrical"),
    ("jazzy", "Jci", "Jazzy"),
    ("humble", "Hci", "Humble"),
]

# End-of-life distros and their views. Their stored history ages out; until then it is not shown.
RETIRED = {"kilted": "Kci"}

# Jenkins sections collected only for their build times (PR builds): no matrix, no failure alerts.
TIMING_ONLY = {(CI_SERVER, "pr")}


def tab_for(server: str, grp: str) -> str:
    """Tab slug for a Jenkins section."""
    if server == CI_SERVER and grp == "nightly":
        return "ci"
    for distro, view, _ in DISTROS:
        if server == BUILD_SERVER and grp == view:
            return distro
    return f"{server}-{grp}".replace(".", "-")
