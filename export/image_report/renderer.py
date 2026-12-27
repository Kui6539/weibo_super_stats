from __future__ import annotations

import html
import os
import re
from pathlib import Path
from urllib.parse import quote

from export.image_report.models import CommentBlock, ImageAsset, ImageReportConfig, ImageReportData, PageBlock, PostBlock


def render_preview_html(
    data: ImageReportData,
    pages: list[PageBlock],
    config: ImageReportConfig,
    output_dir: Path,
) -> str:
    if config.theme == "classic":
        from .renderer_classic import render_preview_html as render_classic
        classic = render_classic(data, pages, config, output_dir)
        return classic.replace("<span>Warma Super Topic</span>", f"<span>{_e(_english_topic_label(data))}</span>")
    style = _style(config)
    theme_class = f"theme-{config.theme}" if config.theme in {"editorial", "sunny"} else "theme-warm"
    page_html = "\n".join(_render_page(data, page, len(pages), config, output_dir) for page in pages)
    return f"""<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width={config.width}, initial-scale=1" />
    <title>{_e(_display_title(data))}</title>
    <style>
{style}
    </style>
  </head>
  <body class="{theme_class}">
    <main class="preview-stage">
{page_html}
    </main>
  </body>
</html>
"""


def _render_page(
    data: ImageReportData,
    page: PageBlock,
    page_count: int,
    config: ImageReportConfig,
    output_dir: Path,
) -> str:
    posts = "\n".join(_render_post(post, output_dir, data.emoticons) for post in page.posts)
    if not posts:
        posts = '<section class="empty-card">暂无入选帖子</section>'
    ornaments = """        <div class="decor decor-dot decor-dot-a"></div>
        <div class="decor decor-dot decor-dot-b"></div>
        <div class="decor decor-spark decor-spark-a">✦</div>
        <div class="decor decor-grid decor-grid-a" aria-hidden="true"></div>
        <div class="decor decor-ring decor-ring-a" aria-hidden="true"></div>
        <div class="decor decor-diamond decor-diamond-a" aria-hidden="true"></div>"""
    page_variant = " editorial-page" if config.theme == "editorial" else ""
    display_title = _display_title(data)
    title = _e(display_title)
    date_range = _e(data.date_range)
    if config.theme == "sunny":
        ornaments = f'<div class="page-ornaments" aria-hidden="true">{ornaments}</div>'
        publication = data.title.strip() or "微博超话周报"
        if data.issue != "生贺特辑" and display_title.startswith(publication + " "):
            issue = display_title[len(publication) + 1:]
            title = f'<span>{_e(publication)}</span> <span class="issue">{_e(issue)}</span>'
        if data.issue == "生贺特辑" or any(post.birthday_special for post in page.posts):
            page_variant = " birthday-page"
            # Keep the full cutoff timestamp on one line and its note below.
            if "（" in date_range:
                date_range = "<span>" + date_range.replace("（", "<br>（", 1) + "</span>"
        elif data.issue.endswith("月"):
            page_variant = " monthly-page"
    footer = (
        f'''        <footer class="page-footer">
          <span>{_e(_english_topic_label(data))} <i>✦</i> Made for Weibo</span>
          <span class="page-number">{page.number:02d} <em>/ {page_count:02d}</em></span>
        </footer>'''
        if config.theme == "warm_legacy"
        else f'''        <footer class="page-footer">
          <span class="page-number" aria-label="第 {page.number} 页，共 {page_count} 页">{page.number:02d} <em>/ {page_count:02d}</em></span>
        </footer>'''
    )
    return f"""      <section class="report-page{page_variant}" data-page="{page.number}" style="width: {config.width}px">
{ornaments}
        <header class="page-header">
          <div class="header-eyebrow"><span></span>超话精选<span></span></div>
          <h1>{title}</h1>
          <p class="date-range">{date_range}</p>
          <div class="header-rule"><span>✦</span></div>
        </header>
        <div class="post-stack">
{posts}
        </div>
{footer}
      </section>"""


