"""Switch only the report appearance; scraping and review remain unchanged."""
import argparse
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    from export.image_report.models import REPORT_THEMES, set_default_theme

    parser = argparse.ArgumentParser()
    parser.add_argument("theme", choices=sorted(REPORT_THEMES))
    args = parser.parse_args()
    set_default_theme(args.theme)
    labels = {
        "classic": "原版样式",
        "warm": "暖色样式（兼容版）",
        "warm_legacy": "暖色样式（完整页脚回退版）",
        "editorial": "Editorial 几何样式",
        "sunny": "奶油咖啡（低饱和暖黄几何）",
    }
    print(f"已切换为{labels[args.theme]}。下次导出或历史任务重新生成时生效。")


if __name__ == "__main__":
    main()
