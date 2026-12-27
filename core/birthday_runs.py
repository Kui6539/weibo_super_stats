"""Web integration for birthday review packages and offline selection exports."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re

from core.config import ROOT_DIR, load_saved_config
from core.paths import normalize_output_dir

PACKAGE_NAME = re.compile(r"birthday_(\d{4})(?:_(\d{8})_(\d{6})_\d{6})?")


def new_package(root: Path, year: int) -> Path:
    # Never overwrite the original year's manual edits, screened set or final issues.
    folder = root.resolve() / f"birthday_{year}_{datetime.now():%Y%m%d_%H%M%S_%f}"
    folder.mkdir(parents=True, exist_ok=False)
    return folder


def package_roots():
    project = (ROOT_DIR / "output").resolve()
    configured = normalize_output_dir(load_saved_config().get("output_dir") or project).resolve()
    return {project, configured}


def resolve_package(value) -> Path:
    path = Path(str(value or "")).resolve()
    if not PACKAGE_NAME.fullmatch(path.name) or path.parent not in package_roots():
        raise ValueError("请选择项目或当前导出目录中的生贺审核包。")
    for name in ("birthday_candidates.json", "birthday_review.html"):
        file = path / name
        if not file.is_file() or file.resolve().parent != path:
            raise ValueError("生贺审核包不完整，请先完成候选采集。")
    return path


def list_packages():
    rows = []
    for root in package_roots():
        if not root.is_dir():
            continue
        for folder in root.glob("birthday_*"):
            match = PACKAGE_NAME.fullmatch(folder.name)
            if not match or folder.resolve() != folder:
                continue
            if not all(
                (folder / name).is_file() for name in ("birthday_candidates.json", "birthday_review.html")
            ):
                continue
            year, day, clock = match.groups()
            label = f"{year} 年 · 原审核包"
            if day:
                label = f"{year} 年 · {day[:4]}-{day[4:6]}-{day[6:]} {clock[:2]}:{clock[2:4]}:{clock[4:]}"
            if root != (ROOT_DIR / "output").resolve():
                label += " · 自定义目录"
            rows.append(dict(path=str(folder), label=label, year=year))
    return sorted(rows, key=lambda item: Path(item["path"]).name, reverse=True)


@dataclass(frozen=True)
class BirthdayExport:
    ids: tuple[str, ...]
    render_jpg: bool

    @classmethod
    def parse(cls, payload):
        ids = payload.get("selected_post_ids")
        if (
            not isinstance(ids, list)
            or not ids
            or any(type(pid) not in (str, int) or not str(pid).strip() for pid in ids)
        ):
            raise ValueError("请从审核页下载包含入选帖子的 selection.json。")
        return cls(
            tuple(dict.fromkeys(str(pid).strip() for pid in ids)), payload.get("html_only") is not True
        )

    def publish(self, folder):
        from modules.birthday import export_selected

        result = export_selected(folder, {"selected_post_ids": list(self.ids)}, render_jpg=self.render_jpg)
        target = result.preview.parent
        return dict(
            report_mode="birthday",
            run_dir=str(target),
            birthday_package=str(folder),
            selected_count=len(self.ids),
            image_report_preview=str(result.preview),
            image_report_pages=[str(path) for path in result.pages],
            weibo_body=str(target / "weibo_body.txt"),
            zip_path=str(result.zip_path or ""),
            warnings=list(result.warnings),
        )
