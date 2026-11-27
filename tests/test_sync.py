import copy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import pendulum

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import duolingo
from notion_helper import NotionHelper


class MemoryNotion:
    def __init__(self):
        self.rows = {}
        self.counter = 0
        self.fail_at = None
        self.updates = []
        self.children = {}
        self.databases = SimpleNamespace(query=self.query)
        self.pages = SimpleNamespace(create=self.create, update=self.update)
        self.blocks = SimpleNamespace(children=SimpleNamespace(
            list=lambda block_id, **kwargs: {"results": copy.deepcopy(self.children.get(block_id, [])), "has_more": False},
            append=self.append_blocks))

    def append_blocks(self, block_id, children):
        self.children.setdefault(block_id, []).extend(copy.deepcopy(children))
        return {"results": children}

    def query(self, database_id, filter=None, **kwargs):
        results = [p for p in self.rows.values() if p["database_id"] == database_id]
        if filter:
            name = filter["property"]
            kind = next(k for k in filter if k != "property")
            value = filter[kind]["equals"]
            results = [p for p in results if "".join(t["plain_text"] for t in p["properties"].get(name, {}).get(kind, [])) == value]
        return {"results": copy.deepcopy(results), "has_more": False}

    def create(self, parent, properties, **kwargs):
        if self.fail_at == self.counter:
            raise TimeoutError("simulated interrupted import")
        self.counter += 1
        page_id = str(self.counter)
        self.rows[page_id] = {"id": page_id, "database_id": parent["database_id"], "properties": {}}
        self.update(page_id, properties)
        return copy.deepcopy(self.rows[page_id])

    def update(self, page_id, properties):
        properties = copy.deepcopy(properties)
        for prop in properties.values():
            kind = next(iter(prop))
            if kind in ("title", "rich_text"):
                for part in prop[kind]:
                    part["plain_text"] = part["text"]["content"]
            prop["type"] = kind
        self.rows[page_id]["properties"].update(properties)
        self.updates.append(page_id)
        return copy.deepcopy(self.rows[page_id])


def make_helper(client):
    helper = NotionHelper.__new__(NotionHelper)
    helper.client = client
    helper._NotionHelper__cache = {}
    for attr in ("day", "week", "month", "year", "all", "mistake"):
        setattr(helper, attr + "_database_id", attr)
    return helper


def history():
    stamp = pendulum.datetime(2024, 2, 22, tz="Asia/Shanghai").timestamp()
    return {
        "2024-02-22": {"date": stamp, "gainedXp": 10, "totalSessionTime": 30, "numSessions": 1},
        "2024-02-23": {"date": stamp + 86400},
    }


def mistakes():
    return {"question-1": {
        "prompt": "Example", "solutionTranslation": "Answer",
        "timestamp": pendulum.datetime(2024, 2, 24, tz="Asia/Shanghai").timestamp() * 1000,
        "courseId": "DUOLINGO_EN_ZH-CN",
    }}


