from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Any

from openpyxl.drawing.image import Image as XLImage
from PIL import Image, ImageOps


# openpyxl writes other formats as PNG data but retains the original extension
# when registering the workbook's media types. MPO can arrive as a .jpg file.
_NATIVE_FORMATS = {"jpeg", "png", "gif"}


def add_images_to_sheet(
    sheet, post: dict[str, Any], row_index: int, first_image_col: int, image_count: int,
    *, warnings: list[str] | None = None,
) -> None:
    image_paths = get_embed_image_paths(post)
    if not image_paths:
        return
    sheet.row_dimensions[row_index].height = 125
    for idx, image_path in enumerate(image_paths[:image_count], start=0):
        cell_ref = f"{sheet.cell(row=row_index, column=first_image_col + idx).coordinate}"
        image = prepare_excel_image(image_path)
        if image is None:
            if warnings is not None:
                warnings.append(f"Excel {cell_ref} 图片无法读取，已跳过 {Path(image_path).name}")
            continue
        sheet.add_image(image, cell_ref)


def _first_frame_png(path: str | Path) -> XLImage:
    """Keep the full-resolution primary picture. Never rewrite the source file."""
    stream = BytesIO()
    with Image.open(path) as source:
        source.seek(0)
        frame = ImageOps.exif_transpose(source)
        if frame.mode not in {"1", "L", "LA", "P", "RGB", "RGBA", "I;16"}:
            frame = frame.convert("RGBA" if "A" in frame.getbands() else "RGB")
        frame.save(stream, format="PNG", compress_level=2)
    stream.seek(0)
    # The workbook consumes this stream later, during save().
    return XLImage(stream)


def prepare_excel_image(path: str | Path) -> XLImage | None:
    try:
        image = XLImage(str(path))
        if image.format not in _NATIVE_FORMATS:
            image = _first_frame_png(path)
    except Exception:
        return None
    max_w, max_h = 180, 120
    if image.width and image.height:
        scale = min(max_w / image.width, max_h / image.height, 1.0)
        image.width = max(1, int(image.width * scale))
        image.height = max(1, int(image.height * scale))
    return image


def calculate_image_cell_size(path: str | Path) -> tuple[int, int]:
    image = prepare_excel_image(path)
    if image is None:
        return 0, 0
    return int(image.width), int(image.height)


def get_embed_image_paths(post: dict[str, Any]) -> list[str]:
    all_paths = _split_multi_paths(post.get("image_local_paths_all"))
    if all_paths:
        return all_paths
    post_paths = _split_multi_paths(post.get("image_local_paths"))
    comment_paths = _split_multi_paths(post.get("comment_image_local_paths"))
    return _dedup(post_paths + comment_paths)


def _split_multi_paths(value: Any) -> list[str]:
    if isinstance(value, list):
        parts = [str(item).strip() for item in value]
    else:
        parts = [part.strip() for part in str(value or "").replace("\n", "|").split("|")]
    return [part for part in parts if part]


def _dedup(values: list[str]) -> list[str]:
    seen = set()
    result = []
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result
