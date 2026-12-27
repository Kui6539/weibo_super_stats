"""Report formats shared by interactive tasks, presets and re-exports."""

DEFAULT_EXPORT_TYPES = {"markdown", "docx", "excel", "csv", "summary", "weibo_body", "long_images"}


def normalize_export_types(export_types: list[str] | None) -> set[str]:
    if not export_types:
        return set(DEFAULT_EXPORT_TYPES)
    aliases = {
        "xlsx": "excel",
        "jpg": "long_images",
        "image": "long_images",
        "images": "long_images",
        "image_report": "long_images",
        "long_image": "long_images",
        "long-images": "long_images",
        "weibo": "weibo_body",
        "weibo-body": "weibo_body",
        "weibo_body_txt": "weibo_body",
    }
    result = {aliases.get(str(item).lower(), str(item).lower()) for item in export_types}
    return result & (DEFAULT_EXPORT_TYPES | {"xlsx"}) or set(DEFAULT_EXPORT_TYPES)