class SyncTests(unittest.TestCase):
    def test_answer_heading_backfills_existing_pages_without_duplicate_or_note_changes(self):
        client = MemoryNotion()
        helper = make_helper(client)
        duolingo.synchronize(helper, {}, 2, mistakes())
        page_id = client.query("mistake")["results"][0]["id"]
        note = {"type": "paragraph", "paragraph": {"rich_text": [{"text": {"content": "My note"}}]}}
        client.children[page_id] = [copy.deepcopy(note)]
        for _ in range(2):
            # Old mistakes outside the current API inbox also get a heading.
            duolingo.synchronize(helper, {}, 2, {})
        blocks = client.children[page_id]
        self.assertEqual(blocks[0], note)
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[1]["type"], "heading_1")
        self.assertEqual(blocks[1]["heading_1"]["rich_text"][0]["text"]["content"], "Answer")

    def test_missing_answer_does_not_add_body_or_call_blocks_api(self):
        helper = unittest.mock.Mock()
        for answer in (None, "", "  ", "多邻国接口未提供答案"):
            duolingo.ensure_answer_heading(helper, "page", answer)
        helper.client.blocks.children.list.assert_not_called()
        helper.append_blocks.assert_not_called()

    def test_answer_heading_checks_all_pages_and_preserves_long_answer(self):
        helper = unittest.mock.Mock()
        answer = "答案" * 1500
        heading = {"type": "heading_1", "heading_1": {"rich_text": [{"plain_text": answer}]}}
        helper.client.blocks.children.list.side_effect = [
            {"results": [], "has_more": True, "next_cursor": "next"},
            {"results": [heading], "has_more": False},
        ]
        duolingo.ensure_answer_heading(helper, "page", answer)
        helper.append_blocks.assert_not_called()
        self.assertEqual(helper.client.blocks.children.list.call_args.kwargs["start_cursor"], "next")
        helper.client.blocks.children.list.side_effect = None
        helper.client.blocks.children.list.return_value = {"results": [], "has_more": False}
        duolingo.ensure_answer_heading(helper, "page", answer)
        saved = helper.append_blocks.call_args.args[1][0]["heading_1"]["rich_text"]
        self.assertEqual("".join(p["text"]["content"] for p in saved), answer)

    def test_max_ai_correct_response_fills_missing_translation(self):
        row = {**mistakes()["question-1"], "challengeIdentifier": {"generatorId": "question-1"}, "solutionTranslation": None, "maxAICorrectResponse": "Correct answer"}
        _, normalized = duolingo.normalize_mistake(row, "course")
        self.assertEqual(normalized["solutionTranslation"], "Correct answer")
        row["solutionTranslation"] = "Existing translation"
        _, normalized = duolingo.normalize_mistake(row, "course")
        self.assertEqual(normalized["solutionTranslation"], "Existing translation")

    def test_absent_answer_has_explicit_source_status(self):
        row = {**mistakes()["question-1"], "challengeIdentifier": {"generatorId": "question-1"}, "solutionTranslation": None}
        _, normalized = duolingo.normalize_mistake(row, "course")
        self.assertEqual(normalized["solutionTranslation"], "多邻国接口未提供答案")

    def test_answer_repair_updates_existing_pages_only(self):
        client = MemoryNotion()
        helper = make_helper(client)
        duolingo.synchronize(helper, history(), 2, mistakes())
        total = len(client.rows)
        client.updates.clear()
        updated = mistakes()
        updated["question-1"]["solutionTranslation"] = "Corrected answer"
        updated["not-imported"] = {**updated["question-1"]}
        duolingo.repair_answers(helper, updated)
        self.assertEqual(len(client.rows), total)
        self.assertEqual(len(client.updates), 1)
        self.assertEqual(client.query("mistake")["results"][0]["properties"]["答案"]["rich_text"][0]["plain_text"], "Corrected answer")

    def test_missing_course_id_uses_request_course(self):
        row = {
            **mistakes()["question-1"],
            "challengeIdentifier": {"generatorId": "question-1"},
        }
        del row["courseId"]
        key, normalized = duolingo.normalize_mistake(row, "DUOLINGO_EN_ZH-CN")
        self.assertEqual(key, "question-1")
        self.assertEqual(normalized["courseId"], "DUOLINGO_EN_ZH-CN")
        self.assertNotIn("courseId", row)

    def test_missing_mistake_fields_have_specific_reason(self):
        with self.assertRaisesRegex(ValueError, "generatorId, prompt"):
            duolingo.normalize_mistake({"timestamp": 1234}, "course")

    def test_incomplete_mistake_does_not_abort_history_or_other_courses(self):
        good = {**mistakes()["question-1"], "challengeIdentifier": {"generatorId": "question-1"}}
        del good["courseId"]
        def response(session, url):
            if "/users/example" in url:
                return {"id": 1}
            if "2023-05-23" in url:
                return {"streakData": {"length": 2}, "courses": [{"id": "course-a"}, {"id": "course-b"}]}
            if "xp_summaries" in url:
                return {"summaries": list(history().values()) if "startDate=2024" in url else []}
            if "/courses/course-a?" in url:
                return [{"timestamp": 1234}, good]
            return [{**good, "challengeIdentifier": {"generatorId": "question-2"}}]
        with patch.object(duolingo, "read_json", side_effect=response):
            daily, streak, errors = duolingo.fetch_data(None, "example")
        self.assertEqual(len(daily), 2)
        self.assertEqual(streak, 2)
        self.assertEqual(set(errors), {"question-1", "question-2"})
        self.assertEqual(errors["question-1"]["courseId"], "course-a")
        self.assertEqual(errors["question-2"]["courseId"], "course-b")

    def test_repeat_run_and_mistake_placeholder_backfill(self):
        client = MemoryNotion()
        duolingo.synchronize(make_helper(client), history(), 2, mistakes())
        count = len(client.rows)
        client.updates.clear()
        duolingo.synchronize(make_helper(client), history(), 2, mistakes())
        self.assertEqual(len(client.rows), count)
        self.assertEqual(len(client.updates), 2)  # Current period relations and streak.
        daily = history()
        daily["2024-02-24"] = {"date": mistakes()["question-1"]["timestamp"] / 1000, "gainedXp": 20}
        duolingo.synchronize(make_helper(client), daily, 3, mistakes())
        self.assertEqual(len(client.rows), count)
        rows = client.query("day")["results"]
        self.assertEqual(sum(p["properties"].get("经验", {}).get("number", 0) for p in rows), 30)

    def test_partial_import_retry_preserves_unique_rows(self):
        client = MemoryNotion()
        client.fail_at = 5
        with self.assertRaises(TimeoutError):
            duolingo.synchronize(make_helper(client), history(), 2, mistakes())
        client.fail_at = None
        duolingo.synchronize(make_helper(client), history(), 2, mistakes())
        expected = MemoryNotion()
        duolingo.synchronize(make_helper(expected), history(), 2, mistakes())
        self.assertEqual(len(client.rows), len(expected.rows))

    def test_unknown_metrics_preserve_existing_values(self):
        client = MemoryNotion()
        duolingo.synchronize(make_helper(client), history(), 2, {})
        daily = history()
        daily["2024-02-22"].pop("gainedXp")
        duolingo.synchronize(make_helper(client), daily, 2, {})
        rows = client.query("day")["results"]
        self.assertEqual(sum(p["properties"].get("经验", {}).get("number", 0) for p in rows), 10)
        self.assertEqual(sum("经验" in p["properties"] for p in rows), 1)

    def test_bad_mistake_date_fails_before_writing(self):
        client = MemoryNotion()
        errors = mistakes()
        errors["question-1"]["timestamp"] = "invalid"
        with self.assertRaises(TypeError):
            duolingo.synchronize(make_helper(client), history(), 2, errors)
        self.assertEqual(client.rows, {})

    def test_current_period_created_without_learning_metrics_and_reused(self):
        client = MemoryNotion()
        now = pendulum.datetime(2026, 11, 27, 1, tz="Asia/Shanghai")
        with patch.object(duolingo.pendulum, "now", return_value=now):
            duolingo.ensure_current_period(make_helper(client))
            count = len(client.rows)
            duolingo.ensure_current_period(make_helper(client))
        self.assertEqual(len(client.rows), count)
        days = client.query("day")["results"]
        self.assertEqual(len(days), 1)
        self.assertNotIn("经验", days[0]["properties"])
        self.assertNotIn("学习时长", days[0]["properties"])
        self.assertEqual(set(days[0]["properties"]) & {"年", "月", "周", "全部"}, {"年", "月", "周", "全部"})
        props = {"经验": {"number": 25}, "学习时长": {"number": 60}, "单元": {"number": 1}}
        client.update(days[0]["id"], props)
        with patch.object(duolingo.pendulum, "now", return_value=now):
            duolingo.ensure_current_period(make_helper(client))
        self.assertEqual(client.query("day")["results"][0]["properties"]["经验"]["number"], 25)

    def test_duplicate_existing_date_rejected(self):
        client = MemoryNotion()
        props = {"标题": {"title": [{"text": {"content": "2024-02-22"}}]}}
        client.create({"database_id": "day"}, props)
        client.create({"database_id": "day"}, props)
        with self.assertRaises(ValueError):
            duolingo.synchronize(make_helper(client), history(), 2, {})
        self.assertEqual(len(client.rows), 2)

    def test_block_pagination(self):
        client = MemoryNotion()
        children = unittest.mock.Mock(side_effect=[
            {"results": [{"id": "nested", "type": "toggle", "has_children": False}], "has_more": True, "next_cursor": "cursor"},
            {"results": [{"id": "day", "type": "child_database", "child_database": {"title": "日"}}], "has_more": False},
        ])
        client.blocks = SimpleNamespace(children=SimpleNamespace(list=children))
        helper = make_helper(client)
        helper.database_id_dict = {}
        helper.search_database("root")
        self.assertEqual(helper.database_id_dict, {"日": "day"})
        self.assertEqual(children.call_args_list[1].kwargs["start_cursor"], "cursor")

    def test_check_mode_never_writes(self):
        client = MemoryNotion()
        helper = make_helper(client)
        settings = {"USER_NAME": "example", "JWT": "test-jwt", "NOTION_TOKEN": "test-notion", "NOTION_PAGE": "test-page"}
        with patch.dict("os.environ", settings), patch.object(sys, "argv", ["duolingo.py", "--check"]), patch.object(duolingo, "NotionHelper", return_value=helper), patch.object(duolingo, "validate_template"), patch.object(duolingo, "fetch_data", return_value=(history(), 2, mistakes())):
            duolingo.main()
        self.assertEqual(client.rows, {})

    def test_source_failure_stops_before_writes(self):
        client = MemoryNotion()
        settings = {"USER_NAME": "example", "JWT": "test-jwt", "NOTION_TOKEN": "test-notion", "NOTION_PAGE": "test-page"}
        with patch.dict("os.environ", settings), patch.object(sys, "argv", ["duolingo.py"]), patch.object(duolingo, "NotionHelper", return_value=make_helper(client)), patch.object(duolingo, "validate_template"), patch.object(duolingo, "fetch_data", side_effect=RuntimeError("Duolingo HTTP 401")):
            with self.assertRaises(RuntimeError):
                duolingo.main()
        self.assertEqual(client.rows, {})


if __name__ == "__main__":
    unittest.main()
