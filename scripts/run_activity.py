"""Run the independent activity workflow with the existing saved login/config."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    parser = argparse.ArgumentParser(description="2026 暑期活动独立抓取、全超话评论统计和分区复核包")
    parser.add_argument("--refresh", action="store_true", help="重新获取全部数据；默认续抓缺口并复用12小时内完整缓存")
    parser.add_argument("--extra-post", action="append", default=[], help="补充帖子链接，可多次指定")
    parser.add_argument("--output-dir", help="导出目录；默认读取保存的设置")
    args = parser.parse_args()
    os.chdir(ROOT)
    from core.config import build_crawl_config, load_saved_config
    from core.job import CrawlJob
    payload = load_saved_config()
    payload.update(report_mode="activity", activity_force_refresh=args.refresh)
    if args.extra_post:
        payload["activity_extra_urls"] = "\n".join(args.extra_post)
    if args.output_dir:
        payload["output_dir"] = args.output_dir
    config, output_dir = build_crawl_config(payload)
    job = CrawlJob(config, output_dir)
    job.start()
    try:
        while job.thread.is_alive():
            job.thread.join(.5)
    except KeyboardInterrupt:
        job.cancel_requested.set()
        print("正在停止；已完成的逐日搜索与逐帖评论缓存将用于下次续抓。")
        job.thread.join()
        return 130
    if job.status != "completed":
        print(job.error or "任务未完成")
        return 1
    print("活动复核包：", (job.result or {}).get("run_dir", ""))
    if (job.result or {}).get("zip_path"):
        print("ZIP 压缩包：", job.result["zip_path"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
