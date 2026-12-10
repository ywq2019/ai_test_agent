"""
LangChain 工具注册模块 - 自动发现和注册技能
仅保留文档解析工具（WebUI 自动化模块已移除）
"""
import asyncio
import yaml
from typing import Dict, List, Any, Optional
from pathlib import Path
from loguru import logger
from langchain.tools import tool


@tool
def parse_document(
    document_path: str,
    file_type: str = "auto"
) -> Dict[str, Any]:
    """
    解析PDF、Word等需求文档，提取测试需求信息
    
    Args:
        document_path: 文档文件路径
        file_type: 文件类型 (auto/pdf/docx/txt)
    
    Returns:
        包含文档内容的字典
    """
    from skills.document_parser.scripts.run import execute
    return asyncio.run(execute(document_path, file_type))


# 核心工具列表
CORE_TOOLS = [
    parse_document,
]


class ToolRegistry:
    def __init__(self):
        self.tools = []
        self.skills_dir = Path(__file__).parent
    
    def discover_skills(self) -> List[Dict[str, Any]]:
        """
        自动发现技能目录
        
        Returns:
            技能元数据列表
        """
        skills = []
        
        for item in self.skills_dir.iterdir():
            if item.is_dir() and not item.name.startswith('_'):
                metadata_path = item / "metadata.yaml"
                script_path = item / "scripts" / "run.py"
                
                if metadata_path.exists() and script_path.exists():
                    try:
                        with open(metadata_path, 'r', encoding='utf-8') as f:
                            metadata = yaml.safe_load(f)
                        
                        skills.append({
                            "name": metadata.get("name", item.name),
                            "directory": item.name,
                            "metadata": metadata,
                            "script_path": str(script_path)
                        })
                        
                        logger.info(f"发现技能: {metadata.get('name', item.name)}")
                        
                    except Exception as e:
                        logger.error(f"加载技能元数据失败 {item.name}: {e}")
        
        return skills
    
    def register_all(self):
        """注册所有工具"""
        self.tools = CORE_TOOLS
        
        # 自动发现并注册新技能
        discovered_skills = self.discover_skills()
        logger.info(f"自动发现 {len(discovered_skills)} 个技能")
        
        # 这里可以扩展为动态加载新技能
        # 目前只注册核心工具
        logger.info(f"已注册 {len(self.tools)} 个 LangChain 工具")
    
    def get_tools(self):
        """获取所有工具"""
        if not self.tools:
            self.register_all()
        return self.tools
    
    def get_tool_by_name(self, name: str):
        """按名称获取工具"""
        for tool_obj in self.get_tools():
            if tool_obj.name == name:
                return tool_obj
        return None
    
    def list_skills(self) -> List[Dict[str, Any]]:
        """列出所有技能信息"""
        skills = self.discover_skills()
        
        # 添加核心工具信息
        for tool_obj in self.tools:
            skills.append({
                "name": tool_obj.name,
                "description": tool_obj.description,
                "type": "core",
                "metadata": {}
            })
        
        return skills


# 全局工具注册表
tool_registry = ToolRegistry()
