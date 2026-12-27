from __future__ import annotations

import re
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any


def failure_diagnostic(error: Exception, stage: str) -> dict[str, Any]:
    """Keep code locations and numeric statuses without saving request or user data."""
    locations = [
        {"file": Path(frame.f_code.co_filename).name, "function": frame.f_code.co_name, "line": line}
        for frame, line in traceback.walk_tb(error.__traceback__)
    ]
    status = re.search(r"\bHTTP\s+([1-5]\d{2})\b", str(error))
    return {
        "failed_at": datetime.now().isoformat(timespec="seconds"),
        "stage": stage,
        "type": type(error).__name__,
        "category": classify_error(f"{type(error).__name__}: {error}"),
        "http_status": int(status.group(1)) if status else None,
        "weibo_status": -100 if "ok=-100" in str(error) else None,
        "locations": locations[-6:],
    }


def classify_error(error: Any) -> str:
    text = _error_text(error)
    lowered = text.lower()
    if "cookie" in lowered or "登录" in text:
        return "cookie"
    if "访客" in text or "visitor" in lowered or "sina visitor" in lowered:
        return "visitor"
    if "timeout" in lowered or "超时" in text or "频率" in text or "rate" in lowered or "HTTP 414" in text:
        return "network"
    if "解析" in text or "parse" in lowered:
        return "parse"
    if "word" in lowered or "excel" in lowered or "permission" in lowered or "占用" in text:
        return "file_locked"
    if "cache" in lowered or "缓存" in text:
        return "cache"
    if "图片" in text or "image" in lowered:
        return "images"
    return "unknown"


def build_recovery_suggestions(error: Any, job: Any = None, manifest: dict[str, Any] | None = None) -> list[dict[str, str]]:
    category = classify_error(error)
    suggestions = {
        "cookie": [
            ("测试 Cookie", "先点击“测试 Cookie”，确认当前登录态是否可用。"),
            ("重新获取 Cookie", "打开调试浏览器并登录微博后重新自动获取 Cookie。"),
        ],
        "visitor": [
            ("完成微博验证", "在调试浏览器中完成微博访客验证或重新登录后再试。"),
            ("改用手动导入", "如果自动读取仍拿到访客 Cookie，请从已登录页面请求头手动复制 Cookie。"),
        ],
        "network": [
            ("降低请求频率", "把请求间隔调大后重试，例如 1.5 秒或 2 秒。"),
            ("稍后重试", "微博短时间限制或网络波动时，等待一段时间再运行。"),
        ],
        "parse": [
            ("检查页面变化", "微博页面或接口可能改版，请保留日志用于更新解析规则。"),
            ("减少时间范围", "可先缩短统计时间范围，确认是否只有部分页面异常。"),
        ],
        "file_locked": [
            ("关闭占用文件", "关闭正在打开的 Word 或 Excel 文件后重新生成报告。"),
            ("重试导出", "关闭占用文件后，在历史任务中重新生成报告或从检查点继续。"),
        ],
        "cache": [
            ("检查历史任务", "有完整检查点时可以另存并续跑。若未保存完整帖子列表，请重新抓取。"),
            ("检查任务日志", "确认是哪一步写入或读取缓存失败，再修正路径或权限后重试。"),
        ],
        "images": [
            ("继续文本导出", "少量图片失败不会影响 Markdown、CSV、summary 等文本报告。"),
            ("稍后重试图片", "图片地址可能临时不可访问，可稍后重新运行完整任务。"),
        ],
        "unknown": [
            ("查看任务日志", "检查终端与任务日志中的最近错误，确认失败阶段。"),
            ("检查历史任务", "修正问题后，可从已有的检查点继续，或重新运行。"),
        ],
    }
    rows = [{"title": title, "message": message} for title, message in suggestions[category]]
    if manifest and manifest.get("reexport_count"):
        rows.append({"title": "已有重新生成记录", "message": "该任务曾从缓存重新生成过报告，可继续尝试只生成未成功的格式。"})
    if job and getattr(job, "status", "") == "awaiting_selection":
        rows.append({"title": "等待人工筛选", "message": "请完成或取消人工筛选，任务才能继续进入导出阶段。"})
    return rows


def recovery_suggestions_for_status(job_status: dict[str, Any] | None) -> list[dict[str, str]]:
    if not isinstance(job_status, dict):
        return []
    status = str(job_status.get("status") or "")
    if status == "failed":
        rows = build_recovery_suggestions(job_status.get("error") or job_status.get("progress", {}).get("message") or "")
        rows.append({"title": "恢复进度", "message": "历史任务中可查看已保留的检查点。故障诊断保存在本次任务缓存的 run_failure.json。"})
        return rows
    if status == "cancelled":
        return [{"title": "任务已取消", "message": "已有检查点时可在历史任务中另存并续跑，否则请重新开始。"}]
    return []


def _error_text(error: Any) -> str:
    if isinstance(error, dict):
        return " ".join(str(error.get(key) or "") for key in ("code", "message", "suggestion"))
    return str(error or "")
