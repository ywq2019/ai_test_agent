"""
接口用例生成任务状态的离线回归（切菜单不该中断生成）。

背景：生成跑在 FastAPI BackgroundTasks 里，客户端断开（切菜单、关页面）不会取消它，
但 useWebSocket 的 onUnmounted 会把 WS 关掉，而 ws_manager.broadcast 对没有连接的
目标直接丢消息 —— 进度和完成事件全丢，用户回到页面就以为任务中断了，还会再点一次
生成，落出一批重复用例。修法是留一份服务端任务状态供回查，并拦下同项目并发提交。

覆盖：start/update/finish 的字段语义（done 抬满进度、failed 保留原进度、错误串截断）、
view 的 TTL 清理与 running 永不过期、running 卡死兜底（超时判死并可重新提交）、
返回副本不被外部改写、公开快照的 idle 兜底与 elapsed_ms（不暴露原始时间戳）、
并发守卫的 409、守卫在过期后可放行、重新提交重置进度。

纯函数 + 打桩，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import contextlib
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.routes import api_test as rt
from fastapi import HTTPException

PID = 42


@contextlib.contextmanager
def _clean_registry(ttl=None, stale=None):
    """每个用例 own 自己的注册表，TTL 需要改的用完必须还原，否则会污染其它用例。"""
    original_ttl = rt._GEN_DONE_KEEP_SECS
    original_stale = rt._GEN_STALE_SECS
    rt._gen_tasks.clear()
    if ttl is not None:
        rt._GEN_DONE_KEEP_SECS = ttl
    if stale is not None:
        rt._GEN_STALE_SECS = stale
    try:
        yield
    finally:
        rt._GEN_DONE_KEEP_SECS = original_ttl
        rt._GEN_STALE_SECS = original_stale
        rt._gen_tasks.clear()


def _make_stale(seconds=61):
    """把「最后一次进度」拨旧，模拟任务已经死了但状态还挂在 running。"""
    rt._gen_tasks[PID]["updated_at"] = time.time() - seconds


# ── start / update ────────────────────────────────────────────────────────────

def test_start_sets_running_with_zero_progress():
    with _clean_registry():
        rt._gen_task_start(PID, "doc")
        task = rt._gen_task_view(PID)
        assert task["status"] == "running"
        assert task["source"] == "doc"
        assert task["percent"] == 0
        assert task["count"] is None
        assert task["finished_at"] is None


def test_update_carries_percent_and_stage():
    with _clean_registry():
        rt._gen_task_start(PID, "doc")
        rt._gen_task_update(PID, percent=40, stage="探测接口")
        task = rt._gen_task_view(PID)
        assert (task["percent"], task["stage"]) == (40, "探测接口")
        assert task["status"] == "running"      # 进度更新不该动状态


def test_update_on_unknown_project_is_noop():
    with _clean_registry():
        rt._gen_task_update(999, percent=50)    # 任务已被清掉时不能炸
        assert rt._gen_task_view(999) is None


def test_restart_resets_progress():
    with _clean_registry():
        rt._gen_task_start(PID, "doc")
        rt._gen_task_update(PID, percent=80, stage="生成用例")
        rt._gen_task_start(PID, "code")
        task = rt._gen_task_view(PID)
        assert task["percent"] == 0 and task["source"] == "code"


# ── finish ────────────────────────────────────────────────────────────────────

def test_finish_done_forces_full_percent():
    with _clean_registry():
        rt._gen_task_start(PID, "doc")
        rt._gen_task_update(PID, percent=95, stage="补全描述")
        rt._gen_task_finish(PID, "done", count=12)
        task = rt._gen_task_view(PID)
        assert task["status"] == "done"
        assert task["percent"] == 100
        assert task["count"] == 12
        assert task["finished_at"]


def test_finish_failed_keeps_last_percent():
    with _clean_registry():
        rt._gen_task_start(PID, "doc")
        rt._gen_task_update(PID, percent=30, stage="探测接口")
        rt._gen_task_finish(PID, "failed", error="TimeoutError: 大模型超时")
        task = rt._gen_task_view(PID)
        assert task["status"] == "failed"
        assert task["percent"] == 30            # 失败不抬到 100，否则界面显示成完成
        assert task["count"] is None
        assert "TimeoutError" in task["error"]


def test_finish_without_error_keeps_empty_string():
    with _clean_registry():
        rt._gen_task_start(PID, "doc")
        rt._gen_task_finish(PID, "done", count=3)
        assert rt._gen_task_view(PID)["error"] == ""


def test_finish_truncates_long_error():
    with _clean_registry():
        rt._gen_task_start(PID, "doc")
        rt._gen_task_finish(PID, "failed", error="X" * 5000)
        assert len(rt._gen_task_view(PID)["error"]) == 300


# ── view：TTL 与副本 ──────────────────────────────────────────────────────────

def test_view_returns_copy_not_live_dict():
    with _clean_registry():
        rt._gen_task_start(PID, "doc")
        snap = rt._gen_task_view(PID)
        snap["percent"] = 999
        assert rt._gen_task_view(PID)["percent"] == 0     # 外部改快照不能影响真状态


def test_view_expires_finished_task():
    with _clean_registry(ttl=-1):
        rt._gen_task_start(PID, "doc")
        rt._gen_task_finish(PID, "done", count=5)
        assert rt._gen_task_view(PID) is None             # 过期即清，不留一堆历史
        assert PID not in rt._gen_tasks


def test_view_keeps_finished_task_within_ttl():
    with _clean_registry(ttl=600):
        rt._gen_task_start(PID, "doc")
        rt._gen_task_finish(PID, "done", count=5)
        assert rt._gen_task_view(PID)["count"] == 5       # 回来补看结果靠这段时间窗


def test_view_never_expires_running_task():
    with _clean_registry(ttl=-1):
        rt._gen_task_start(PID, "doc")
        task = rt._gen_task_view(PID)
        assert task and task["status"] == "running"       # 跑着的任务不能被 TTL 抹掉


def test_view_on_unknown_project_returns_none():
    with _clean_registry():
        assert rt._gen_task_view(PID) is None


# ── 卡死兜底：running 长时间没进度 ────────────────────────────────────────────

def test_view_marks_stale_running_as_failed():
    with _clean_registry(stale=60):
        rt._gen_task_start(PID, "doc")
        _make_stale()
        task = rt._gen_task_view(PID)
        assert task["status"] == "failed"
        assert "超时未响应" in task["error"]


def test_stale_fallback_is_written_back_into_registry():
    """兜底得落回注册表：只改返回值的话，守卫每查一次都还是 running。"""
    with _clean_registry(stale=60):
        rt._gen_task_start(PID, "doc")
        _make_stale()
        rt._gen_task_view(PID)
        assert rt._gen_tasks[PID]["status"] == "failed"


def test_guard_passes_when_running_task_is_stale():
    """死任务不能把项目永久锁住，兜底之后必须能重新提交。"""
    with _clean_registry(stale=60):
        rt._gen_task_start(PID, "doc")
        _make_stale()
        rt._guard_no_running_gen(PID)                       # 不抛即通过


def test_guard_still_blocks_fresh_running_task():
    with _clean_registry(stale=3600):
        rt._gen_task_start(PID, "doc")
        try:
            rt._guard_no_running_gen(PID)
            raise AssertionError("DID NOT RAISE 409")
        except HTTPException as e:
            assert e.status_code == 409


def test_view_keeps_running_task_with_recent_progress():
    with _clean_registry(stale=3600):
        rt._gen_task_start(PID, "doc")
        rt._gen_task_update(PID, percent=50, stage="生成用例")
        task = rt._gen_task_view(PID)
        assert task["status"] == "running" and task["percent"] == 50


def test_progress_update_postpones_stale_deadline():
    """每来一次进度就续期，否则慢一点的真任务会被误判成死的。"""
    with _clean_registry(stale=60):
        rt._gen_task_start(PID, "doc")
        rt._gen_tasks[PID]["updated_at"] = time.time() - 59
        rt._gen_task_update(PID, percent=70)
        assert rt._gen_task_view(PID)["status"] == "running"


def test_public_snapshot_reports_stale_as_failed():
    """前端轮询要靠这个才会停转圈，不然会一直显示「生成中」。"""
    with _clean_registry(stale=60):
        rt._gen_task_start(PID, "doc")
        _make_stale()
        assert rt._gen_task_public(PID)["status"] == "failed"


# ── 公开快照（/gen-status 的响应体）───────────────────────────────────────────

def test_public_snapshot_reports_idle():
    with _clean_registry():
        assert rt._gen_task_public(PID) == {"status": "idle"}


def test_public_snapshot_exposes_elapsed_ms():
    with _clean_registry():
        rt._gen_task_start(PID, "doc")
        rt._gen_task_update(PID, percent=10)
        snap = rt._gen_task_public(PID)
        assert snap["status"] == "running"
        assert snap["elapsed_ms"] >= 0


def test_public_snapshot_uses_finished_at_for_elapsed():
    with _clean_registry():
        rt._gen_task_start(PID, "doc")
        rt._gen_tasks[PID]["started_at"] = time.time() - 5
        rt._gen_task_finish(PID, "done", count=2)
        rt._gen_tasks[PID]["finished_at"] = rt._gen_tasks[PID]["started_at"] + 5
        assert 4900 <= rt._gen_task_public(PID)["elapsed_ms"] <= 5100


def test_public_snapshot_drops_raw_timestamps():
    with _clean_registry():
        rt._gen_task_start(PID, "doc")
        rt._gen_task_finish(PID, "done", count=2)
        snap = rt._gen_task_public(PID)
        for key in ("started_at", "finished_at", "updated_at"):
            assert key not in snap                       # 只给耗时，不给时间戳
        assert snap["count"] == 2


# ── 并发守卫 ──────────────────────────────────────────────────────────────────

def test_guard_raises_409_when_running():
    with _clean_registry():
        rt._gen_task_start(PID, "doc")
        try:
            rt._guard_no_running_gen(PID)
            raise AssertionError("DID NOT RAISE 409")
        except HTTPException as e:
            assert e.status_code == 409
            assert "不会中断" in e.detail                  # 文案要顺带解释切走的后果


def test_guard_passes_when_idle():
    with _clean_registry():
        rt._guard_no_running_gen(PID)                       # 不抛即通过


def test_guard_passes_after_previous_task_finished():
    with _clean_registry(ttl=600):
        rt._gen_task_start(PID, "doc")
        rt._gen_task_finish(PID, "done", count=1)
        rt._guard_no_running_gen(PID)                       # 上一批已结束，允许再生成


def test_guard_passes_once_task_state_expired():
    with _clean_registry(ttl=-1):
        rt._gen_task_start(PID, "doc")
        rt._gen_task_finish(PID, "failed", error="boom")
        rt._guard_no_running_gen(PID)                       # 状态过期后不该永远卡住提交


def test_guard_does_not_leak_into_other_project():
    with _clean_registry():
        rt._gen_task_start(PID, "doc")
        rt._guard_no_running_gen(PID + 1)                   # 别的项目不受影响


# ── 路由接线 ──────────────────────────────────────────────────────────────────

def test_gen_status_route_is_registered():
    paths = {r.path for r in rt.router.routes}
    assert "/api-test/projects/{project_id}/gen-status" in paths


def test_generate_endpoints_are_guarded_and_tracked():
    """两条生成链路都得接状态：漏一条就还是「切走看不见 + 能重复提交」。"""
    import inspect
    for fn in (rt.generate_api_cases, rt.generate_cases_from_code):
        src = inspect.getsource(fn)
        assert "_guard_no_running_gen(project_id)" in src
        assert "_gen_task_start(project_id," in src
        assert "_gen_task_update(project_id, percent=pct, stage=stage)" in src
        assert "_gen_task_finish(project_id," in src


def test_background_imports_are_inside_try():
    """惰性导入放在 try 外一旦失败，状态会永远停在 running 把项目锁死。"""
    import inspect
    for fn in (rt.generate_api_cases, rt.generate_cases_from_code):
        src = inspect.getsource(fn)
        assert src.index("try:") < src.index("from skills.api_case_generator import")
