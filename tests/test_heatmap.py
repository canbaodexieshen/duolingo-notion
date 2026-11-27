from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_heatmap import history_from_pages, draw_heatmap, style_svg


class HeatmapTests(unittest.TestCase):
    def test_reading_style_preserves_original_experience_color_rules(self):
        history = {f"2024-01-{day:02d}": value for day, value in enumerate([0, 1, 10, 20, 30, 40, 50, 70, 100, 200, 500], 1)}
        namespace = {"s": "http://www.w3.org/2000/svg"}
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "chart.svg"
            with patch("build_heatmap.style_svg"):
                draw_heatmap(history, [2024], target)
            def colors():
                return {
                    rect.find("s:title", namespace).text[:10]: rect.get("fill").lower()
                    for rect in ET.parse(target).getroot().findall("s:rect", namespace)
                    if rect.find("s:title", namespace) is not None
                }
            before = colors()
            style_svg(target, history, {2024: 10})
            self.assertEqual(colors(), before)

    def page(self, xp):
        return {"id": "private-page-id", "properties": {
            "日期": {"date": {"start": "2024-02-29T00:00:00", "time_zone": "Asia/Shanghai"}},
            "经验": {"number": xp},
        }}

    def test_export_preserves_unknown_xp_and_excludes_page_identifiers(self):
        self.assertEqual(history_from_pages([self.page(None)]), {"2024-02-29": None})

    def test_duplicate_dates_rejected(self):
        with self.assertRaises(ValueError):
            history_from_pages([self.page(10), self.page(20)])

    def test_original_renderer_contains_leap_day_and_green_palette(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "heatmap.svg"
            draw_heatmap({"2024-02-29": 20}, [2024], target, {2024: 10})
            root = ET.parse(target).getroot()
            content = "".join(root.itertext())
            self.assertIn("2024-02-29 - 20 经验", content)
            self.assertIn("2024: 20 · 连胜10天", content)
            colors = {element.attrib.get("fill", "").lower() for element in root.iter()}
            self.assertTrue(colors & {"#ace7ae", "#69c16e", "#549f57"})
            self.assertNotIn("private-page-id", target.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
