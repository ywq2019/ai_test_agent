"""
单测执行任务状态的离线回归（切菜单不该丢执行进度）。

背景：执行跑在 FastAPI BackgroundTasks 里，客户端断开（切菜单、关页面）不会取消它，
但 useWebSocket 的 onUnmounted 会把 WS 关掉，而 ws_manager.broadcast 对没有连接的
目标直接丢消息 —— 进度和完成事件全丢，用户回到页面只看到空面板，以为任务中断了。
修法与生成任务同款：留一份服务端进程内任务状态（exec-status）供回查，
前端选项目时 resumeExecTask 把进度与结果接回来，轮询兜底 WS。

覆盖：start/update/finish 的字段语义（done 抬满进度、failed 保留原进度、错误串截断）、
view 的 TTL 清理与 running 卡死兜底、返回副本不被外部改写、
公开快照的 idle 兜底与 elapsed_ms（不暴露原始时间戳）、路由注册与执行链路接线。

纯函数 + 打桩，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import contextlib
import inspect
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.routes import api_test as rt

PID = 77


@contextlib.contextmanager
def _clean_registry(ttl=None, stale=None):
    """每个用例 own 自己的注册表，阈值需要改的用完必须还原，否则会污染其它用例。"""
    original_ttl = rt._EXEC_DONE_KEEP_SECS
    original_stale = rt._EXEC_STALE_SECS
    rt._exec_tasks.clear()
    if ttl is not None:
        rt._EXEC_DONE_KEEP_SECS = ttl
    if stale is not None:
        rt._EXEC_STALE_SECS = stale
    try:
        yield
    finally:
        rt._EXEC_DONE_KEEP_SECS = original_ttl
        rt._EXEC_STALE_SECS = original_stale
        rt._exec_tasks.clear()


def _make_stale(seconds=61):
    """把「最后一次进度」拨旧，模拟任务已经死了但状态还挂在 running。"""
    rt._exec_tasks[PID]["updated_at"] = time.time() - seconds


# ── start / update ────────────────────────────────────────────────────────────

def test_start_sets_running_with_total():
    with _clean_registry():
        rt._exec_task_start(PID, 16)
        task = rt._exec_task_view(PID)
        assert task["status"] == "running"
        assert task["total"] == 16 and task["current"] == 0
        assert task["percent"] == 0
        assert task["results"] is None
        assert task["finished_at"] is None


def test_update_carries_percent_and_stage():
    with _clean_registry():
        rt._exec_task_start(PID, 16)
        rt._exec_task_update(PID, percent=50, current=8, stage="8/16 第 2/4 行 · 查询")
        task = rt._exec_task_view(PID)
        assert (task["percent"], task["current"]) == (50, 8)
        assert task["stage"] == "8/16 第 2/4 行 · 查询"
        assert task["status"] == "running"      # 进度更新不该动状态


def test_update_on_unknown_project_is_noop():
    with _clean_registry():
        rt._exec_task_update(999, percent=50)   # 任务已被清掉时不能炸
        assert rt._exec_task_view(999) is None


def test_restart_resets_progress():
    with _clean_registry():
        rt._exec_task_start(PID, 16)
        rt._exec_task_update(PID, percent=80, current=12)
        rt._exec_task_start(PID, 4)
        task = rt._exec_task_view(PID)
        assert task["percent"] == 0 and task["total"] == 4


# ── finish ────────────────────────────────────────────────────────────────────

def test_finish_done_forces_full_percent_and_results():
    with _clean_registry():
        rt._exec_task_start(PID, 2)
        rt._exec_task_update(PID, percent=50, current=1)
        results = [{"case_name": "a", "status": "passed"}, {"case_name": "b", "status": "failed"}]
        rt._exec_task_finish(PID, "done", results=results, passed=1, failed=1, pass_rate=50.0)
        task = rt._exec_task_view(PID)
        assert task["status"] == "done"
        assert task["percent"] == 100
        assert task["results"] == results
        assert (task["passed"], task["failed"], task["pass_rate"]) == (1, 1, 50.0)
        assert task["finished_at"]


def test_finish_failed_keeps_last_percent():
    with _clean_registry():
        rt._exec_task_start(PID, 16)
        rt._exec_task_update(PID, percent=30, current=5)
        rt._exec_task_finish(PID, "failed", error="TimeoutError: 连接超时")
        task = rt._exec_task_view(PID)
        assert task["status"] == "failed"
        assert task["percent"] == 30            # 失败不抬到 100，否则界面显示成完成
        assert task["results"] is None
        assert "TimeoutError" in task["error"]


def test_finish_truncates_long_error():
    with _clean_registry():
        rt._exec_task_start(PID, 1)
        rt._exec_task_finish(PID, "failed", error="X" * 5000)
        assert len(rt._exec_task_view(PID)["error"]) == 300


# ── view：TTL 与副本 ──────────────────────────────────────────────────────────

def test_view_returns_copy_not_live_dict():
    with _clean_registry():
        rt._exec_task_start(PID, 1)
        snap = rt._exec_task_view(PID)
        snap["percent"] = 999
        assert rt._exec_task_view(PID)["percent"] == 0    # 外部改快照不能影响真状态


def test_view_expires_finished_task():
    with _clean_registry(ttl=-1):
        rt._exec_task_start(PID, 1)
        rt._exec_task_finish(PID, "done", results=[], passed=0, failed=0, pass_rate=0)
        assert rt._exec_task_view(PID) is None            # 过期即清，不留一堆历史
        assert PID not in rt._exec_tasks


def test_view_keeps_finished_task_within_ttl():
    with _clean_registry(ttl=600):
        rt._exec_task_start(PID, 1)
        rt._exec_task_finish(PID, "done", results=[{"status": "passed"}], passed=1, failed=0, pass_rate=100)
        assert rt._exec_task_view(PID)["results"]         # 回来补看结果靠这段时间窗


def test_view_never_expires_running_task():
    with _clean_registry(ttl=-1):
        rt._exec_task_start(PID, 1)
        task = rt._exec_task_view(PID)
        assert task and task["status"] == "running"       # 跑着的任务不能被 TTL 抹掉


def test_view_on_unknown_project_returns_none():
    with _clean_registry():
        assert rt._exec_task_view(PID) is None


# ── 卡死兜底：running 长时间没进度 ────────────────────────────────────────────

def test_view_marks_stale_running_as_failed():
    with _clean_registry(stale=60):
        rt._exec_task_start(PID, 1)
        _make_stale()
        task = rt._exec_task_view(PID)
        assert task["status"] == "failed"
        assert "超时未响应" in task["error"]


def test_stale_fallback_is_written_back_into_registry():
    """兜底得落回注册表：只改返回值的话，前端每查一次都还是 running 一直转圈。"""
    with _clean_registry(stale=60):
        rt._exec_task_start(PID, 1)
        _make_stale()
        rt._exec_task_view(PID)
        assert rt._exec_tasks[PID]["status"] == "failed"


def test_view_keeps_running_task_with_recent_progress():
    with _clean_registry(stale=3600):
        rt._exec_task_start(PID, 1)
        rt._exec_task_update(PID, percent=50, current=1)
        task = rt._exec_task_view(PID)
        assert task["status"] == "running" and task["percent"] == 50


def test_progress_update_postpones_stale_deadline():
    """每来一次进度就续期，否则慢一点的真任务会被误判成死的。"""
    with _clean_registry(stale=60):
        rt._exec_task_start(PID, 1)
        rt._exec_tasks[PID]["updated_at"] = time.time() - 59
        rt._exec_task_update(PID, percent=70)
        assert rt._exec_task_view(PID)["status"] == "running"


# ── 公开快照（/exec-status 的响应体）──────────────────────────────────────────

def test_public_snapshot_reports_idle():
    with _clean_registry():
        assert rt._exec_task_public(PID) == {"status": "idle"}


def test_public_snapshot_exposes_elapsed_ms():
    with _clean_registry():
        rt._exec_task_start(PID, 1)
        rt._exec_task_update(PID, percent=10)
        snap = rt._exec_task_public(PID)
        assert snap["status"] == "running"
        assert snap["elapsed_ms"] >= 0


def test_public_snapshot_drops_raw_timestamps():
    with _clean_registry():
        rt._exec_task_start(PID, 1)
        rt._exec_task_finish(PID, "done", results=[], passed=0, failed=0, pass_rate=0)
        snap = rt._exec_task_public(PID)
        for key in ("started_at", "finished_at", "updated_at"):
            assert key not in snap                        # 只给耗时，不给时间戳


def test_public_snapshot_reports_stale_as_failed():
    """前端轮询要靠这个才会停转圈，不然会一直显示「执行中」。"""
    with _clean_registry(stale=60):
        rt._exec_task_start(PID, 1)
        _make_stale()
        assert rt._exec_task_public(PID)["status"] == "failed"


# ── 路由接线 ──────────────────────────────────────────────────────────────────

def test_exec_status_route_is_registered():
    paths = {r.path for r in rt.router.routes}
    assert "/api-test/projects/{project_id}/exec-status" in paths


def test_execute_endpoint_is_tracked():
    """执行链路必须接状态：漏一处就还是「切走看不见」。"""
    src = inspect.getsource(rt.execute_api_cases)
    assert "_exec_task_start(project_id," in src
    assert "_exec_task_update(project_id," in src
    assert '_exec_task_finish(project_id, "done"' in src
    assert '_exec_task_finish(project_id, "failed"' in src


def test_exec_ws_messages_carry_project_id():
    """执行类 WS 消息必须带 project_id：前端靠它挡掉别的项目的残留消息。"""
    src = inspect.getsource(rt.execute_api_cases)
    assert '"project_id": project_id' in src
    # done / error / progress 三类出口都要带
    assert src.count('"project_id": project_id') >= 3