def _render_post(post: PostBlock, output_dir: Path, emoticons: dict[str, str]) -> str:
    stats = [
        ("点赞", post.likes),
        ("评论", post.comments_count),
        ("转发", post.reposts),
        ("综合分", f"{post.score:.2f}" if post.score else "-"),
    ]
    stat_html = "".join(f'<span><b>{_e(value)}</b>{_e(label)}</span>' for label, value in stats)
    stats_html = "" if post.birthday_special else f'<div class="stats-row">{stat_html}</div>'
    comment_title = "Warma 的评论" if post.birthday_special else "热评"
    image_html = "".join(_render_image(image, output_dir, "post-image") for image in post.images)
    comments = "".join(_render_comment(comment, output_dir, emoticons) for comment in post.comments)
    variant = "post-block--visual" if post.images else "post-block--text"
    if post.comments:
        variant += " post-block--comments"
    if post.birthday_special:
        variant += " post-block--birthday"
    comments_html = (
        f"""          <section class="comment-card">
            <div class="comment-title">{comment_title}</div>
            <div class="comment-list">
{comments}
            </div>
          </section>"""
        if comments
        else ""
    )
    return f"""          <article class="post-block {variant}" data-post-id="{_attr(post.post_id)}">
            <section class="main-card">
              <div class="post-head">
                <div class="post-head-main">
                  <span class="rank">No. {post.rank:02d}</span>
                  <strong>@{_e(post.author)}</strong>
                  <small>{_e(post.publish_time)}</small>
                </div>
              </div>
              <div class="post-content">{_render_inline_text(post.content or "（无正文）", emoticons)}</div>
              <div class="image-flow">
{image_html}
              </div>
              {stats_html}
            </section>
{comments_html}
          </article>"""


def _render_comment(comment: CommentBlock, output_dir: Path, emoticons: dict[str, str]) -> str:
    user = f'<strong>@{_e(comment.user_name)}</strong>' if comment.user_name else ""
    images = "".join(_render_image(image, output_dir, "comment-image") for image in comment.images)
    target_class = " is-warma" if comment.user_name == "_warma_" else ""
    return f"""              <div class="comment-item{target_class}">
                <div class="comment-meta">{user}</div>
                <div class="comment-text">{_render_inline_text(comment.text or "（图片评论）", emoticons)}</div>
                <div class="comment-images">{images}</div>
              </div>"""


def _render_inline_text(text: str, emoticons: dict[str, str]) -> str:
    raw = str(text or "")
    if not raw:
        return ""
    if not emoticons:
        return _e(raw)

    parts: list[str] = []
    cursor = 0
    for match in re.finditer(r"\[([^\[\]\r\n]{1,24})\]", raw):
        parts.append(_e(raw[cursor : match.start()]))
        token = match.group(0)
        name = match.group(1).strip()
        src = emoticons.get(name)
        if src:
            parts.append(
                f'<img class="weibo-emoticon" src="{_attr(src)}" alt="{_attr(token)}" title="{_attr(token)}" />'
            )
        else:
            parts.append(_e(token))
        cursor = match.end()
    parts.append(_e(raw[cursor:]))
    return "".join(parts)


def _render_image(image: ImageAsset, output_dir: Path, class_name: str) -> str:
    src = _asset_src(image, output_dir)
    if not src:
        note = image.note or "图片加载失败"
        return f'<div class="image-placeholder {_attr(class_name)}">{_e(note)}</div>'
    return f'<img class="{_attr(class_name)}" src="{_attr(src)}" alt="{_attr(image.alt)}" loading="eager" />'


def _asset_src(image: ImageAsset, output_dir: Path) -> str:
    if not image.local_path:
        return ""
    path = Path(image.local_path)
    if not path.exists() or not path.is_file():
        return ""
    try:
        relative = Path(os.path.relpath(path.resolve(), output_dir.resolve())).as_posix()
        return quote(relative, safe="/")
    except Exception:
        return path.resolve().as_uri()


def _display_title(data: ImageReportData) -> str:
    title = data.title.strip() or "微博超话周报"
    issue = data.issue.strip()
    if issue == "生贺特辑":
        return title if issue in title else f"{title} {issue}"
    if issue:
        if issue.endswith("月"):
            return title if issue in title else f"{title} {issue}"
        normalized_issue = issue
        if normalized_issue.startswith("第") and normalized_issue.endswith("期"):
            normalized_issue = normalized_issue[1:-1].strip()
        if f"第{normalized_issue}期" not in title:
            return f"{title} 第{normalized_issue}期"
    return title


def _english_topic_label(data: ImageReportData) -> str:
    title = data.title.strip()
    if data.issue == "生贺特辑":
        title = title.strip(" 🎂").removesuffix("生贺特辑").strip()
    title = re.sub(r"\s*第[^\s]+期\s*$", "", title)
    title = title.removesuffix("周报").removesuffix("月刊").removesuffix("超话").strip()
    return f"{title or 'Weibo'} Super Topic"


def _style(config: ImageReportConfig) -> str:
    theme = config.theme if config.theme in {"editorial", "warm_legacy", "sunny"} else "warm"
    styles = Path(__file__).with_name(f"{theme}.css").read_text(encoding="utf-8")
    return _font_face(config) + "\n" + styles


def _font_face(config: ImageReportConfig) -> str:
    if not config.font_path:
        return ""
    path = Path(config.font_path)
    if not path.exists() or not path.is_file():
        return ""
    return f"""@font-face {{
  font-family: "WeiboImageReport";
  src: url("{path.resolve().as_uri()}") format("opentype");
  font-weight: 400 900;
}}"""


def _e(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=False)


def _attr(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)
