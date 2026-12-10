"""Smart Schedule Manager for Social Media Uploads.

Handles scheduling for YouTube Shorts, Facebook Reels, and TikTok.
Supports:
- Golden Ratio Randomizer (picks prime hours with humanized jitter)
- Natural language dates ("today", "tomorrow", "besok", "hari-ini")
- Slot targeting ("malam", "senja", "siang")
- 12-hour AM/PM and 24-hour formats
- Relative offsets ("+2h", "+45m", "+1d")
- Timezone conversions (WIB / UTC+7 default)
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import random
import re
from typing import List, Optional, Tuple

WIB = timezone(timedelta(hours=7))


@dataclass
class GoldenSlot:
    id: str
    name: str
    start_h: int
    start_m: int
    end_h: int
    end_m: int
    weight: float


GOLDEN_SLOTS: List[GoldenSlot] = [
    GoldenSlot(
        id="malam",
        name="Malam (Prime Time)",
        start_h=19,
        start_m=15,
        end_h=20,
        end_m=30,
        weight=0.55,
    ),
    GoldenSlot(
        id="senja",
        name="Senja (Pulang Kerja)",
        start_h=16,
        start_m=20,
        end_h=17,
        end_m=45,
        weight=0.35,
    ),
    GoldenSlot(
        id="siang",
        name="Siang (Istirahat)",
        start_h=11,
        start_m=45,
        end_h=12,
        end_m=45,
        weight=0.10,
    ),
]


@dataclass
class ScheduleInfo:
    local_dt: datetime
    utc_dt: datetime
    youtube_publish_at: str  # ISO 8601 UTC, e.g. "2026-12-12T12:30:00Z"
    unix_timestamp: int
    slot_name: str
    display_24h: str  # e.g. "2026-12-12 19:30 WIB"
    display_12h: str  # e.g. "2026-12-12 07:30 PM WIB"

    def format_summary(self) -> str:
        lines = [
            "==================================================",
            "[SCHEDULE PLANNER]",
            f"Waktu Tayang (24 Jam) : {self.display_24h}",
            f"Waktu Tayang (12 Jam) : {self.display_12h}",
            f"Slot                  : {self.slot_name}",
            f"Target UTC            : {self.youtube_publish_at}",
            "==================================================",
        ]
        return "\n".join(lines)


def _pick_random_golden_time(slot_id: Optional[str] = None) -> Tuple[time, str]:
    if slot_id:
        matched = [s for s in GOLDEN_SLOTS if s.id == slot_id.lower()]
        slot = matched[0] if matched else GOLDEN_SLOTS[0]
    else:
        weights = [s.weight for s in GOLDEN_SLOTS]
        slot = random.choices(GOLDEN_SLOTS, weights=weights, k=1)[0]

    start_total_mins = slot.start_h * 60 + slot.start_m
    end_total_mins = slot.end_h * 60 + slot.end_m
    chosen_total_mins = random.randint(start_total_mins, end_total_mins)
    # Round to nearest 5 minutes so TikTok / YT / FB pickers accept it cleanly
    chosen_total_mins = (chosen_total_mins // 5) * 5
    chosen_h = chosen_total_mins // 60
    chosen_m = chosen_total_mins % 60
    return time(hour=chosen_h, minute=chosen_m, second=0), slot.name


def parse_schedule(
    schedule_str: Optional[str], tz: timezone = WIB, now: Optional[datetime] = None
) -> Optional[ScheduleInfo]:
    """Parses schedule strings into unified ScheduleInfo."""
    if not schedule_str or not schedule_str.strip():
        return None

    clean = schedule_str.strip().lower()
    current_now = now or datetime.now(tz)

    target_date: Optional[date] = None
    target_time: Optional[time] = None
    slot_label = "Manual Time"

    # 1. Relative offset ("+2h", "+30m", "+1d")
    rel_match = re.match(r"^\+(\d+)\s*(m|min|minute|h|hr|hour|d|day)s?$", clean)
    if rel_match:
        amount = int(rel_match.group(1))
        unit = rel_match.group(2)
        if unit.startswith("m"):
            delta = timedelta(minutes=amount)
        elif unit.startswith("h"):
            delta = timedelta(hours=amount)
        else:
            delta = timedelta(days=amount)
        return _build_schedule_info(current_now + delta, "Relative Offset (+)", tz)

    # 2. Natural language dates & slot keywords
    words = clean.split()
    target_slot_keyword: Optional[str] = None
    for w in ["malam", "senja", "sore", "siang"]:
        if w in words:
            target_slot_keyword = "senja" if w == "sore" else w
            words.remove(w)
            break

    remaining_str = " ".join(words).strip()
    if remaining_str in {"tomorrow", "besok"}:
        target_date = current_now.date() + timedelta(days=1)
        remaining_str = ""
    elif remaining_str in {"today", "hari-ini", "hari_ini", "auto"}:
        target_date = current_now.date()
        remaining_str = ""

    # 3. Explicit date (YYYY-MM-DD or YYYY/MM/DD)
    date_match = re.search(r"(\d{4}[-/]\d{1,2}[-/]\d{1,2})", remaining_str)
    if date_match:
        d_str = date_match.group(1).replace("/", "-")
        try:
            target_date = datetime.strptime(d_str, "%Y-%m-%d").date()
            remaining_str = remaining_str.replace(date_match.group(1), "").strip()
        except ValueError:
            pass

    # 4. Explicit time (12h AM/PM or 24h)
    if remaining_str:
        ampm_match = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)", remaining_str)
        if ampm_match:
            hr = int(ampm_match.group(1))
            mn = int(ampm_match.group(2) or 0)
            is_pm = ampm_match.group(3) == "pm"
            if is_pm and hr < 12:
                hr += 12
            elif not is_pm and hr == 12:
                hr = 0
            target_time = time(hour=hr, minute=mn, second=0)
        else:
            h24_match = re.search(r"(\d{1,2})[:.](\d{2})", remaining_str)
            if h24_match:
                hr = int(h24_match.group(1))
                mn = int(h24_match.group(2))
                if 0 <= hr <= 23 and 0 <= mn <= 59:
                    target_time = time(hour=hr, minute=mn, second=0)

    # 5. Combine date & time
    if target_date and not target_time:
        target_time, slot_label = _pick_random_golden_time(target_slot_keyword)
    elif target_time and not target_date:
        today_date = current_now.date()
        cand_dt = datetime.combine(today_date, target_time, tzinfo=tz)
        target_date = today_date + timedelta(days=1) if cand_dt <= current_now + timedelta(minutes=5) else today_date
        slot_label = "Waktu Spesifik Manual"
    elif not target_date and not target_time and target_slot_keyword:
        target_time, slot_label = _pick_random_golden_time(target_slot_keyword)
        cand_dt = datetime.combine(current_now.date(), target_time, tzinfo=tz)
        target_date = current_now.date() + timedelta(days=1) if cand_dt <= current_now + timedelta(minutes=15) else current_now.date()
    elif target_date and target_time:
        slot_label = "Waktu & Tanggal Spesifik"
    else:
        target_date = current_now.date() + timedelta(days=1)
        target_time, slot_label = _pick_random_golden_time(target_slot_keyword)

    combined_dt = datetime.combine(target_date, target_time, tzinfo=tz)
    return _build_schedule_info(combined_dt, slot_label, tz)


def _build_schedule_info(local_dt: datetime, slot_name: str, tz: timezone) -> ScheduleInfo:
    if local_dt.tzinfo is None:
        local_dt = local_dt.replace(tzinfo=tz)

    utc_dt = local_dt.astimezone(timezone.utc)
    return ScheduleInfo(
        local_dt=local_dt,
        utc_dt=utc_dt,
        youtube_publish_at=utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        unix_timestamp=int(utc_dt.timestamp()),
        slot_name=slot_name,
        display_24h=local_dt.strftime("%Y-%m-%d %H:%M WIB"),
        display_12h=local_dt.strftime("%Y-%m-%d %I:%M %p WIB"),
    )
