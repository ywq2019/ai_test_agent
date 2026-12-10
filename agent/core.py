"""
核心智能代理 - 技能调度与会话状态
- AgentState 按 task_id 隔离，多用户并发操作互不干扰
- UITestAgent 保留单例，负责技能发现/执行分发与文档解析
"""
from typing import Dict, List, Any, Optional
from datetime import datetime
from loguru import logger

from tools.document_parser import document_parser
from skills.skill_registry import skill_registry


class AgentState:
    """单个会话的运行时状态，与其他会话完全隔离。"""
    def __init__(self, task_id: int):
        self.task_id: int = task_id
        self.current_task_status: str = "idle"
        self.document_data: Optional[Dict[str, Any]] = None
        self.intent_history: List[Dict[str, Any]] = []


class UITestAgent:
    """
    技能调度 Agent 单例。
    - 负责技能的发现与执行分发（技能管理页"执行"按钮、/command 自然语言指令）
    - 负责需求文档解析（供 AI 用例生成等共享端点使用）
    所有会话级数据通过 _states[task_id] 隔离存储，并发时互不干扰。
    """

    def __init__(self):
        self._states: Dict[int, AgentState] = {}
        self._websocket_manager: Optional[Any] = None
        self._skills_loaded = False

    # ── 状态管理 ─────────────────────────────────────────────────────────

    def _get_state(self, task_id: int) -> AgentState:
        if task_id not in self._states:
            self._states[task_id] = AgentState(task_id)
        return self._states[task_id]

    def _cleanup_state(self, task_id: int):
        """会话结束后清理状态，释放内存。"""
        self._states.pop(task_id, None)

    # ── 技能 & WebSocket ──────────────────────────────────────────────────

    def load_skills(self):
        if not self._skills_loaded:
            skill_registry.load_skills()
            self._skills_loaded = True
            logger.info(f"Loaded {len(skill_registry.list_skills())} skills")

    def set_websocket_manager(self, manager):
        self._websocket_manager = manager

    async def send_progress(self, data: Dict[str, Any]):
        if self._websocket_manager:
            await self._websocket_manager.broadcast_to_workspace(data, data.get("workspace_id", 0))

    # ── 文档解析 ──────────────────────────────────────────────────────────

    async def parse_document(
        self, document_path: str, task_id: int = None
    ) -> Dict[str, Any]:
        logger.info(f"Parsing document: {document_path}")

        state = self._get_state(task_id or 0)
        state.current_task_status = "parsing"
        await self.send_progress({
            "type": "status",
            "status": "正在解析需求文档...",
            "step": "parse_document",
        })

        document_data = await document_parser.parse(document_path)
        state.document_data = document_data

        await self.send_progress({
            "type": "document_parsed",
            "page_count":      document_data.get("page_count", 0),
            "paragraph_count": document_data.get("paragraph_count", 0),
        })

        logger.info("Document parsed successfully")
        return document_data

    # ── 指令分发 ──────────────────────────────────────────────────────────

    async def handle_command(
        self, message: str, task_id: int = None
    ) -> Dict[str, Any]:
        """自然语言指令分发：优先匹配并执行已注册技能，未命中则返回技能清单提示。"""
        self.load_skills()

        skill_def, handler = skill_registry.find_skill(message)
        if skill_def:
            logger.info(f"Matched skill: {skill_def.name}")
            if skill_registry.is_external_skill(skill_def.name):
                await self.send_progress({
                    "type": "status",
                    "status": f"正在执行技能: {skill_def.name}...",
                    "step": "external_skill",
                })
                result = await skill_registry.execute_external_skill(
                    skill_def.name,
                    action="test",
                    params={"suite": "smoke", "headless": True},
                )
                await self.send_progress({
                    "type": "external_skill_completed",
                    "skill": skill_def.name,
                    "result": result,
                })
                return {"type": "external_skill_result", "skill": skill_def.name, "result": result}
            if handler:
                return await handler(message)

        state = self._get_state(task_id or 0)
        state.intent_history.append({
            "message":       message,
            "matched_skill": skill_def.name if skill_def else None,
            "timestamp":     datetime.utcnow().isoformat(),
        })

        return {
            "type":             "unknown_command",
            "message":          f"无法理解指令: {message}",
            "hint":             "请在技能管理页选择并执行具体技能",
            "available_skills": [s.name for s in skill_registry.list_skills()],
        }

    def get_state(self, task_id: int = None) -> Dict[str, Any]:
        self.load_skills()
        state = self._get_state(task_id or 0) if task_id else AgentState(0)
        return {
            "task_id":       task_id,
            "status":        state.current_task_status,
            "loaded_skills": [s.name for s in skill_registry.list_skills()],
        }

    def get_skills(self) -> List[Dict[str, Any]]:
        self.load_skills()
        return [
            {
                "name":        s.name,
                "description": s.description,
                "version":     s.version,
                "category":    s.category,
                "triggers":    s.triggers,
                "examples":    s.examples,
                "file_path":   s.file_path,
            }
            for s in skill_registry.list_skills()
        ]


uitest_agent = UITestAgent()
