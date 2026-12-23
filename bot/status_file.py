"""
The latest prices and cycle as a small JSON file, for other programs on the same
machine, such as a dashboard. It has facts and codes, not the bot's Discord text.
"""

import json
import os
import tempfile

from analysis import CycleStatus


def action(st: CycleStatus) -> str:
    """What the bot's advice comes down to: "fill" (up now), "wait" or "none"."""
    if st.phase in ("hike", "low") or st.early_warning:
        return "fill"
    if st.phase == "falling" or st.outlook == "easing":
        return "wait"
    return "none"


def cycle_facts(st: CycleStatus) -> dict:
    # As in the bot's own text, a day only means something in a cycle we can see.
    in_cycle = st.phase not in ("unclear", "unknown") and st.days_since_hike is not None and bool(st.typical_length)
    return {
        "action": action(st),
        "phase": st.phase,
        "reason": st.reason,
        "outlook": st.outlook,
        "earlySign": st.early_warning,
        "lowInDays": st.est_low_in_days,
        "day": st.days_since_hike if in_cycle else None,
        "typicalDays": st.typical_length if in_cycle else None,
        "quietDays": st.days_without_hike,
    }


def write(path: str, data: dict):
    """Swap the file in whole, so nobody ever reads half of one (blocking)."""
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".status-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.chmod(tmp, 0o644)  # mkstemp makes it private, and the reader may be another user
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
