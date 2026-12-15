"""Build the submission calendar from local research preferences. No network I/O."""
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from backend.shared.profile import get_profile


BEIJING = timezone(timedelta(hours=8))
MILESTONES = ("abstract_deadline", "deadline", "rebuttal_deadline", "decision_deadline")


def _source_timezone(value):
    if value == "AoE":
        return timezone(timedelta(hours=-12))
    if value == "UTC":
        return timezone.utc
    offset = re.fullmatch(r"UTC([+-])(\d{1,2})(?::([0-5]\d))?", value)
    if offset:
        sign, hours, minutes = offset.groups()
        duration = timedelta(hours=int(hours), minutes=int(minutes or 0))
        return timezone(-duration if sign == "-" else duration)
    try:
        return ZoneInfo("America/Los_Angeles" if value == "PT" else value)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ValueError("无法识别时区，请使用 UTC+8、AoE 或有效的 IANA 时区名") from error


def beijing_time(local, zone="UTC+8"):
    """An explicit ISO offset overrides the entry's timezone. Dates end at 23:59:59."""
    if local == "TBD":
        return None
    if not isinstance(local, str):
        raise ValueError("日期须为文本")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", local):
        local += "T23:59:59"
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?", local):
        raise ValueError("请填写 YYYY-MM-DD 或带时间的 ISO 8601 日期")
    try:
        published = datetime.fromisoformat(local.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError("日期或时间无效") from error
    if published.tzinfo is None:
        published = published.replace(tzinfo=_source_timezone(zone))
        if published.utcoffset() != published.replace(fold=1).utcoffset():
            raise ValueError("夏令时切换期间请直接指定 UTC 偏移量")
    return published.astimezone(BEIJING).isoformat()


def _conference(entry):
    if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"].strip():
        raise ValueError("缺少日程名称 name")
    name = entry["name"].strip()
    url = entry.get("url") or ""
    if url:
        parsed = urlsplit(url) if isinstance(url, str) else None
        if not parsed or parsed.scheme not in ("http", "https") or not parsed.hostname or " " in url:
            raise ValueError("链接须为 HTTP 或 HTTPS 地址")
    zone = entry.get("timezone") or "UTC+8"
    if not isinstance(zone, str):
        raise ValueError("时区须为文本")
    _source_timezone(zone)
    timeline = entry.get("timeline", [entry])
    if not isinstance(timeline, list):
        raise ValueError("timeline 须为日程数组")
    rounds = []
    for values in timeline:
        if not isinstance(values, dict):
            raise ValueError("每轮日程须为对象")
        times = []
        for kind in MILESTONES:
            if kind not in values:
                continue
            local = values[kind]
            moment = beijing_time(local, zone)
            times.append(dict(kind=kind, local=local, beijing=moment))
        if not times:
            raise ValueError("请至少填写一个截止日期，例如 deadline")
        rounds.append(dict(milestones=times, comment=str(values.get("comment") or "")))
    if not rounds:
        raise ValueError("请填写截止日期")
    year = str(entry.get("year") or "")
    identifier = str(entry.get("id") or " ".join(filter(None, [name, year])))
    edition = dict(id=identifier, year=year, url=url, timezone=zone, rounds=rounds)
    return dict(id=identifier, name=name, description=str(entry.get("description") or ""),
                category=str(entry.get("category") or ""), source_url=url, editions=[edition])


def _calendar(entries):
    warnings, conferences, seen = [], [], set()
    if not isinstance(entries, list):
        entries = []
        warnings.append("deadlines 需要填写日程数组。")
    for index, entry in enumerate(entries, 1):
        try:
            event = _conference(entry)
            if event["id"] in seen:
                raise ValueError("重名日程请填写不同的 id 或 year")
        except (ValueError, OverflowError, TypeError) as error:
            warnings.append(f"第 {index} 项未显示，{error}。")
            continue
        conferences.append(event)
        seen.add(event["id"])
    return dict(source=dict(name="本地日程"), conferences=conferences, warnings=warnings,
                default_conferences=[item["id"] for item in conferences])


def validate_deadlines(items):
    warnings = _calendar(items)["warnings"]
    if warnings:
        raise ValueError(" ".join(warnings))


def load_deadlines():
    return _calendar(get_profile().get("deadlines", []))
