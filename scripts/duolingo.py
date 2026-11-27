"""Sync the original Duolingo endpoints into the original six-database template."""

import argparse
from collections import Counter
from datetime import date
import logging
import math
import os

import pendulum
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from dotenv import load_dotenv

from config import xp_properties_type_dict, mistake_properties_type_dict
from notion_helper import NotionHelper
from notion_transport import error_details
import utils


def read_json(session, url):
    response = session.get(url, timeout=(10, 45))
    if not response.ok:
        raise RuntimeError(f"Duolingo HTTP {response.status_code}; check JWT and endpoint availability")
    try:
        return response.json()
    except ValueError:
        raise RuntimeError("Duolingo returned invalid JSON") from None


def normalize_mistake(row, course_id):
    if not isinstance(row, dict):
        raise ValueError("record is not an object")
    identifier = row.get("challengeIdentifier")
    key = identifier.get("generatorId") if isinstance(identifier, dict) else None
    prompt = row.get("prompt")
    missing = []
    if not isinstance(key, str) or not key.strip():
        missing.append("challengeIdentifier.generatorId")
    if not isinstance(prompt, str) or not prompt.strip():
        missing.append("prompt")
    if missing:
        raise ValueError("missing/invalid " + ", ".join(missing))
    timestamp = row.get("timestamp")
    if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)) or not math.isfinite(timestamp):
        raise ValueError("missing/invalid timestamp")
    try:
        pendulum.from_timestamp(timestamp / 1000, tz="Asia/Shanghai")
    except (ValueError, OverflowError, OSError):
        raise ValueError("timestamp outside supported range") from None
    normalized = dict(row)
    # The request is already scoped to a course; some responses omit courseId.
    normalized["courseId"] = row.get("courseId") or str(course_id)
    if not isinstance(normalized["courseId"], str):
        raise ValueError("invalid courseId")
    answer = normalized.get("solutionTranslation")
    if answer is not None and not isinstance(answer, str):
        raise ValueError("invalid solutionTranslation")
    if not answer or not answer.strip():
        answer = normalized.get("maxAICorrectResponse")
        if answer is not None and not isinstance(answer, str):
            raise ValueError("invalid maxAICorrectResponse")
    normalized["solutionTranslation"] = answer if answer and answer.strip() else "多邻国接口未提供答案"
    return key, normalized


def fetch_data(session, username):
    profile = read_json(session, f"https://www.duolingo.com/users/{requests.utils.quote(username, safe='')}")
    user_id = profile.get("id")
    if not user_id:
        raise ValueError("Duolingo profile has no user ID")
    user = read_json(session, f"https://android-api.duolingo.cn/2023-05-23/users/{user_id}")
    streak = (user.get("streakData") or {}).get("length")
    courses = user.get("courses")
    if not isinstance(streak, (int, float)) or not isinstance(courses, list):
        raise ValueError("Duolingo streak or courses response has changed")

    # Refetch history so retries repair partial imports and older corrections.
    today = pendulum.now("Asia/Shanghai").date()
    daily = {}
    for year in range(2011, today.year + 1):
        query = requests.compat.urlencode({
            "startDate": date(year, 1, 1),
            "endDate": min(date(year, 12, 31), today),
            "timezone": "Asia/Shanghai",
        })
        payload = read_json(session, f"https://android-api.duolingo.com/2017-06-30/users/{user_id}/xp_summaries?{query}")
        rows = payload.get("summaries")
        if not isinstance(rows, list):
            raise ValueError("Duolingo summaries response has changed")
        for row in rows:
            day = pendulum.from_timestamp(row["date"], tz="Asia/Shanghai")
            if day.year != year or day.date() > today:
                raise ValueError("Duolingo returned a date outside the requested year")
            key = day.to_date_string()
            if key in daily and row != daily[key]:
                raise ValueError("Duolingo returned conflicting daily records")
            for field in ("gainedXp", "totalSessionTime", "numSessions"):
                if row.get(field) is not None and not isinstance(row[field], (int, float)):
                    raise ValueError(f"Duolingo returned non-numeric {field}")
            daily[key] = row
        print(f"History {year}: {len(rows)} returned dates")

    mistakes = {}
    for course in courses:
        course_id = requests.utils.quote(str(course["id"]), safe="")
        rows = read_json(session, f"https://android-api.duolingo.cn/2017-06-30/mistakes/users/{user_id}/courses/{course_id}?fields=&includeSpeaking=true&limit=100&requestType=INBOX&includeListening=true")
        if not isinstance(rows, list):
            raise ValueError("Duolingo mistakes response has changed")
        print(f"Course mistakes: {len(rows)} returned records (API inbox, limit=100)")
        skipped = Counter()
        answer_sources = Counter()
        course_fallbacks = 0
        for row in rows:
            try:
                key, normalized = normalize_mistake(row, course["id"])
            except ValueError as error:
                skipped[str(error)] += 1
                continue
            course_fallbacks += int(not row.get("courseId"))
            source = "solutionTranslation" if row.get("solutionTranslation") else "maxAICorrectResponse"
            if normalized["solutionTranslation"] == "多邻国接口未提供答案":
                source = "not supplied by API"
            answer_sources[source] += 1
            previous = mistakes.get(key)
            if previous is None or normalized["timestamp"] > previous["timestamp"]:
                mistakes[key] = normalized
        print(f"Course mistakes parsed: {len(rows) - sum(skipped.values())} usable, {course_fallbacks} course IDs supplied from request")
        for reason, count in sorted(skipped.items()):
            print(f"WARNING: skipped {count} mistake records: {reason}")
        print(f"Course answer sources: {dict(answer_sources)}")
        if rows and sum(skipped.values()) == len(rows):
            print("WARNING: this course returned no importable mistakes; learning-history sync will continue")
    return daily, streak, mistakes


