"""Check the eval environment against its exact dependency pins."""

import re
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

try:
    from packaging.requirements import InvalidRequirement, Requirement
except ImportError:
    Requirement = None


_EXACT_PIN = re.compile(
    r'([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*==\s*'
    r'([vV]?[0-9][A-Za-z0-9._+!-]*)'
)


def _exact_pin(line):
    if Requirement is None:
        match = _EXACT_PIN.fullmatch(line)
        return match.groups() if match else None

    try:
        requirement = Requirement(line)
    except InvalidRequirement:
        return None
    if requirement.extras or requirement.marker or len(requirement.specifier) != 1:
        return None
    specifier = next(iter(requirement.specifier))
    if specifier.operator == '==' and not specifier.version.endswith('.*'):
        return requirement.name, specifier.version
    return None


def pin_mismatches(requirements_path, version_lookup=None) -> list[tuple[str, str | None, str]]:
    """Return (canonical name, installed version or None, pinned version) for each mismatch."""
    if version_lookup is None:
        version_lookup = version
    try:
        lines = Path(requirements_path).read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeError):
        return []

    mismatches = []
    for line in lines:
        line = line.split('#', 1)[0].strip()
        if not line:
            continue
        pin = _exact_pin(line)
        if pin is None:
            continue
        name, pinned = pin
        name = re.sub(r'[-_.]+', '-', name).lower()
        try:
            installed = version_lookup(name)
        except PackageNotFoundError:
            installed = None
        if installed != pinned:
            mismatches.append((name, installed, pinned))
    return mismatches
