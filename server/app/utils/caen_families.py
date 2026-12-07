"""
Which CAEN digitizer family a board belongs to, and which register manual
describes its DPP firmware. The register maps differ between families and,
for the x724/x781 DPP-PHA, between firmware generations:

    family  sampling        DPP      manual
    x725    250 MS/s 14 bit PHA/PSD  UM5678 rev5 (PHA), UM4380 rev7 (PSD)
    x730    500 MS/s 14 bit PHA/PSD  the same
    x724    100 MS/s 14 bit PHA      UM6769 rev4 (AMC 128.64 and later),
                                     UM5407 rev3 "legacy" (AMC 128.x, x < 64)
    x781    100 MS/s 14 bit PHA      as the x724
    x782    100 MS/s 14 bit PHA      UM6769 rev4
    x720    250 MS/s 12 bit PSD      UM4855 rev1

The PDFs are in doc/caen-manuals/ (kept locally, not in the repository).
frontend/src/lib/caen-family.ts holds the same rules for the pages.
"""

import re
from typing import Optional

FAMILIES = ('x725', 'x730', 'x724', 'x781', 'x782', 'x720', 'x751', 'x740', 'x743')

# Products that are another family inside: the DT5790 is an x720.
_ALIASES = {'5790': 'x720'}


def family(model_name: Optional[str]) -> Optional[str]:
    """'V1725S', 'DT5730SB', 'VX1724', 'N6725' -> 'x725', ...; None when unknown."""
    if not model_name:
        return None
    digits = re.search(r'(\d{4})', str(model_name))
    if not digits:
        return None
    four = digits.group(1)
    if four in _ALIASES:
        return _ALIASES[four]
    candidate = 'x' + four[1:]
    return candidate if candidate in FAMILIES else None


def amc_minor(amc_firmware: Optional[str]) -> Optional[int]:
    """The number after the dot of an AMC firmware release ('128.78' -> 78)."""
    match = re.match(r'\s*\d+\.(\d+)', str(amc_firmware or ''))
    return int(match.group(1)) if match else None


def legacy_pha(model_name: Optional[str], amc_firmware: Optional[str]) -> bool:
    """Whether an x724/x781 runs the legacy DPP-PHA firmware (AMC 128.x, x < 64:
    UM5407). Unknown firmware counts as the current one (UM6769)."""
    if family(model_name) not in ('x724', 'x781'):
        return False
    minor = amc_minor(amc_firmware)
    return minor is not None and str(amc_firmware).strip().startswith('128.') and minor < 64


def manual(model_name: Optional[str], dpp: Optional[str], amc_firmware: Optional[str] = None) -> Optional[str]:
    """The register manual for this board and firmware, e.g. 'UM5678'."""
    fam = family(model_name)
    if dpp == 'DPP-PHA':
        if fam in ('x725', 'x730'):
            return 'UM5678'
        if fam in ('x724', 'x781', 'x782'):
            return 'UM5407' if legacy_pha(model_name, amc_firmware) else 'UM6769'
    if dpp == 'DPP-PSD':
        if fam in ('x725', 'x730'):
            return 'UM4380'
        if fam == 'x720':
            return 'UM4855'
    return None
