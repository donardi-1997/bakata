"""Fixed research memory profiles; host admission is deliberately fail-closed.

The compact profile is a hosted synthetic candidate, not a live approval.
All quantities are MiB; do not count swap as available memory.
"""
from dataclasses import dataclass
from pathlib import Path
import re


@dataclass(frozen=True)
class ResourceProfile:
    database: int
    worker: int
    proxy: int
    reserve: int

    def required(self, active=()):
        if (type(active) is not tuple or len(set(active)) != len(active)
                or any(role not in ("database", "proxy") for role in active)):
            raise ValueError("Unexpected active pilot roles")
        return self.reserve + sum(getattr(self, role) for role in
            ("database", "worker", "proxy") if role not in active)


STANDARD = ResourceProfile(768, 768, 192, 256)
COMPACT_LAB = ResourceProfile(384, 320, 64, 256)
# Recurrent census candidate for the 2 GiB host; hard container caps unchanged.
COMPACT_CENSUS_2GB = ResourceProfile(384, 320, 64, 128)
COMPACT_PROFILES = (COMPACT_LAB, COMPACT_CENSUS_2GB)


def validate_profile(profile):
    if type(profile) is not ResourceProfile or profile not in (STANDARD, *COMPACT_PROFILES):
        raise ValueError("Unreviewed pilot resource profile")


def memory_args(profile, role):
    validate_profile(profile)
    if role not in ("database", "worker", "proxy"):
        raise ValueError("Unexpected pilot role")
    limit = str(getattr(profile, role)) + "m"
    return ["--memory", limit, "--memory-swap", limit]


def parse_available_mib(text):
    matches = re.findall(r"^MemAvailable:[ \t]+([0-9]+)[ \t]+kB[ \t]*$", text, re.MULTILINE)
    if len(matches) != 1 or len(matches[0]) > 12:
        raise ValueError("Host available memory unverified")
    return int(matches[0]) // 1024


class InsufficientCapacity(ValueError):
    """Measured memory headroom below the reviewed profile."""


def require_capacity(profile=STANDARD, *, active=()):
    validate_profile(profile)
    available = parse_available_mib(Path("/proc/meminfo").read_text(encoding="ascii"))
    if available < profile.required(active):
        raise InsufficientCapacity("Insufficient host memory headroom for pilot")
    return available
