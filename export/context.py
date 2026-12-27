from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class ExportContext:
    run_dir: Path
    selected_posts: list[dict]
    all_posts: list[dict]
    config: dict[str, Any]
    stats: dict[str, Any]
    images_manifest: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)
    failed_images: list[dict[str, Any]] = field(default_factory=list)
    reexport: bool = False

    def __post_init__(self):
        from modules.images.media_policy import sanitize_still_media
        for post in self.selected_posts:
            sanitize_still_media(post)
            if post.get("media_status") == "needs_refresh":
                self.warnings.append(f"帖子 {post.get('post_id')} 的旧混合媒体缓存未确认独立配图，请重新抓取；本次不展示未核实图片。")
