"""Collect birthday candidates, then export an explicitly reviewed selection."""
from pathlib import Path
import argparse
import json
import os
import sys
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description="生贺特辑：先采集审核，后生成长图")
    parser.add_argument("--year", type=int, default=2026)
    parser.add_argument("--output-dir", help="采集目录；默认 output/birthday_年份")
    parser.add_argument("--refresh", action="store_true", help="重新抓取评论，默认续用完整缓存")
    parser.add_argument("--strict", action="store_true",
                        help="只保留明确生日关键词；默认使用宽松候选模式（图片帖、生日相关词、已知作者）")
    parser.add_argument("--export", metavar="RUN_DIR", help="从此审核包生成长图，不重新抓取微博")
    parser.add_argument("--selection", help="审核页下载的 selection.json 路径")
    parser.add_argument("--html-only", action="store_true", help="只生成预览，不渲染 JPG")
    args = parser.parse_args()
    from modules.birthday import collect, export_selected
    if args.export:
        if not args.selection:
            parser.error("--export 需要 --selection 入选清单")
        result = export_selected(Path(args.export), json.loads(Path(args.selection).read_text(encoding="utf-8-sig")),
                                 render_jpg=not args.html_only)
        print("导出预览：", result.preview)
        print("JPG：", len(result.pages), "张")
        if result.zip_path:
            print("成图压缩包：", result.zip_path)
        for warning in result.warnings:
            print(warning)
        return 0 if args.html_only or result.pages else 1
    if args.selection or args.html_only:
        parser.error("--selection / --html-only 需配合 --export")
    output = Path(args.output_dir).resolve() if args.output_dir else ROOT / "output" / f"birthday_{args.year}"
    os.chdir(ROOT)
    from core.config import load_saved_config
    from core.crawl_types import CrawlConfig
    from crawler import WeiboSuperTopicCrawler
    saved = load_saved_config()
    config = CrawlConfig(super_topic=saved["super_topic"], cookie=saved["cookie"], report_mode="birthday",
                         window_start=datetime(args.year, 10, 20), window_end=datetime(args.year, 11, 1))
    crawler = WeiboSuperTopicCrawler(config.cookie, progress_callback=print)
    try:
        bundle = collect(crawler, config, output, refresh=args.refresh,
                         candidate_mode="strict" if args.strict else "wide")
    finally:
        crawler.session.close()
    print(f"已保存 {len(bundle['posts'])} 条候选：{output / 'birthday_review.html'}")
    if bundle["zip_path"]:
        print("候选压缩包：", bundle["zip_path"])
    for warning in bundle["zip_warnings"]:
        print(warning)
    print("审核包包含 JSON、审核页和图片。缺口详见审核页顶部。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
