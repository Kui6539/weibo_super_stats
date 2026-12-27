from __future__ import annotations

import asyncio
import json
import re
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from PIL import Image

from export.context import ExportContext
from export.image_report.adapter import build_image_report_data
from export.image_report.models import ImageReportConfig, ImageReportResult, PageBlock
from export.image_report.paginator import paginate_posts
from export.image_report.renderer import render_preview_html
from export.publish import publish_files
from modules.weibo_emoticons import ensure_weibo_emoticon_assets, extract_weibo_emoticon_names

_CHUNK_HEIGHT = 8000


def export_image_report(
    ctx: ExportContext,
    output_dir: Path | None = None,
    config: ImageReportConfig | dict[str, Any] | None = None,
) -> ImageReportResult:
    cfg = config if isinstance(config, ImageReportConfig) else ImageReportConfig.from_mapping(config)
    target_dir = output_dir or ctx.run_dir / "image_report"
    target_dir.mkdir(parents=True, exist_ok=True)

    warnings: list[str] = []
    data = build_image_report_data(ctx, cfg)
    if cfg.render_weibo_emoticons:
        used_names = _collect_emoticon_names(data)
        if used_names:
            data.emoticons, emoticon_warnings = ensure_weibo_emoticon_assets(
                names=used_names,
                download_all=cfg.download_all_emoticons,
                output_dir=target_dir,
                allow_download=not getattr(ctx, "reexport", False),
            )
            warnings.extend(emoticon_warnings)
    pages = paginate_posts(data.posts, cfg)
    preview_path = target_dir / "preview.html"
    preview_path.write_text(render_preview_html(data, pages, cfg, target_dir), encoding="utf-8")

    page_paths: list[Path] = []
    if cfg.render_jpg:
        rendered, render_warnings = _render_jpg_pages(preview_path, pages, cfg, target_dir)
        page_paths.extend(rendered)
        warnings.extend(render_warnings)
        if len(page_paths) == len(pages):
            # A smaller regenerated report must not leave old JPG pages that
            # look like part of the new set. Never prune on a partial render.
            current = {path.resolve() for path in page_paths}
            for old in target_dir.glob("page_*.jpg"):
                if re.fullmatch(r"page_\d+\.jpg", old.name) and old.resolve() not in current:
                    try:
                        old.unlink(missing_ok=True)
                    except OSError as err:
                        warnings.append(f"未能清理旧长图 {old.name}，本次共生成 {len(page_paths)} 张。{err}")

    metadata_path = target_dir / "metadata.json"
    metadata = _build_metadata(data.title, data.issue, data.date_range, pages, cfg, page_paths, warnings)
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return ImageReportResult(
        preview=preview_path,
        pages=page_paths,
        metadata=metadata_path,
        warnings=warnings,
        page_count=len(pages),
    )


def _collect_emoticon_names(data: Any) -> set[str]:
    texts: list[str] = []
    for post in getattr(data, "posts", []) or []:
        texts.append(str(getattr(post, "content", "") or ""))
        for comment in getattr(post, "comments", []) or []:
            texts.append(str(getattr(comment, "text", "") or ""))
    return extract_weibo_emoticon_names(*texts)


def _render_jpg_pages(
    preview_path: Path,
    pages: list[PageBlock],
    config: ImageReportConfig,
    output_dir: Path,
) -> tuple[list[Path], list[str]]:
    for attempt in range(2):
        try:
            # Do not overwrite a previous export with a half-rendered set if
            # Chromium exits or an image cannot be encoded midway through.
            with TemporaryDirectory(dir=output_dir, prefix=".render-") as scratch:
                staged, warnings = asyncio.run(_render_jpg_pages_async(preview_path, pages, config, Path(scratch)))
                if not staged:
                    return [], warnings
                if len(staged) != len(pages):
                    raise RuntimeError(f"只生成了 {len(staged)}/{len(pages)} 张长图。")
                published = publish_files(staged, output_dir)
                for block, path in zip(pages, published):
                    block.jpg_path = str(path)
                return published, warnings
        except ImportError:
            return [], ["未安装 Playwright，已生成 preview.html，但未生成 JPG。请先执行 pip install -r requirements.txt。"]
        except Exception as err:
            # Playwright can lose its Node transport while starting. Only retry
            # this specific failure, never a failed publication or page mismatch.
            if attempt == 0 and "Connection closed while reading from the driver" in str(err):
                continue
            return [], [f"长图 JPG 导出失败：{type(err).__name__}: {err}"]


def _encode_page(chunks: list[bytes], path: Path, width: int, height: int, quality: int) -> None:
    with Image.new("RGB", (width, height), "white") as stitched:
        offset = 0
        for raw in chunks:
            with Image.open(BytesIO(raw)) as image:
                if image.width != width or image.height != min(_CHUNK_HEIGHT, height - offset):
                    raise RuntimeError(f"{path.name} 截图片段尺寸异常，请重试。")
                stitched.paste(image, (0, offset))
                offset += image.height
        if offset != height:
            raise RuntimeError(f"{path.name} 截图片段不完整，请重试。")
        stitched.save(path, format="JPEG", quality=quality, optimize=True)


