"""定时作业总览 API：把调度器里真正挂着的作业摊平成一张表。

面板此前只看得到「跑了什么」（运行日志 / task_runs），看不到「什么时候跑、上次成不成、连续失败几次」。
这里一次给全：名称、周期、下次运行时间、上次开始/结束与耗时、上次结果、最近失败原因、连续失败次数。
时间字段一律 ISO 8601 带时区；从未运行过的作业 last_run 为 null，next_run 照实算。
"""
from __future__ import annotations

from ..services import job_overview
from ..web import endpoint


@endpoint("/api/jobs/overview")
def jobs_overview(request, body: dict):
    return job_overview.overview()
