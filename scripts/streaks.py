"""Derive year-cutoff streak counts from account streak spans and verified days."""

from datetime import date
import pendulum
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from duolingo import read_json


def fetch_streak_data(username, token):
    session = requests.Session()
    session.headers.update({"Accept": "*/*", "User-Agent": "request", "Authorization": "Bearer " + token.strip()})
    session.mount("https://", HTTPAdapter(max_retries=Retry(
        total=3, backoff_factor=1, status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",), raise_on_status=False,
    )))
    profile = read_json(session, f"https://www.duolingo.com/users/{requests.utils.quote(username.strip(), safe='')}")
    user = read_json(session, f"https://android-api.duolingo.cn/2023-05-23/users/{profile['id']}")
    return user.get("streakData") or {}


def streak_date(value):
    if isinstance(value, (int, float)):
        return pendulum.from_timestamp(value / 1000 if value > 100000000000 else value, tz="Asia/Shanghai").date()
    if isinstance(value, str) and value:
        return pendulum.parse(value, tz="Asia/Shanghai").in_timezone("Asia/Shanghai").date()
    return None


def merge_archive(current, archive):
    """Retain already verified year-cutoff records when account history rotates."""
    result = dict(current)
    for year, length in archive.items():
        year = int(year)
        if year in result and isinstance(length, int) and length >= 0:
            result[year] = max(result[year] or 0, length)
    return result


def fetch_archive(repository):
    if not repository:
        return {}
    owner, name = repository.split("/", 1)
    response = requests.get(f"https://{owner}.github.io/{name}/streaks.json", timeout=(10, 30))
    if response.status_code == 404:
        return {}
    response.raise_for_status()
    archive = response.json()
    if archive.get("version") != 1 or archive.get("mode") != "longest":
        raise ValueError("Unsupported published streak archive")
    return archive["years"]


def year_streaks(metadata, history, years, as_of, mode="longest"):
    if mode not in ("longest", "active"):
        raise ValueError("STREAK_MODE must be longest or active")
    active_days = sorted(date.fromisoformat(day) for day, xp in history.items() if xp is not None and xp > 0)
    spans = []
    for name in ("longestStreak", "previousStreak", "currentStreak"):
        record = metadata.get(name)
        if not isinstance(record, dict):
            continue
        start = streak_date(record.get("startDate"))
        end = streak_date(record.get("endDate") or record.get("lastExtendedDate"))
        length = record.get("length")
        if start is None or end is None or not isinstance(length, int) or length < 0:
            continue
        if end < start or length > (end - start).days + 1:
            raise ValueError("Duolingo returned inconsistent streak dates")
        spans.append((start, end, length, name))

    result = {}
    for year in years:
        cutoff = min(date(year, 12, 31), as_of)
        candidates = []
        uncertain = False
        for start, end, length, name in spans:
            if cutoff < start:
                continue
            if mode == "active" and end < cutoff and (cutoff - end).days > 1:
                continue
            if cutoff >= end:
                candidates.append(length)
            elif length == (end - start).days + 1:
                candidates.append((cutoff - start).days + 1)
            else:
                observed = [day for day in active_days if start <= day <= end]
                if len(observed) == length:
                    candidates.append(sum(day <= cutoff for day in observed))
                else:
                    uncertain = True
        if mode == "active" and not candidates and not uncertain:
            result[year] = 0
        else:
            result[year] = max(candidates) if candidates and not uncertain else None
    return result
