"""
运行时 LLM 配置（跨进程共享）离线回归。

背景：大模型配置页保存原先只改本进程 settings + 写代码目录 .env。容器部署下
app/worker 是两进程两文件系统：worker 拿不到新 Key 持续 401 invalid_api_key，
且 app 容器重建后可写层 .env 丢失。修复为落盘数据卷 llm_config.json（UPLOAD_DIR
父目录，app/worker 共享挂载），所有凭据读取收口到 get_llm_credentials。

覆盖：无文件回退 settings、文件优先、mtime 缓存命中与刷新、损坏文件降级、
save 合并写与 None 跳过、call_llm 与 rag embedding 实际带上运行时 Key、
embedding 模型名随厂商（百炼 text-embedding-v3 / OpenAI 3-small）。

纯函数 + 打桩，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import asyncio
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools import llm_client
from tools.config import settings


@contextmanager
def _isolated_cfg():
    """把运行时配置指到临时目录并清空进程内缓存，模拟独立进程冷启动。"""
    with tempfile.TemporaryDirectory() as td:
        upload = Path(td) / "uploads"
        upload.mkdir()
        old = dict(llm_client._RUNTIME_CFG_CACHE)
        llm_client._RUNTIME_CFG_CACHE.update({"mtime": None, "data": {}})
        with patch.object(settings, "UPLOAD_DIR", str(upload)):
            yield Path(td) / "llm_config.json"
        llm_client._RUNTIME_CFG_CACHE.update(old)


def _write_cfg(path: Path, data: dict):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


# ── 凭据出口：文件优先、缺省回退 ─────────────────────────────────────────────

def test_no_file_falls_back_to_settings():
    with _isolated_cfg() as cfg:
        assert not cfg.exists()
        with patch.object(settings, "AI_API_KEY", "env-key"), \
             patch.object(settings, "AI_API_URL", "https://env.example.com"), \
             patch.object(settings, "AI_MODEL", "env-model"):
            key, url, model = llm_client.get_llm_credentials()
        assert (key, url, model) == ("env-key", "https://env.example.com", "env-model")


def test_runtime_file_overrides_settings():
    with _isolated_cfg() as cfg:
        _write_cfg(cfg, {"AI_API_KEY": "rt-key",
                         "AI_API_URL": "https://rt.example.com/",
                         "AI_MODEL": "rt-model"})
        with patch.object(settings, "AI_API_KEY", "env-key"):
            key, url, model = llm_client.get_llm_credentials()
        assert key == "rt-key"
        assert url == "https://rt.example.com"  # 尾斜杠必须剥掉，避免双 /v1
        assert model == "rt-model"


def test_partial_file_falls_back_per_field():
    """文件只存了 Key 时，URL/模型仍回退 settings，不能整组丢配置。"""
    with _isolated_cfg() as cfg:
        _write_cfg(cfg, {"AI_API_KEY": "rt-key"})
        with patch.object(settings, "AI_API_KEY", "env-key"), \
             patch.object(settings, "AI_API_URL", "https://env.example.com"), \
             patch.object(settings, "AI_MODEL", "env-model"):
            key, url, model = llm_client.get_llm_credentials()
        assert (key, url, model) == ("rt-key", "https://env.example.com", "env-model")


# ── mtime 缓存：不变不重读、变了必须刷新（worker 免重启生效的关键）───────────

def test_mtime_cache_hit_and_refresh():
    with _isolated_cfg() as cfg:
        _write_cfg(cfg, {"AI_API_KEY": "v1"})
        assert llm_client.load_runtime_llm_config()["AI_API_KEY"] == "v1"
        st = cfg.stat()
        # 内容变了但 mtime 不变 → 命中缓存（同进程高频调用不重复读盘）
        _write_cfg(cfg, {"AI_API_KEY": "v2"})
        os.utime(cfg, (st.st_atime, st.st_mtime))
        assert llm_client.load_runtime_llm_config()["AI_API_KEY"] == "v1"
        # mtime 变化（另一进程保存）→ 必须重读拿到新值
        os.utime(cfg, (st.st_atime, st.st_mtime + 10))
        assert llm_client.load_runtime_llm_config()["AI_API_KEY"] == "v2"


def test_corrupt_file_degrades_to_settings():
    with _isolated_cfg() as cfg:
        cfg.write_text("{not json", encoding="utf-8")
        assert llm_client.load_runtime_llm_config() == {}
        with patch.object(settings, "AI_API_KEY", "env-key"):
            assert llm_client.get_llm_credentials()[0] == "env-key"


# ── 保存：合并写、None 跳过、本进程立即可见 ──────────────────────────────────

def test_save_merges_and_skips_none():
    with _isolated_cfg() as cfg:
        llm_client.save_runtime_llm_config(AI_API_KEY="k1", AI_MODEL=None)
        llm_client.save_runtime_llm_config(AI_MODEL="m1", AI_API_KEY=None)
        data = json.loads(cfg.read_text(encoding="utf-8"))
        assert data == {"AI_API_KEY": "k1", "AI_MODEL": "m1"}
        # 保存后本进程缓存强制失效，立即读到新值（模拟配置页保存后的同进程调用）
        assert llm_client.get_llm_credentials()[0] == "k1"


def test_save_visible_to_cold_process():
    """app 进程保存后，worker 冷缓存进程读同一文件必须拿到新 Key。"""
    with _isolated_cfg() as cfg:
        llm_client.save_runtime_llm_config(AI_API_KEY="shared-key")
        llm_client._RUNTIME_CFG_CACHE.update({"mtime": None, "data": {}})  # 模拟 worker 冷启动
        with patch.object(settings, "AI_API_KEY", "your_api_key_here"):
            assert llm_client.get_llm_credentials()[0] == "shared-key"


# ── 真实调用链：call_llm 与 rag embedding 必须带运行时 Key ───────────────────

class _FakeResp:
    status_code = 200
    text = "{}"

    def raise_for_status(self):
        pass

    def json(self):
        return {"choices": [{"message": {"content": "ok"}}],
                "data": [{"embedding": [0.1, 0.2], "index": 0}]}


class _CapClient:
    def __init__(self):
        self.headers = None
        self.payload = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, json=None, headers=None):
        self.headers = headers
        self.payload = json
        return _FakeResp()


def test_call_llm_sends_runtime_key():
    with _isolated_cfg() as cfg:
        _write_cfg(cfg, {"AI_API_KEY": "rt-key", "AI_API_URL": "https://rt.example.com"})
        fake = _CapClient()
        with patch.object(settings, "AI_API_KEY", "your_api_key_here"), \
             patch.object(llm_client.httpx, "AsyncClient", lambda **kw: fake):
            result = asyncio.run(llm_client.call_llm("sys", "user", max_tokens=10))
        assert result == "ok"
        assert fake.headers["Authorization"] == "Bearer rt-key"


def test_rag_embeddings_send_runtime_key():
    from skills import rag
    with _isolated_cfg() as cfg:
        _write_cfg(cfg, {"AI_API_KEY": "rt-key", "AI_API_URL": "https://rt.example.com"})
        fake = _CapClient()
        with patch.object(settings, "AI_API_KEY", "your_api_key_here"), \
             patch.object(httpx, "AsyncClient", lambda **kw: fake):
            vectors = asyncio.run(rag.get_embeddings(["文本"]))
        assert vectors == [[0.1, 0.2]]
        assert fake.headers["Authorization"] == "Bearer rt-key"


def test_embeddings_model_follows_provider():
    """百炼只认 text-embedding-v 系列，OpenAI 名打百炼会 404 model_not_found。"""
    from skills import rag
    for url, expect in (("https://dashscope.aliyuncs.com/compatible-mode", "text-embedding-v3"),
                        ("https://api.openai.com", "text-embedding-3-small")):
        with _isolated_cfg() as cfg:
            _write_cfg(cfg, {"AI_API_KEY": "rt-key", "AI_API_URL": url})
            fake = _CapClient()
            with patch.object(httpx, "AsyncClient", lambda **kw: fake):
                asyncio.run(rag.get_embeddings(["文本"]))
            assert fake.payload["model"] == expect, f"{url} 应用 {expect}"