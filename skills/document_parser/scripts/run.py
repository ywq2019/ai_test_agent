"""
文档解析器 - 核心执行逻辑
"""
import asyncio
from typing import Dict, Any, Optional
from loguru import logger


async def execute(
    document_path: str,
    file_type: str = "auto"
) -> Dict[str, Any]:
    """
    解析文档或需求文件夹
    
    Args:
        document_path: 文档文件路径，或一个需求目录路径（传目录时递归合并其中
            全部支持格式的文档，每段内容前标注「## 文件 n：相对路径」）
        file_type: 文件类型 (auto/pdf/docx/txt)，对目录无效（按扩展名逐个识别）
    
    Returns:
        包含文档内容的字典，文件夹来源额外给出 file_count/files/skipped/image_paths
    """
    logger.info(f"开始解析文档: {document_path}")
    
    # 延迟导入以避免启动时的依赖问题
    from tools.document_parser import document_parser
    
    try:
        document_data = await document_parser.parse(document_path)
        is_dir = (document_data.get("metadata") or {}).get("format") == "directory"

        if is_dir:
            img_n = len(document_data.get("image_paths") or [])
            message = (
                f"需求文件夹解析完成: 纳入 {document_data.get('file_count', 0)} 个文档，"
                f"图片 {img_n} 张，"
                f"跳过 {len(document_data.get('skipped') or [])} 个，"
                f"合并 {len(document_data.get('content', ''))} 字"
            )
        else:
            message = f"文档解析完成: {document_data.get('page_count', 0)} 页"

        result = {
            "status": "success",
            "page_count": document_data.get("page_count", 0),
            "paragraph_count": document_data.get("paragraph_count", 0),
            "file_count": document_data.get("file_count", 1),
            "files": document_data.get("files", []),
            "skipped": document_data.get("skipped", []),
            # 图片不参与文本合并，只给出路径，由上层交给视觉模型解读
            "image_paths": document_data.get("image_paths", []),
            "content": document_data.get("content", ""),
            "metadata": document_data.get("metadata", {}),
            "message": message
        }
        
        logger.info(message)
        return result
        
    except Exception as e:
        logger.error(f"文档解析失败: {str(e)}")
        return {
            "status": "error",
            "page_count": 0,
            "paragraph_count": 0,
            "file_count": 0,
            "files": [],
            "skipped": [],
            "image_paths": [],
            "content": "",
            "metadata": {},
            "message": f"文档解析失败: {str(e)}"
        }


def get_metadata() -> Dict[str, Any]:
    """获取技能元数据"""
    import yaml
    from pathlib import Path
    
    skill_dir = Path(__file__).parent.parent
    metadata_path = skill_dir / "metadata.yaml"
    
    if metadata_path.exists():
        with open(metadata_path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)
    
    return {}


if __name__ == "__main__":
    # 命令行测试
    import sys
    
    if len(sys.argv) < 2:
        print("Usage: python run.py <document_path_or_directory>")
        sys.exit(1)
    
    doc_path = sys.argv[1]
    result = asyncio.run(execute(doc_path))
    if result["status"] == "success" and result.get("file_count", 1) > 1:
        print(f"解析结果: {result['file_count']} 个文件, "
              f"{result['paragraph_count']} 段落, 图片 {len(result['image_paths'])} 张, "
              f"跳过 {len(result['skipped'])} 个")
    else:
        print(f"解析结果: {result['page_count']} 页, {result['paragraph_count']} 段落, "
              f"图片 {len(result['image_paths'])} 张")