from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from update_template import update_template


class TemplateTests(unittest.TestCase):
    def helper(self, url):
        self.rows = [
            {"id": "heading", "type": "heading_2", "heading_2": {"rich_text": [{"plain_text": "统计"}]}},
            {"id": "chart", "type": "embed", "embed": {"url": url}},
        ]
        client = Mock()
        client.blocks.children.list.side_effect = lambda **kwargs: {"results": self.rows, "has_more": False}
        helper = SimpleNamespace(client=client, page_id="parent", database_id_dict={"日": "day", "周": "week", "月": "month"}, update_heatmap=Mock())
        return helper

    def test_updates_existing_embed_and_adds_linked_history_navigation(self):
        helper = self.helper("https://i.notionhub.app/v1/heatmap/duolingo/demo")
        url = "https://example.github.io/duolingo-notion/"
        update_template(helper, url)
        helper.update_heatmap.assert_called_once_with("chart", url)
        body = helper.client.request.call_args.kwargs["body"]
        self.assertEqual(body["after"], "heading")
        links = body["children"][0]["paragraph"]["rich_text"]
        self.assertEqual([p["text"]["content"] for p in links if "link" in p["text"]], ["日", "周", "月"])

    def test_repeat_update_is_idempotent(self):
        url = "https://example.github.io/duolingo-notion/"
        helper = self.helper(url)
        self.rows.append({"id": "links", "type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "历史记录 · 日 · 周 · 月"}]}})
        update_template(helper, url)
        helper.update_heatmap.assert_not_called()
        helper.client.request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
