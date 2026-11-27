"""Build the original GitHubPoster heatmap as a credential-free static site."""

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

import pendulum
from github_heatmap.poster import Poster
from github_heatmap.drawer import Drawer
from github_heatmap.loader.notion_loader import NotionLoader
from github_heatmap.config import (
    MARGIN_LEFT, MARGIN_TOP, HEAD_FONT_SIZE, YEAR_FONT_SIZE,
    MONTH_FONT_SIZE, DOM_BOX_PADING, DOM_BOX_TUPLE,
)
from notion_helper import NotionHelper
from notion_transport import error_details
from streaks import fetch_streak_data, year_streaks, fetch_archive, merge_archive


def history_from_pages(pages):
    history = {}
    for page in pages:
        props = page["properties"]
        date = props["日期"].get("date")
        if not date:
            continue
        day = pendulum.parse(date["start"], tz=date.get("time_zone") or "Asia/Shanghai").in_timezone("Asia/Shanghai").to_date_string()
        value = props["经验"].get("number")
        if value is not None and (not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0):
            raise ValueError("Invalid XP value in Notion")
        if day in history:
            raise ValueError("Duplicate dates in Notion daily database")
        history[day] = value
    return history


def xp_color(value):
    if value <= 0:
        return "#ebedf0"
    if value <= 10:
        return "#9be9a8"
    if value <= 30:
        return "#40c463"
    if value <= 50:
        return "#30a14e"
    return "#216e39"


def style_svg(target, history, streaks):
    namespace = "http://www.w3.org/2000/svg"
    ET.register_namespace("", namespace)
    tree = ET.parse(target)
    for text in tree.getroot().findall(f"{{{namespace}}}text"):
        content = text.text or ""
        if len(content) >= 5 and content[:4].isdigit() and content[4] == ":":
            year = int(content[:4])
            xp = sum(value or 0 for day, value in history.items() if day.startswith(f"{year}-"))
            streak = streaks.get(year)
            suffix = f"连胜{streak}天" if streak is not None else "连胜数据不足"
            text.text = f"{year}: {xp:g} · {suffix}"
    for cell in tree.getroot().iter(f"{{{namespace}}}rect"):
        title = cell.find(f"{{{namespace}}}title")
        if title is None:
            continue
        day = (title.text or "")[:10]
        value = history.get(day)
        cell.set("fill", xp_color(value or 0))
        cell.set("data-date", day)
        if value is not None:
            cell.set("data-xp", f"{value:g}")
        title.text = f"{day} - {value:g} 经验" if value is not None else f"{day} - 无记录"
    tree.write(target, encoding="utf-8", xml_declaration=True)


def draw_heatmap(history, years, target, streaks=None):
    tracks = {day: value or 0 for day, value in history.items() if int(day[:4]) in years}
    # Reuse the original loader's quantile thresholds without making API requests.
    loader = NotionLoader(years[0], years[-1], "notion")
    loader.number_by_date_dict.update(tracks)
    loader.number_list = list(loader.number_by_date_dict.values())
    loader.make_special_number()
    poster = Poster()
    poster.title = "多邻国"
    poster.units = "经验"
    poster.colors = {
        "background": "#FFFFFF", "text": "#000000", "track": "#ACE7AE",
        "special": "#69C16E", "special2": "#549F57", "dom": "#EBEDF0",
    }
    poster.special_number = {
        "special_number1": loader.special_number1,
        "special_number2": loader.special_number2,
    }
    poster.set_tracks(loader.number_by_date_dict, years, ["notion"])
    poster.width = MARGIN_LEFT * 2 + (DOM_BOX_PADING + DOM_BOX_TUPLE[0]) * 53
    poster.height = MARGIN_TOP + HEAD_FONT_SIZE + len(years) * (
        YEAR_FONT_SIZE + MONTH_FONT_SIZE + DOM_BOX_PADING * 3
        + (DOM_BOX_PADING + DOM_BOX_TUPLE[0]) * 7
    )
    poster.draw(Drawer(poster), str(target))
    style_svg(target, history, streaks or {})


def build_site(history, output, streaks=None):
    if not history:
        raise ValueError("Notion daily database has no dated records")
    output.mkdir(parents=True, exist_ok=True)
    current_year = pendulum.now("Asia/Shanghai").year
    years = sorted({int(day[:4]) for day in history} | {current_year})
    (output / "study_heatmap").mkdir(exist_ok=True)
    (output / "old_heatmap").mkdir(exist_ok=True)
    for year in years:
        path = output / f"heatmap-{year}.svg"
        draw_heatmap(history, [year], path, streaks)
        destination = output / "study_heatmap" / "main.svg" if year == current_year else output / "old_heatmap" / f"{year}.svg"
        shutil.copyfile(path, destination)
    draw_heatmap(history, list(range(years[0], years[-1] + 1)), output / "heatmap.svg", streaks)
    (output / "years.json").write_text(json.dumps({
        "years": years, "default_year": current_year,
    }), encoding="utf-8")
    (output / "study_heatmap" / "years.json").write_text(json.dumps({
        "years": sorted(years, reverse=True), "current": current_year,
    }), encoding="utf-8")
    (output / "streaks.json").write_text(json.dumps({
        "version": 1, "mode": os.getenv("STREAK_MODE", "longest"),
        "as_of": pendulum.now("Asia/Shanghai").to_date_string(),
        "years": streaks or {},
    }), encoding="utf-8")
    shutil.copyfile(Path(__file__).resolve().parents[1] / "web" / "index.html", output / "index.html")
    shutil.copyfile(output / "index.html", output / "study.html")
    (output / ".nojekyll").touch()
    print(f"Heatmap built: {len(history)} dates, years {years}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("site"))
    parser.add_argument("--history-file", type=Path, help="Build from a local date-to-XP JSON export")
    args = parser.parse_args()
    if args.history_file:
        history = json.loads(args.history_file.read_text(encoding="utf-8"))
        streaks = {}
    else:
        if not all(os.getenv(name, "").strip() for name in ("NOTION_TOKEN", "NOTION_PAGE")):
            raise ValueError("Missing NOTION_TOKEN or NOTION_PAGE")
        helper = NotionHelper()
        if not helper.day_database_id:
            raise ValueError("Missing Notion daily database")
        history = history_from_pages(helper.query_all(helper.day_database_id))
        if not all(os.getenv(name, "").strip() for name in ("USER_NAME", "JWT")):
            raise ValueError("Missing USER_NAME or JWT for year-cutoff streak summaries")
        metadata = fetch_streak_data(os.environ["USER_NAME"], os.environ["JWT"])
        today = pendulum.now("Asia/Shanghai").date()
        years = sorted({int(day[:4]) for day in history} | {today.year})
        mode = os.getenv("STREAK_MODE", "longest")
        streaks = year_streaks(metadata, history, years, today, mode)
        if mode == "longest":
            streaks = merge_archive(streaks, fetch_archive(os.getenv("GITHUB_REPOSITORY")))
        print("Year-cutoff streak counts: " + json.dumps(streaks))
    build_site(history, args.output, streaks)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("Heatmap build failed: " + error_details(error))
        raise SystemExit(1)