def validate_template(helper):
    required = {
        "日": dict(xp_properties_type_dict),
        "错题本": dict(mistake_properties_type_dict),
        "周": {"标题": "title", "日期": "date"},
        "月": {"标题": "title", "日期": "date"},
        "年": {"标题": "title", "日期": "date"},
        "全部": {"标题": "title", "Streak": "number"},
    }
    for name, fields in required.items():
        database_id = helper.database_id_dict.get(name)
        if not database_id:
            raise ValueError(f"Notion missing database: {name}")
        schema = helper.client.databases.retrieve(database_id=database_id)["properties"]
        if name in ("日", "错题本"):
            targets = ["周", "月", "年", "全部"]
            if name == "错题本":
                targets.append("日")
            for target in targets:
                prop = schema.get(target, {})
                if prop.get("type") != "relation" or prop["relation"]["database_id"].replace("-", "") != helper.database_id_dict.get(target, "").replace("-", ""):
                    raise ValueError(f"Notion relation mismatch: {name}.{target}")
        for field, kind in fields.items():
            if schema.get(field, {}).get("type") != kind:
                raise ValueError(f"Notion field mismatch: {name}.{field}, expected {kind}")
    print("Notion template: required databases, fields and relations OK")


def index_pages(helper, database_id, property_name):
    indexed = {}
    for page in helper.query_all(database_id):
        prop = page["properties"][property_name]
        key = "".join(part.get("plain_text", "") for part in prop[prop["type"]])
        if not key:
            raise ValueError(f"Notion has an empty {property_name}; repair the row before syncing")
        if key in indexed:
            raise ValueError(f"Notion has duplicate {property_name}; merge duplicate rows before syncing")
        indexed[key] = page
    return indexed


def same_properties(page, desired):
    for name, expected in desired.items():
        actual = page["properties"].get(name, {})
        kind, value = next(iter(expected.items()))
        if kind in ("title", "rich_text"):
            if "".join(p.get("plain_text", "") for p in actual.get(kind, [])) != "".join(p["text"]["content"] for p in value):
                return False
        elif kind == "relation":
            if set(p["id"].replace("-", "") for p in actual.get(kind, [])) != set(p["id"].replace("-", "") for p in value):
                return False
        elif kind == "date":
            current = actual.get("date")
            if not current or pendulum.parse(current["start"], tz=current.get("time_zone") or "Asia/Shanghai").in_timezone("Asia/Shanghai") != pendulum.parse(value["start"], tz="Asia/Shanghai"):
                return False
        elif kind == "select":
            if (actual.get(kind) or {}).get("name") != value["name"]:
                return False
        elif actual.get(kind) != value:
            return False
    return True


def upsert(helper, database_id, index, key, properties):
    page = index.get(key)
    if page:
        if same_properties(page, properties):
            return "unchanged"
        helper.update_page(page["id"], properties)
        return "updated"
    index[key] = helper.create_page({"database_id": database_id}, properties, {"type": "emoji", "emoji": "📓"})
    return "created"


def ensure_answer_heading(helper, page_id, answer):
    if not isinstance(answer, str) or not answer.strip() or answer == "多邻国接口未提供答案":
        return
    cursor = None
    while True:
        response = helper.client.blocks.children.list(block_id=page_id, start_cursor=cursor)
        for block in response["results"]:
            if block.get("type") == "heading_1":
                text = "".join(part.get("plain_text", part.get("text", {}).get("content", ""))
                               for part in block["heading_1"].get("rich_text", []))
                if text == answer:
                    return
        if not response.get("has_more"):
            break
        cursor = response["next_cursor"]
    heading = utils.get_heading(1, answer)
    # Preserve the full answer instead of the helper's general text truncation.
    heading["heading_1"]["rich_text"] = [
        {"type": "text", "text": {"content": answer[start:start + 2000]}}
        for start in range(0, len(answer), 2000)
    ]
    helper.append_blocks(page_id, [heading])