async def _render_jpg_pages_async(
    preview_path: Path,
    pages: list[PageBlock],
    config: ImageReportConfig,
    output_dir: Path,
) -> tuple[list[Path], list[str]]:
    try:
        from playwright.async_api import async_playwright
    except ImportError as err:
        raise ImportError from err

    warnings: list[str] = []
    rendered: list[Path] = []
    async with async_playwright() as playwright:
        browser = None
        launch_errors: list[str] = []
        if config.browser_channel:
            try:
                browser = await playwright.chromium.launch(channel=config.browser_channel, headless=True)
            except Exception as err:
                launch_errors.append(f"{config.browser_channel}: {type(err).__name__}: {err}")
        if browser is None:
            try:
                browser = await playwright.chromium.launch(headless=True)
            except Exception as err:
                launch_errors.append(f"chromium: {type(err).__name__}: {err}")
        if browser is None:
            details = "；".join(launch_errors)
            return [], [f"Playwright 浏览器启动失败，已保留 preview.html。{details}"]

        try:
            viewport_height = max(_CHUNK_HEIGHT, min(config.max_page_height + 800, 12800))
            page = await browser.new_page(
                viewport={"width": config.width + 96, "height": viewport_height},
                device_scale_factor=1,
            )
            # This is a local static preview. Wait for the actual assets below
            # instead of waiting a further half second for network inactivity.
            await page.goto(preview_path.resolve().as_uri(), wait_until="load")
            await page.emulate_media(media="screen")
            # Wait for every asset before measuring or capturing.  A page-level
            # screenshot is intentionally captured in safe-size chunks below:
            # Chromium can repeat content when an element screenshot exceeds
            # its texture limit (around 16,384px).
            await page.evaluate(
                """async () => {
                    await document.fonts.ready;
                    const images = Array.from(document.images);
                    await Promise.all(images.map(async (img) => {
                        if (!img.complete) {
                            await new Promise((resolve) => {
                                img.addEventListener('load', resolve, {once: true});
                                img.addEventListener('error', resolve, {once: true});
                            });
                        }
                        if (img.decode) {
                            try { await img.decode(); } catch (_) {}
                        }
                    }));
                }"""
            )
            # Reserve a full viewport, even for a short final fragment. Otherwise
            # scrollTo is clamped at the bottom and repeats part of the previous fragment.
            boxes = await page.evaluate(
                """() => {
                    document.body.style.paddingBottom = window.innerHeight + 'px';
                    return Object.fromEntries(Array.from(document.querySelectorAll('.report-page'), el => {
                        const box = el.getBoundingClientRect();
                        return [el.dataset.page, {x: box.x, top: box.y + window.scrollY,
                            width: Math.round(box.width), height: Math.ceil(box.height)}];
                    }));
                }"""
            )
            # Encode at most one page in the background while Chromium captures
            # the next one. Only compressed PNG fragments cross the thread boundary.
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="report-jpg") as encoder:
                pending = None
                for page_block in pages:
                    box = boxes.get(str(page_block.number))
                    if not box or box["height"] <= 0 or box["width"] <= 0:
                        raise RuntimeError(f"第 {page_block.number} 张长图无法取得有效截图边界。")
                    # The fragment loop scrolls to the exact absolute position.
                    # A preliminary scroll into view would rasterize some pages twice.
                    page_block.actual_height = box["height"]
                    if page_block.actual_height > config.max_page_height:
                        warnings.append(
                            f"第 {page_block.number} 张长图实际高度 {page_block.actual_height}px，超过配置上限 {config.max_page_height}px。"
                        )
                    out_path = output_dir / f"page_{page_block.number:02d}.jpg"
                    chunks = []
                    for offset in range(0, page_block.actual_height, _CHUNK_HEIGHT):
                        height = min(_CHUNK_HEIGHT, page_block.actual_height - offset)
                        await page.evaluate(
                            """async y => {
                                window.scrollTo(0, y);
                                await new Promise(requestAnimationFrame);
                                if (Math.abs(window.scrollY - y) > 1) throw Error('长图滚动位置异常');
                            }""",
                            box["top"] + offset,
                        )
                        # Let Chromium finish rasterizing newly visible image tiles.
                        await page.wait_for_timeout(40)
                        raw = await page.screenshot(
                            clip={"x": box["x"], "y": 0, "width": box["width"], "height": height},
                            type="png",
                            animations="disabled",
                        )
                        chunks.append(raw)
                    if pending is not None:
                        await asyncio.wrap_future(pending)
                    pending = encoder.submit(_encode_page, chunks, out_path, box["width"], box["height"], config.jpg_quality)
                    rendered.append(out_path)
                if pending is not None:
                    await asyncio.wrap_future(pending)
        finally:
            await browser.close()
    return rendered, warnings


def _build_metadata(
    title: str,
    issue: str,
    date_range: str,
    pages: list[PageBlock],
    config: ImageReportConfig,
    page_paths: list[Path],
    warnings: list[str],
) -> dict[str, Any]:
    path_by_number = {index + 1: str(path) for index, path in enumerate(page_paths)}
    return {
        "schema_version": 1,
        "theme": config.theme,
        "title": title,
        "issue": issue,
        "date_range": date_range,
        "width": config.width,
        "max_page_height": config.max_page_height,
        "jpg_quality": config.jpg_quality,
        "page_count": len(pages),
        "warnings": warnings,
        "pages": [
            {
                "page": page.number,
                "estimated_height": page.estimated_height,
                "actual_height": page.actual_height,
                "jpg_path": path_by_number.get(page.number, ""),
                "post_count": len(page.posts),
                "post_ids": [post.post_id for post in page.posts],
                "post_ranks": [post.rank for post in page.posts],
            }
            for page in pages
        ],
    }
