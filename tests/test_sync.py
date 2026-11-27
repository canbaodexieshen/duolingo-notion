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
        self.databases = SimpleNamespace(query=self.query)
        self.pages = SimpleNamespace(create=self.create, update=self.update)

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
    def test_repeat_run_and_mistake_placeholder_backfill(self):
        client = MemoryNotion()
        duolingo.synchronize(make_helper(client), history(), 2, mistakes())
        count = len(client.rows)
        client.updates.clear()
        duolingo.synchronize(make_helper(client), history(), 2, mistakes())
        self.assertEqual(len(client.rows), count)
        self.assertEqual(len(client.updates), 1)  # Current streak refresh only.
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
