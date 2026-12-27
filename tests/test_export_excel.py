from __future__ import annotations

import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

from openpyxl import load_workbook
from PIL import Image

from export.context import ExportContext
from export.excel_exporter import export_excel, save_excel


FIXTURE_DIR = Path(__file__).parent / "fixtures"


class ExportExcelTests(unittest.TestCase):
    def test_export_excel_from_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            posts = json.loads((FIXTURE_DIR / "sample_selected_posts.json").read_text(encoding="utf-8"))
            posts[0]["image_local_paths"] = str(run_dir / "missing.jpg")
            ctx = ExportContext(run_dir=run_dir, selected_posts=posts, all_posts=posts, config={}, stats={})
            path = export_excel(ctx)
            self.assertTrue(path.exists())
            workbook = load_workbook(path)
            headers = [cell.value for cell in workbook.active[1]]
            self.assertIn("作者昵称", headers)
            self.assertIn("帖子内容", headers)
            workbook.close()
            self.assertTrue(any("missing.jpg" in w for w in ctx.warnings))

    def test_mpo_with_jpeg_name_is_embedded_as_the_first_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            photo = root / "photo.jpg"
            front = Image.new("RGB", (360, 180), "red")
            back = Image.new("RGB", (360, 180), "blue")
            if "MPO" not in Image.SAVE_ALL:
                Image.init()
            if "MPO" not in Image.SAVE_ALL:
                self.skipTest("当前 Pillow 版本无法创建多帧 MPO 测试文件")
            front.save(photo, format="MPO", save_all=True, append_images=[back])
            original = photo.read_bytes()
            with Image.open(photo) as source:
                self.assertEqual((source.format, source.n_frames), ("MPO", 2))
                pixel = source.getpixel((0, 0))
            jpg = root / "ordinary.jpg"
            back.save(jpg)
            rows = [dict(post_id="1", image_local_paths=f"{photo} | {jpg}")]
            ctx = ExportContext(root, rows, rows, {}, {})
            path = export_excel(ctx)
            self.assertEqual(ctx.warnings, [])
            self.assertEqual(photo.read_bytes(), original)
            with ZipFile(path) as archive:
                self.assertIsNone(archive.testzip())
                self.assertNotIn(b".mpo", archive.read("[Content_Types].xml").lower())
                self.assertEqual(archive.read("xl/media/image2.jpeg"), jpg.read_bytes())
                with Image.open(BytesIO(archive.read("xl/media/image1.png"))) as saved:
                    self.assertEqual(saved.format, "PNG")
                    self.assertEqual(saved.size, (360, 180))
                    self.assertEqual(saved.getpixel((0, 0)), pixel)
            workbook = load_workbook(path)
            try:
                self.assertEqual(len(workbook.active._images), 2)
            finally:
                workbook.close()

    def test_non_native_comment_image_and_one_bad_file_do_not_break_workbook(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = root / "image.dat"
            bad = root / "broken.jpg"
            bad.write_bytes(b"invalid")
            Image.new("RGB", (17, 23), "green").save(good, format="BMP")
            rows = [dict(post_id="1", image_local_paths=str(bad), comment_image_local_paths=str(good))]
            ctx = ExportContext(root, rows, rows, {}, {})
            path = export_excel(ctx)
            self.assertTrue(any("broken.jpg" in w for w in ctx.warnings))
            with ZipFile(path) as archive:
                self.assertTrue(archive.read("xl/media/image1.png").startswith(b"\x89PNG"))

    def test_failed_save_keeps_previous_workbook_and_removes_temp_file(self):
        def fail(stream):
            stream.write(b"partial")
            raise OSError("write interrupted")

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "weibo_posts.xlsx"
            path.write_bytes(b"previous")
            workbook = Mock()
            workbook.save.side_effect = fail
            with self.assertRaises(OSError):
                save_excel(workbook, path)
            self.assertEqual(path.read_bytes(), b"previous")
            self.assertEqual(list(path.parent.iterdir()), [path])


if __name__ == "__main__":
    unittest.main()