def synchronize(helper, daily, streak, mistakes):
    # Load both indexes before any writes, detecting duplicates early.
    days = index_pages(helper, helper.day_database_id, "标题")
    errors = index_pages(helper, helper.mistake_database_id, "ID")
    # Validate all date parsing and property conversion before the first write.
    prepared_days = []
    for key, row in sorted(daily.items()):
        day = pendulum.parse(key, tz="Asia/Shanghai")
        properties = utils.get_properties({
            "标题": key, "日期": row["date"], "经验": row.get("gainedXp"),
            "学习时长": row.get("totalSessionTime"), "单元": row.get("numSessions"),
        }, xp_properties_type_dict)
        prepared_days.append((key, day, properties))
    prepared_errors = []
    for key, row in mistakes.items():
        day = pendulum.from_timestamp(row["timestamp"] / 1000, tz="Asia/Shanghai")
        properties = utils.get_properties({
            "问题": row["prompt"], "答案": row.get("solutionTranslation"),
            "时间": row["timestamp"] / 1000, "课程": row["courseId"], "ID": key,
        }, mistake_properties_type_dict)
        prepared_errors.append((key, day, properties))

    counts = {"created": 0, "updated": 0, "unchanged": 0}
    for position, (key, day, properties) in enumerate(prepared_days, 1):
        if position == 1 or position % 50 == 0:
            print(f"Daily sync progress: {position}/{len(prepared_days)}, date={key}, results={counts}")
        helper.get_date_relation(properties, day)
        counts[upsert(helper, helper.day_database_id, days, key, properties)] += 1
    # Mistakes can create date placeholders; reruns fill them by date title.
    print(f"Daily sync finished: {counts}; syncing {len(prepared_errors)} mistakes")
    for key, day, properties in prepared_errors:
        helper.get_date_relation(properties, day, True)
        counts[upsert(helper, helper.mistake_database_id, errors, key, properties)] += 1
    for key, page in errors.items():
        if key in mistakes:
            answer = mistakes[key].get("solutionTranslation")
        else:
            answer = "".join(part.get("plain_text", "")
                             for part in page["properties"].get("答案", {}).get("rich_text", []))
        ensure_answer_heading(helper, page["id"], answer)
    ensure_current_period(helper)
    all_id = helper.get_relation_id("全部", helper.all_database_id, "https://www.notion.so/icons/target_red.svg")
    helper.update_page(all_id, {"Streak": {"number": streak}})
    print(f"Sync completed: {counts}")


def ensure_current_period(helper):
    today = pendulum.now("Asia/Shanghai").start_of("day")
    day_id = helper.get_day_relation_id(today)
    properties = {}
    helper.get_date_relation(properties, today)
    # Only relations are refreshed; existing learning metrics retain their values.
    helper.update_page(day_id, properties)
    print(f"Current day/week/month/year pages ready: {today.to_date_string()}")


def repair_answers(helper, mistakes):
    existing = index_pages(helper, helper.mistake_database_id, "ID")
    count = 0
    for key, row in mistakes.items():
        page = existing.get(key)
        if page is None:
            continue
        properties = utils.get_properties({"答案": row["solutionTranslation"]}, mistake_properties_type_dict)
        if not same_properties(page, properties):
            helper.update_page(page["id"], properties)
            count += 1
    print(f"Existing mistake answers repaired: {count}")


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Read-only API and template validation")
    parser.add_argument("--repair-answers", action="store_true", help="Refresh answers on existing mistake records")
    args = parser.parse_args()
    if args.check and args.repair_answers:
        parser.error("--check and --repair-answers cannot be combined")
    required = ("USER_NAME", "JWT", "NOTION_TOKEN", "NOTION_PAGE")
    missing = [name for name in required if not os.getenv(name, "").strip()]
    if missing:
        raise ValueError("Missing configuration: " + ", ".join(missing))
    for name in required:
        os.environ[name] = os.environ[name].strip()
    session = requests.Session()
    retry = Retry(total=3, backoff_factor=1, status_forcelist=(429, 500, 502, 503, 504), allowed_methods=("GET",), raise_on_status=False)
    session.mount("https://", HTTPAdapter(max_retries=retry))
    session.headers.update({"Accept": "*/*", "User-Agent": "request", "Authorization": "Bearer " + os.environ["JWT"].strip()})
    helper = NotionHelper()
    validate_template(helper)
    daily, streak, mistakes = fetch_data(session, os.environ["USER_NAME"].strip())
    print(f"Fetched: {len(daily)} dates, {len(mistakes)} unique mistakes, streak={streak}")
    if args.repair_answers:
        repair_answers(helper, mistakes)
        ensure_current_period(helper)
        return
    if args.check or os.getenv("CHECK_ONLY") == "1":
        index_pages(helper, helper.day_database_id, "标题")
        index_pages(helper, helper.mistake_database_id, "ID")
        print("Read-only check completed")
        return
    synchronize(helper, daily, streak, mistakes)


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    try:
        main()
    except Exception as error:
        print("Sync failed: " + error_details(error))
        raise SystemExit(1)
