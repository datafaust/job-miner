"""Recover employer names from explicit statements in posting descriptions."""

import re


def extract_company(text):
    """Return a company only when explicit employer statements agree.

    Mentions of vendors, customers, and tools are not employer evidence. Keep
    this fallback narrow; structured source fields and user edits take priority.
    """
    patterns = (
        r"^At\s+(.{1,100}?),\s+we\b",
        r"^(.{1,100}?)\s+is\s+an?\s+equal[ -]opportunity\s+employer\b",
    )
    candidates = {}
    for line in text.splitlines():
        for pattern in patterns:
            match = re.match(pattern, line.strip(), re.I)
            if not match:
                continue
            name = " ".join(match.group(1).split())
            if (not name[0].isupper() or not any(char.isalpha() for char in name)
                    or name.casefold() in {"we", "this company", "our company", "the company"}
                    or any(char in name for char in ":;!?")):
                continue
            candidates.setdefault(name.casefold(), name)
    return next(iter(candidates.values())) if len(candidates) == 1 else None
