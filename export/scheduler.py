"""Weekly and monthly file production. Publishing a manifest/ZIP is the caller's last step."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from export.context import ExportContext
from export.csv_exporter import export_posts_csv
from export.docx_exporter import export_docx, export_weekly_report_sum_docx
from export.excel_exporter import export_excel
from export.image_report import export_image_report
from export.markdown_exporter import export_weekly_report_md
from export.publish import publish_files
from export.summary_exporter import write_summary_txt
from export.weibo_body_exporter import export_weibo_body


def work_units(formats):
    return len(formats) + int("docx" in formats) + 2  # Word set, manifest and ZIP


def _existing_files(root, previous):
    """Keep only explicitly listed, unmodified outputs on partial re-export."""
    old = previous.get("files") or {}

    def resolve(name):
        if not name:
            return None
        path = root / name
        return path if path.resolve().is_relative_to(root.resolve()) else None

    files = {
        k: resolve(old.get(k))
        for k in (
            "markdown",
            "xlsx",
            "csv",
            "summary",
            "weibo_body",
            "docx_sum",
            "image_report_preview",
            "image_report_metadata",
        )
    }
    files["xlsx"] = files["xlsx"] or resolve(old.get("excel"))
    for key in ("docx", "image_report_pages"):
        files[key] = [path for name in old.get(key) or [] if (path := resolve(name))]
    files["images"] = root / "images" if (root / "images").is_dir() else None
    return files


def generate_reports(
    ctx: ExportContext,
    formats: set[str],
    *,
    active_period,
    all_summary,
    previous=None,
    check=lambda: None,
    progress=None,
    render=export_image_report,
    combined=export_weekly_report_sum_docx,
):
    root, posts = ctx.run_dir, ctx.selected_posts
    files = _existing_files(root, previous or {})
    cfg = ctx.config
    boards = cfg["leaderboards"]
    mode = cfg.get("report_mode") or "weekly"
    options = dict(title=cfg["report_title"], leaderboards=boards, preselected=True, report_mode=mode)
    current = 0

    def done(label, output):
        nonlocal current
        current += 1
        if progress:
            progress(label, output, current, work_units(formats))
        check()

    check()
    with ExitStack() as resources:
        # Office exporters normalize media in place. Keep the renderer isolated.
        rendering = None
        if "long_images" in formats:
            if len(formats) > 1:
                pool = resources.enter_context(ThreadPoolExecutor(1, thread_name_prefix="report-image"))
                private = replace(ctx, selected_posts=deepcopy(posts), warnings=[])
                rendering = pool.submit(render, private)
        if "excel" in formats:
            files["xlsx"] = export_excel(ctx, root / "weibo_posts.xlsx")
            done("XLSX", files["xlsx"])
        if "csv" in formats:
            files["csv"] = root / "weibo_posts.csv"
            export_posts_csv(posts, files["csv"])
            done("CSV", files["csv"])
        if "summary" in formats:
            files["summary"] = root / "weibo_summary.txt"
            write_summary_txt(
                ctx.stats,
                files["summary"],
                leaderboards=boards,
                active_period=active_period,
                all_posts_summary=all_summary,
                carryover_hours=int(cfg.get("carryover_hours") or 0),
                report_mode=mode,
            )
            done("汇总", files["summary"])
        if "docx" in formats:
            folder = root
            if ctx.reexport:
                folder = Path(resources.enter_context(TemporaryDirectory(dir=root, prefix=".docx-")))
            parts = export_docx(ctx, folder / "weekly_report.docx")
            check()
            single = combined(posts, folder / "weekly_report_sum.docx", ctx=ctx, **options)
            if ctx.reexport:
                published = publish_files([*parts, single], root)
                parts, single = published[:-1], published[-1]
            files.update(docx=parts, docx_sum=single)
            done("DOCX", parts[0] if parts else single)
            done("总 DOCX", single)
        if "markdown" in formats:
            files["markdown"] = root / "weekly_report.md"
            export_weekly_report_md(posts, files["markdown"], **options)
            done("Markdown", files["markdown"])
        if "weibo_body" in formats:
            files["weibo_body"] = export_weibo_body(ctx, root / "weibo_body.txt")
            done("微博正文", files["weibo_body"])
        if "long_images" in formats:
            image = rendering.result() if rendering is not None else render(ctx)
            files.update(
                image_report_preview=image.preview,
                image_report_pages=image.pages,
                image_report_metadata=image.metadata,
            )
            ctx.warnings.extend(image.warnings)
            done("长图报告", image.preview)
    return files
