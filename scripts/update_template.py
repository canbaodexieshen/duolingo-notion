"""Connect the existing template to its Pages heatmap and historical databases."""

import argparse
import os
from urllib.parse import urlparse

from notion_helper import NotionHelper
from notion_transport import error_details


def read_layout(client, parent):
    entries = []
    cursor = None
    while True:
        result = client.blocks.children.list(block_id=parent, start_cursor=cursor)
        for block in result["results"]:
            entries.append((parent, block))
            if block.get("has_children") and block["type"] != "child_database":
                entries.extend(read_layout(client, block["id"]))
        cursor = result.get("next_cursor")
        if not result.get("has_more"):
            return entries


def update_template(helper, heatmap_url):
    parsed = urlparse(heatmap_url)
    if parsed.scheme != "https" or not parsed.hostname or not parsed.hostname.endswith(".github.io"):
        raise ValueError("HEATMAP_URL must be an HTTPS GitHub Pages URL")
    entries = read_layout(helper.client, helper.page_id)
    embeds = []
    statistics = None
    has_history_links = False
    for parent, block in entries:
        kind = block["type"]
        value = block.get(kind, {})
        text = "".join(part.get("plain_text", part.get("text", {}).get("content", "")) for part in value.get("rich_text", []))
        if kind == "heading_2" and text == "统计":
            statistics = (parent, block["id"])
        if kind == "paragraph" and text.startswith("历史记录 · "):
            has_history_links = True
        if kind == "embed":
            url = value.get("url", "")
            if url.startswith(("https://heatmap.malinkang.com/", "https://i.notionhub.app/v1/heatmap/duolingo/")) or url.rstrip("/") == heatmap_url.rstrip("/"):
                embeds.append(block)
    if len(embeds) != 1:
        raise ValueError("Expected exactly one existing Duolingo heatmap embed")
    if embeds[0]["embed"]["url"] != heatmap_url:
        helper.update_heatmap(embeds[0]["id"], heatmap_url)
    print("Notion heatmap embed connected to GitHub Pages")

    if has_history_links:
        return
    rich_text = [{"type": "text", "text": {"content": "历史记录 · "}}]
    for index, name in enumerate(("日", "周", "月")):
        if index:
            rich_text.append({"type": "text", "text": {"content": " · "}})
        rich_text.append({"type": "text", "text": {
            "content": name,
            "link": {"url": "https://www.notion.so/" + helper.database_id_dict[name].replace("-", "")},
        }})
    block = {"object": "block", "type": "paragraph", "paragraph": {"rich_text": rich_text}}
    parent, after = statistics or (helper.page_id, None)
    body = {"children": [block]}
    if after:
        body["after"] = after
    # Use the legacy endpoint shape used by the verified template.
    helper.client.request(path=f"blocks/{parent}/children", method="PATCH", body=body)
    print("Historical day/week/month navigation added")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--heatmap-url", default=os.getenv("HEATMAP_URL"))
    args = parser.parse_args()
    if not args.heatmap_url:
        parser.error("Set HEATMAP_URL or --heatmap-url")
    update_template(NotionHelper(), args.heatmap_url)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("Template update failed: " + error_details(error))
        raise SystemExit(1)
