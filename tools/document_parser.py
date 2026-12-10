"""
文档解析工具 - 支持 PDF / DOCX / TXT / MD / CSV / XLSX / HTML / PPTX / JSON
支持单个文件，也支持一个「需求文件夹」（递归收集目录内全部可解析文档后合并）
目录内的图片（原型图 / 界面截图 / 流程图）不参与文本合并，单独以 image_paths 交给视觉解读链路
"""
import os
import re
import csv
import json
import html as _htmllib
import base64
from io import StringIO
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple
from loguru import logger

# ── 可选依赖，缺失时优雅降级 ──────────────────────────────────────────
# pymupdf (fitz) 优先，中文 PDF 兼容性更好；不可用时降级到 PyPDF2
# PyMuPDF ≥1.24 规范名是 pymupdf，fitz 已弃用（import 会打 FutureWarning），故优先新名、回退老名。
try:
    import pymupdf as _fitz
    _HAS_FITZ = True
except ImportError:
    try:
        import fitz as _fitz  # 老版本 PyMuPDF 回退
        _HAS_FITZ = True
    except ImportError:
        _fitz = None
        _HAS_FITZ = False

try:
    from PyPDF2 import PdfReader
except ImportError:
    PdfReader = None

try:
    from docx import Document as DocxDocument
except ImportError:
    DocxDocument = None

try:
    import openpyxl
except ImportError:
    openpyxl = None

try:
    from pptx import Presentation
except ImportError:
    Presentation = None

try:
    from html.parser import HTMLParser as _HTMLParser
    _HAS_HTML_PARSER = True
except ImportError:
    _HAS_HTML_PARSER = False


# ── 轻量 HTML → text 提取器 ──────────────────────────────────────────
class _TextExtractor(_HTMLParser if _HAS_HTML_PARSER else object):
    def __init__(self):
        if _HAS_HTML_PARSER:
            super().__init__()
        self._parts: List[str] = []
        self._skip = False

    def handle_starttag(self, tag, attrs):
        self._skip = tag in ("script", "style")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = False

    def handle_data(self, data):
        if not self._skip and data.strip():
            self._parts.append(data.strip())

    def get_text(self) -> str:
        return "\n".join(self._parts)


def _detect_encoding(raw: bytes) -> str:
    """简单编码探测：utf-8 → gbk → latin-1"""
    for enc in ("utf-8", "gbk", "utf-16", "latin-1"):
        try:
            raw.decode(enc)
            return enc
        except (UnicodeDecodeError, LookupError):
            pass
    return "latin-1"


_NUM_RUN = re.compile(r"(\d+)")


def _natural_key(text: str) -> list:
    """自然排序 key：让 V1_02 排在 V1_10 前面，其余按字典序。

    元素统一为 (类型, 数值, 文本) 三元组，避免 int 与 str 直接比较报错。
    """
    key = []
    for part in _NUM_RUN.split(text.lower()):
        if part == "":
            continue
        if part.isdigit():
            key.append((0, int(part), ""))
        else:
            key.append((1, 0, part))
    return key


_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")


def _scan_js_strings(src: str) -> List[str]:
    r"""扫描 JS/TS 源码，抽取字符串字面量（'...' \"...\" \`...\`）的文本内容。

    先剥离块注释，避免注释里的引号误吞代码；转义按 \\n \\t \\uXXXX 还原。
    这是启发式解析，用于从「需求正文写在 js 里」的原型导出物中捞取文本，
    不追求语法正确，只尽量还原人类可读内容。
    """
    src = re.sub(r"/\*.*?\*/", " ", src, flags=re.DOTALL)
    out: List[str] = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c in ('"', "'", "`"):
            q = c
            i += 1
            buf: List[str] = []
            closed = False
            while i < n:
                d = src[i]
                if d == "\\":
                    if i + 1 < n:
                        nx = src[i + 1]
                        if nx == "n":
                            buf.append("\n")
                        elif nx == "t":
                            buf.append(" ")
                        elif nx == "r":
                            pass
                        elif nx == "u" and len(src[i + 2:i + 6]) == 4 and all(
                            ch in "0123456789abcdefABCDEF" for ch in src[i + 2:i + 6]
                        ):
                            try:
                                buf.append(chr(int(src[i + 2:i + 6], 16)))
                                i += 6
                                continue
                            except ValueError:
                                buf.append(nx)
                        else:
                            buf.append(nx)
                    i += 2
                    continue
                if d == q:
                    closed = True
                    i += 1
                    break
                buf.append(d)
                i += 1
            if closed:
                s = "".join(buf)
                if s.strip():
                    out.append(s)
            continue
        i += 1
    return out


class DocumentParser:
    SUPPORTED = {
        ".pdf", ".docx", ".doc",
        ".txt", ".md",
        ".csv",
        ".xlsx", ".xls",
        ".html", ".htm",
        ".pptx",
        ".json",
        # 需求原型（Axure / 静态导出）常把正文写进 js 字符串，抽取文本后纳入
        ".js", ".mjs", ".cjs",
    }

    def is_supported(self, file_path: str) -> bool:
        return Path(file_path).suffix.lower() in self.SUPPORTED

    def is_supported_image(self, file_path: str) -> bool:
        return Path(file_path).suffix.lower() in self.SUPPORTED_IMAGE_EXTS

    # ── 需求文件夹 ────────────────────────────────────────────────────
    # 需求常以「一个目录 + 多个 md/docx」的形式存放（例如按页面拆分的
    # V1-ScanHub_01_总览.md、V1-ScanHub_02_首页.md）。这里递归收集目录内
    # 全部可解析文件，逐个解析后合并为一份带来源标注的文本。
    MAX_DIR_FILES = 300                      # 单个目录最多解析的文件数
    MAX_DIR_CHARS = 400_000                  # 合并文本总量上限，超出截断
    MAX_FILE_BYTES = 20 * 1024 * 1024        # 单个文件大小上限
    MAX_DIR_IMAGES = 100                     # 单次需求最多解读的图片数（完整 PRD 交互图较多）
    MAX_IMAGE_BYTES = 5 * 1024 * 1024        # 单张图片大小上限
    MAX_IMAGES_TOTAL_BYTES = 120 * 1024 * 1024  # 图片原始字节总量上限（base64 后会膨胀 ~33%）
    SUPPORTED_IMAGE_EXTS = {
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp",
    }
    _IMAGE_MEDIA_TYPES = {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    }
    _IGNORE_DIRS = {
        "node_modules", "__pycache__", ".pytest_cache", ".venv", "venv",
        "dist", "build", ".idea", ".vscode", "screenshots", "reports",
    }

    def collect_directory_files(self, dir_path: str) -> Tuple[List[Path], List[Path], List[Dict[str, Any]]]:
        """递归收集目录内可解析文档与需求图片。

        返回 (文档列表, 图片列表, 被跳过文件的 [{path, reason}] 明细)。
        图片不参与文本合并，只作为视觉解读素材交给调用方。
        """
        root = Path(dir_path)
        picked: List[Path] = []
        images: List[Path] = []
        skipped: List[Dict[str, Any]] = []

        for cur_dir, dir_names, file_names in os.walk(root):
            # 原地裁剪噪音目录，避免无谓遍历
            dir_names[:] = [
                d for d in dir_names
                if not d.startswith(".") and d.lower() not in self._IGNORE_DIRS
            ]
            base = Path(cur_dir)
            for name in sorted(file_names):
                if name.startswith(".") or name.startswith("~$"):
                    continue          # 隐藏文件与 Office 临时文件
                f = base / name
                rel = f.relative_to(root).as_posix()
                ext = f.suffix.lower()
                if ext in self.SUPPORTED_IMAGE_EXTS:
                    # 图片走视觉解读通道，不当作文本解析
                    try:
                        size = f.stat().st_size
                    except OSError as e:
                        skipped.append({"path": rel, "reason": f"无法读取: {e}"})
                        continue
                    if size == 0:
                        skipped.append({"path": rel, "reason": "空图片文件"})
                    elif size > self.MAX_IMAGE_BYTES:
                        skipped.append({"path": rel, "reason": f"单张图片超过 {self.MAX_IMAGE_BYTES // 1024 // 1024}MB"})
                    else:
                        images.append(f)
                    continue
                if ext not in self.SUPPORTED:
                    skipped.append({"path": rel, "reason": f"不支持的格式 {ext or '(无扩展名)'}"})
                    continue
                try:
                    size = f.stat().st_size
                except OSError as e:
                    skipped.append({"path": rel, "reason": f"无法读取: {e}"})
                    continue
                if size == 0:
                    skipped.append({"path": rel, "reason": "空文件"})
                elif size > self.MAX_FILE_BYTES:
                    skipped.append({"path": rel, "reason": f"单文件超过 {self.MAX_FILE_BYTES // 1024 // 1024}MB"})
                else:
                    picked.append(f)

        picked.sort(key=lambda p: _natural_key(p.relative_to(root).as_posix()))
        if len(picked) > self.MAX_DIR_FILES:
            for extra in picked[self.MAX_DIR_FILES:]:
                skipped.append({"path": extra.relative_to(root).as_posix(),
                                "reason": f"超出目录文件数上限 {self.MAX_DIR_FILES}"})
            picked = picked[: self.MAX_DIR_FILES]

        images.sort(key=lambda p: _natural_key(p.relative_to(root).as_posix()))
        if len(images) > self.MAX_DIR_IMAGES:
            for extra in images[self.MAX_DIR_IMAGES:]:
                skipped.append({"path": extra.relative_to(root).as_posix(),
                                "reason": f"超出图片数量上限 {self.MAX_DIR_IMAGES}"})
            images = images[: self.MAX_DIR_IMAGES]
        return picked, images, skipped

    async def parse_directory(self, dir_path: str) -> Dict[str, Any]:
        """解析需求文件夹：逐文件解析并按来源路径分段合并，目录内图片另存为 image_paths。"""
        root = Path(dir_path)
        picked, images, skipped = self.collect_directory_files(dir_path)
        if not picked and not images:
            raise ValueError(
                f"目录内没有可解析的需求文件或图片: {dir_path}，"
                f"支持格式: {', '.join(sorted(self.SUPPORTED))}，"
                f"图片: {', '.join(sorted(self.SUPPORTED_IMAGE_EXTS))}"
            )

        parts: List[str] = []
        parsed_files: List[Dict[str, Any]] = []
        used = 0
        truncated = False
        total = len(picked)

        for idx, f in enumerate(picked, 1):
            rel = f.relative_to(root).as_posix()
            try:
                single = await self.parse(str(f))
                text = (single.get("content") or "").strip()
            except Exception as e:
                logger.warning(f"目录内文件解析失败 {rel}: {type(e).__name__}: {e}")
                skipped.append({"path": rel, "reason": f"解析失败: {type(e).__name__}: {e}"})
                continue
            if not text:
                skipped.append({"path": rel, "reason": "未提取到文本内容"})
                continue

            budget = self.MAX_DIR_CHARS - used
            if len(text) > budget:
                text = text[:budget] + "\n（该文件超出总量上限，内容已截断）"
                truncated = True
            # 来源标注用二级标题，便于模块识别与后续分段索引按文件定位
            parts.append(f"\n## 文件 {idx}/{total}：{rel}\n\n{text}\n")
            used += len(text)
            parsed_files.append({
                "path": rel,
                "format": f.suffix.lower().lstrip("."),
                "chars": len(text),
                "paragraph_count": single.get("paragraph_count", 0),
            })
            if used >= self.MAX_DIR_CHARS:
                truncated = True
                for rest in picked[idx:]:
                    skipped.append({"path": rest.relative_to(root).as_posix(),
                                    "reason": "超出合并文本总量上限，未解析"})
                break

        if not parsed_files and not images:
            raise ValueError(f"目录内所有文件都无法提取文本: {dir_path}")

        merged = "".join(parts)
        header = ""
        if parsed_files:
            header += (
                f"本需求由 {len(parsed_files)} 个文档组成，各文档内容以下方「## 文件 n：路径」分段给出，"
                f"同一功能可能只出现在其中一个文档中，请按文档边界识别功能模块。\n"
            )
        if truncated:
            header += "注意：因内容体量过大，末尾部分文档被截断或未纳入。\n"
        if images:
            header += (
                f"本需求另有 {len(images)} 张图片（原型图 / 界面截图 / 流程图），"
                f"已由视觉模型逐张解读为文字，并入下方需求内容。\n"
            )
        if not parsed_files:
            header += "（本目录内没有文本文档，需求内容以图片解读段落为准。）\n"
        content = header + merged

        logger.info(
            f"需求文件夹解析完成: {dir_path} → {len(parsed_files)}/{total} 个文档, "
            f"图片 {len(images)} 张, 合并 {len(content)} 字, 跳过 {len(skipped)} 个"
        )
        return {
            "content": content,
            "page_count": 0,
            "paragraph_count": len([l for l in merged.splitlines() if l.strip()]),
            "file_count": len(parsed_files),
            "files": parsed_files,
            "image_paths": [str(p) for p in images],
            "skipped": skipped,
            "structured": self._structure_content(merged),
            "metadata": {
                "format": "directory",
                "root": str(root),
                "files": len(parsed_files),
                "images": len(images),
                "skipped": len(skipped),
                "truncated": truncated,
            },
        }

    def load_image(self, file_path: str) -> Dict[str, Any]:
        """把单张需求图片读为 base64 负载，供视觉模型解读。"""
        f = Path(file_path)
        ext = f.suffix.lower()
        if ext not in self.SUPPORTED_IMAGE_EXTS:
            raise ValueError(f"不支持的图片格式: {ext or '(无扩展名)'}")
        size = f.stat().st_size
        if size == 0:
            raise ValueError("空图片文件")
        if size > self.MAX_IMAGE_BYTES:
            raise ValueError(f"单张图片超过 {self.MAX_IMAGE_BYTES // 1024 // 1024}MB")
        return {
            "name": f.name,
            "path": str(f),
            "media_type": self._IMAGE_MEDIA_TYPES.get(ext, "image/png"),
            "data": base64.b64encode(f.read_bytes()).decode(),
            "bytes": size,
        }

    def load_images(
        self, image_paths: List[str]
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """批量读取需求图片，返回 (可解读负载, 跳过明细 [{path, reason}])。

        必须在删除 uploads 临时批次之前调用，否则图片文件已不存在。
        超出数量 / 单张大小 / 总量上限的图片不报错，只记入 skipped。
        """
        payloads: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []
        used = 0

        for raw in image_paths or []:
            f = Path(raw)
            try:
                item = self.load_image(str(f))
            except Exception as e:
                skipped.append({"path": f.name, "reason": str(e) or type(e).__name__})
                continue
            if len(payloads) >= self.MAX_DIR_IMAGES:
                skipped.append({"path": item["name"],
                                "reason": f"超出图片数量上限 {self.MAX_DIR_IMAGES}"})
                continue
            if used + item["bytes"] > self.MAX_IMAGES_TOTAL_BYTES:
                skipped.append({"path": item["name"],
                                "reason": f"图片总量超过 {self.MAX_IMAGES_TOTAL_BYTES // 1024 // 1024}MB，未解读"})
                continue
            used += item["bytes"]
            payloads.append(item)
        return payloads, skipped

    async def parse(self, file_path: str) -> Dict[str, Any]:
        target = Path(file_path)
        if target.is_dir():
            # 文件夹来源：递归合并目录内所有可解析文档（图片走 load_images 通道）
            return await self.parse_directory(file_path)
        ext = target.suffix.lower()
        parsers = {
            ".pdf":  self._parse_pdf,
            ".docx": self._parse_docx,
            ".doc":  self._parse_docx,
            ".txt":  self._parse_txt,
            ".md":   self._parse_md,
            ".csv":  self._parse_csv,
            ".xlsx": self._parse_xlsx,
            ".xls":  self._parse_xlsx,
            ".html": self._parse_html,
            ".htm":  self._parse_html,
            ".pptx": self._parse_pptx,
            ".json": self._parse_json,
            ".js":   self._parse_script,
            ".mjs":  self._parse_script,
            ".cjs":  self._parse_script,
        }
        fn = parsers.get(ext)
        if fn is None:
            raise ValueError(f"不支持的文档格式: {ext}，支持格式: {', '.join(sorted(self.SUPPORTED))}")
        return await fn(file_path)

    # ── PDF ──────────────────────────────────────────────────────────
    async def _parse_pdf(self, file_path: str) -> Dict[str, Any]:
        """
        PDF 文本提取：优先使用 pymupdf(fitz)，中文兼容性更好；
        不可用时降级到 PyPDF2。
        """
        pages_text = []

        if _HAS_FITZ:
            # pymupdf — 正确处理中文 PDF（Unicode 直接提取）
            doc = _fitz.open(file_path)
            for i, page in enumerate(doc):
                t = page.get_text() or ""
                pages_text.append({"page": i + 1, "text": t})
            doc.close()
            logger.info(f"PDF 解析完成 (pymupdf): {len(pages_text)} 页")
        elif PdfReader is not None:
            # PyPDF2 降级（部分中文 PDF 可能乱码）
            reader = PdfReader(file_path)
            for i, page in enumerate(reader.pages):
                t = page.extract_text() or ""
                pages_text.append({"page": i + 1, "text": t})
            logger.info(f"PDF 解析完成 (PyPDF2): {len(pages_text)} 页")
        else:
            raise ImportError("请安装 PDF 解析库：pip install pymupdf")

        content = "\n".join(p["text"] for p in pages_text)
        return {
            "content": content,
            "page_count": len(pages_text),
            "paragraph_count": len([l for l in content.splitlines() if l.strip()]),
            "pages": pages_text,
            "structured": self._structure_content(content),
            "metadata": {"format": "pdf", "pages": len(pages_text)},
        }

    # ── DOCX ─────────────────────────────────────────────────────────
    async def _parse_docx(self, file_path: str) -> Dict[str, Any]:
        if DocxDocument is None:
            raise ImportError("请安装 python-docx：pip install python-docx")
        doc = DocxDocument(file_path)
        paras = [p.text for p in doc.paragraphs if p.text.strip()]
        tables = []
        for tbl in doc.tables:
            tables.append([[cell.text for cell in row.cells] for row in tbl.rows])
        content = "\n".join(paras)
        logger.info(f"DOCX 解析完成: {len(paras)} 段落, {len(tables)} 表格")
        return {
            "content": content,
            "page_count": 0,
            "paragraph_count": len(paras),
            "table_count": len(tables),
            "tables": tables,
            "structured": self._structure_content(content),
            "metadata": {"format": "docx", "paragraphs": len(paras), "tables": len(tables)},
        }

    # ── TXT ──────────────────────────────────────────────────────────
    async def _parse_txt(self, file_path: str) -> Dict[str, Any]:
        raw = Path(file_path).read_bytes()
        enc = _detect_encoding(raw)
        content = raw.decode(enc, errors="replace")
        lines = [l for l in content.splitlines() if l.strip()]
        logger.info(f"TXT 解析完成: {len(lines)} 行, 编码 {enc}")
        return {
            "content": content,
            "page_count": 0,
            "paragraph_count": len(lines),
            "structured": self._structure_content(content),
            "metadata": {"format": "txt", "encoding": enc, "lines": len(lines)},
        }

    # ── Markdown ─────────────────────────────────────────────────────
    async def _parse_md(self, file_path: str) -> Dict[str, Any]:
        raw = Path(file_path).read_bytes()
        enc = _detect_encoding(raw)
        content = raw.decode(enc, errors="replace")
        # 去掉 markdown 语法符号，方便后续提取
        plain = re.sub(r"#{1,6}\s", "", content)
        plain = re.sub(r"\*{1,2}(.+?)\*{1,2}", r"\1", plain)
        plain = re.sub(r"`{1,3}[^`]*`{1,3}", "", plain)
        plain = re.sub(r"\[(.+?)\]\(.+?\)", r"\1", plain)
        lines = [l for l in plain.splitlines() if l.strip()]
        headings = [l.strip() for l in content.splitlines() if re.match(r"^#{1,6}\s", l)]
        logger.info(f"Markdown 解析完成: {len(headings)} 个标题")
        return {
            "content": content,
            "page_count": 0,
            "paragraph_count": len(lines),
            "headings": headings,
            "structured": self._structure_content(plain),
            "metadata": {"format": "md", "encoding": enc, "headings": len(headings)},
        }

    # ── CSV ──────────────────────────────────────────────────────────
    async def _parse_csv(self, file_path: str) -> Dict[str, Any]:
        raw = Path(file_path).read_bytes()
        enc = _detect_encoding(raw)
        text = raw.decode(enc, errors="replace")
        reader = csv.reader(StringIO(text))
        rows = list(reader)
        headers = rows[0] if rows else []
        # 将表格转换为易读文本
        lines = [", ".join(r) for r in rows]
        content = "\n".join(lines)
        logger.info(f"CSV 解析完成: {len(rows)} 行, {len(headers)} 列")
        return {
            "content": content,
            "page_count": 0,
            "paragraph_count": len(rows),
            "headers": headers,
            "row_count": len(rows),
            "col_count": len(headers),
            "structured": self._structure_content(content),
            "metadata": {"format": "csv", "rows": len(rows), "columns": len(headers)},
        }

    # ── Excel (xlsx/xls) ─────────────────────────────────────────────
    async def _parse_xlsx(self, file_path: str) -> Dict[str, Any]:
        if openpyxl is None:
            raise ImportError("请安装 openpyxl：pip install openpyxl")
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        all_lines = []
        sheet_info = []
        for sheet in wb.worksheets:
            rows_text = []
            for row in sheet.iter_rows(values_only=True):
                cells = [str(c) if c is not None else "" for c in row]
                if any(c.strip() for c in cells):
                    rows_text.append(", ".join(cells))
            all_lines.append(f"[Sheet: {sheet.title}]")
            all_lines.extend(rows_text)
            sheet_info.append({"name": sheet.title, "rows": len(rows_text)})
        wb.close()
        content = "\n".join(all_lines)
        total_rows = sum(s["rows"] for s in sheet_info)
        logger.info(f"Excel 解析完成: {len(sheet_info)} 个 Sheet, {total_rows} 行")
        return {
            "content": content,
            "page_count": len(sheet_info),
            "paragraph_count": total_rows,
            "sheets": sheet_info,
            "structured": self._structure_content(content),
            "metadata": {"format": "xlsx", "sheets": len(sheet_info), "total_rows": total_rows},
        }

    # ── HTML ─────────────────────────────────────────────────────────
    async def _parse_html(self, file_path: str) -> Dict[str, Any]:
        raw = Path(file_path).read_bytes()
        enc = _detect_encoding(raw)
        html_text = raw.decode(enc, errors="replace")

        # 优先用 BeautifulSoup 精准提取主内容区域
        content = self._extract_html_main_content(html_text)

        # 如果主内容提取结果太少（SPA/数据导出类 HTML），尝试从 script 标签里提取 JSON 数据
        if len(content) < 200:
            content = self._extract_script_data(html_text) or content

        # BeautifulSoup 不可用时，退回轻量提取器
        if not content:
            if _HAS_HTML_PARSER:
                extractor = _TextExtractor()
                extractor.feed(html_text)
                content = extractor.get_text()
            else:
                content = re.sub(r"<[^>]+>", " ", html_text)
            content = re.sub(r"\s{3,}", "\n\n", content).strip()

        lines = [l for l in content.splitlines() if l.strip()]
        logger.info(f"HTML 解析完成: {len(lines)} 行")
        return {
            "content": content,
            "page_count": 0,
            "paragraph_count": len(lines),
            "structured": self._structure_content(content),
            "metadata": {"format": "html", "encoding": enc},
        }

    def _extract_html_main_content(self, html_text: str) -> str:
        """用 BeautifulSoup 清洗 HTML，提取主需求内容区域。
        策略（保守优先，避免误删正文）：
        1. 只删语义明确的噪音标签（script/style/nav/footer 等 HTML5 结构标签）
        2. 优先从语义主内容容器提取，找到就只取那一块
        3. 找不到则全文 get_text，再做行级过滤去掉明显 UI 碎片
        """
        try:
            from bs4 import BeautifulSoup, Comment

            soup = BeautifulSoup(html_text, "html.parser")

            # Step1: 只删语义明确的噪音标签（不做 class 关键词匹配，避免误伤正文）
            _NOISE_TAGS = [
                "script", "style", "head", "meta", "link", "noscript",
                "nav", "footer", "aside", "iframe", "svg", "canvas",
            ]
            for tag in soup(_NOISE_TAGS):
                tag.decompose()
            # 删 HTML 注释
            for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
                comment.extract()

            # Step2: 优先从语义主内容区提取（找到就只取那一块，大幅减少噪音）
            _MAIN_SELECTORS = [
                "main", "article",
                "[role='main']",
                "#content", "#main", "#main-content", "#page-content",
                "#app-content", "#editor-content",
                ".main-content", ".page-content", ".article-content",
                ".wiki-content", ".doc-content", ".markdown-body",
                ".ql-editor", ".ProseMirror",           # 富文本编辑器
                ".requirement-content", ".spec-content",
            ]
            raw_text = ""
            for sel in _MAIN_SELECTORS:
                try:
                    node = soup.select_one(sel)
                    if node:
                        candidate = node.get_text(separator="\n", strip=True)
                        if len(candidate) >= 200:
                            raw_text = candidate
                            logger.info(f"HTML 主内容区命中: {sel}，{len(raw_text)} 字")
                            break
                except Exception:
                    continue

            # 未命中主内容区，退回全文 get_text
            if not raw_text:
                raw_text = soup.get_text(separator="\n", strip=True)
                logger.info(f"HTML 未命中主内容区，使用全文 get_text，{len(raw_text)} 字")

            # Step3: 行级过滤——只去掉极短碎片和纯符号行，保留所有正文
            lines_kept = []
            for line in raw_text.splitlines():
                line = line.strip()
                if not line:
                    continue
                # 过滤：纯空白 / 纯数字符号行（如页码、分隔线）
                if re.fullmatch(r'[\d\s\-–—|/\\·•○●□■◆▷▶→←★☆※…。，,\.]+', line):
                    continue
                # 过滤：极短行（3字以内），通常是图标/数字/单字按钮
                if len(line) <= 3:
                    continue
                lines_kept.append(line)

            result = re.sub(r'\n{3,}', '\n\n', "\n".join(lines_kept)).strip()
            logger.info(f"HTML 主内容提取: {len(html_text)} → {len(result)} 字")
            return result

        except ImportError:
            logger.debug("BeautifulSoup 不可用，跳过主内容提取")
            return ""
        except Exception as e:
            logger.warning(f"HTML 主内容提取失败: {e}")
            return ""

    def _extract_script_data(self, html_text: str) -> str:
        """从 script 标签中提取 JS 变量赋值的 JSON 数据，转为可读文本。"""
        # 用字符串搜索代替正则，避免大文件回溯爆炸
        pos = 0
        while True:
            start = html_text.find("<script", pos)
            if start == -1:
                break
            tag_end = html_text.find(">", start)
            if tag_end == -1:
                break
            content_start = tag_end + 1
            end = html_text.find("</script>", content_start)
            if end == -1:
                end = len(html_text)
            script = html_text[content_start:end].strip()
            pos = end + 9

            if len(script) < 100:
                continue
            # 匹配 const/let/var xxx = [...] 或 = {...}
            m = re.match(r"(?:const|let|var)\s+\w+\s*=\s*(\[|{)", script)
            if not m:
                continue
            json_start_idx = m.start(1)
            json_str = script[json_start_idx:]
            try:
                data, _ = json.JSONDecoder().raw_decode(json_str)
                result = self._flatten_json_to_text(data)
                if len(result) > 100:
                    logger.info(f"从 script 标签提取文本: {len(result)} 字符")
                    return result
            except (json.JSONDecodeError, ValueError):
                pass
        return ""

    def _flatten_json_to_text(self, data, depth: int = 0, _acc: list = None) -> str:
        """递归把 JSON 数据转成纯文本，方便 AI 理解。超过 30000 字符时提前停止。"""
        if _acc is None:
            _acc = []
        indent = "  " * depth
        if isinstance(data, list):
            for item in data:
                if sum(len(x) for x in _acc) >= 30000:
                    break
                self._flatten_json_to_text(item, depth, _acc)
        elif isinstance(data, dict):
            for k, v in data.items():
                if sum(len(x) for x in _acc) >= 30000:
                    break
                if isinstance(v, (dict, list)):
                    _acc.append(f"{indent}{k}:\n")
                    self._flatten_json_to_text(v, depth + 1, _acc)
                elif v and str(v).strip():
                    _acc.append(f"{indent}{k}: {v}\n")
        else:
            if data and str(data).strip():
                _acc.append(f"{indent}{data}\n")
        return "".join(_acc)

    # ── PowerPoint ───────────────────────────────────────────────────
    async def _parse_pptx(self, file_path: str) -> Dict[str, Any]:
        if Presentation is None:
            raise ImportError("请安装 python-pptx：pip install python-pptx")
        prs = Presentation(file_path)
        slides_text = []
        for i, slide in enumerate(prs.slides):
            parts = []
            for shape in slide.shapes:
                if hasattr(shape, "text") and shape.text.strip():
                    parts.append(shape.text.strip())
            slides_text.append({"slide": i + 1, "text": "\n".join(parts)})
        content = "\n\n".join(f"[幻灯片 {s['slide']}]\n{s['text']}" for s in slides_text)
        logger.info(f"PPTX 解析完成: {len(slides_text)} 页")
        return {
            "content": content,
            "page_count": len(slides_text),
            "paragraph_count": len([l for l in content.splitlines() if l.strip()]),
            "slides": slides_text,
            "structured": self._structure_content(content),
            "metadata": {"format": "pptx", "slides": len(slides_text)},
        }

    # ── JSON ─────────────────────────────────────────────────────────
    async def _parse_json(self, file_path: str) -> Dict[str, Any]:
        raw = Path(file_path).read_bytes()
        enc = _detect_encoding(raw)
        text = raw.decode(enc, errors="replace")
        try:
            data = json.loads(text)
            content = json.dumps(data, ensure_ascii=False, indent=2)
        except json.JSONDecodeError:
            content = text
            data = {}
        lines = [l for l in content.splitlines() if l.strip()]
        logger.info(f"JSON 解析完成: {len(lines)} 行")
        return {
            "content": content,
            "page_count": 0,
            "paragraph_count": len(lines),
            "structured": self._structure_content(content),
            "metadata": {"format": "json"},
        }

    # ── 脚本（.js/.mjs/.cjs，需求正文写在字符串里） ────────────────────
    def _extract_script_text(self, source: str) -> str:
        """从 JS 源码里抽取人类可读文本：取字符串字面量 → 去 HTML 标签 →
        还实体 → 只保留含中文或较长英文句子的片段，丢弃标识符/选择器/路径等代码噪声。"""
        seen = set()
        kept: List[str] = []
        for raw in _scan_js_strings(source):
            t = re.sub(r"<[^>]+>", " ", raw)      # 去 HTML 标签
            t = _htmllib.unescape(t)               # &lt; &amp; &#39; 等
            t = re.sub(r"\s+", " ", t).strip()
            if len(t) < 6:
                continue
            cjk = len(_CJK_RE.findall(t))
            words = len(t.split())
            # 含足够中文，或是可读的英文句子（多词）才保留
            if cjk < 4 and words < 5:
                continue
            # 无中文且像代码 / CSS / 选择器 / 路径，丢弃（避免把实现细节灌进需求）
            if cjk < 4 and (
                re.search(r"[{};]|=>|\bfunction\b|\bvar\b|\breturn\b", t)
                or t.startswith((".", "#", "/", "@", "http"))
            ):
                continue
            if t in seen:
                continue
            seen.add(t)
            kept.append(t)
        return "\n".join(kept)

    async def _parse_script(self, file_path: str) -> Dict[str, Any]:
        raw = Path(file_path).read_bytes()
        enc = _detect_encoding(raw)
        source = raw.decode(enc, errors="replace")
        # 只纳入抽取到的人类可读文本；抽不到就返回空，由目录解析记为“未提取到文本”跳过，
        # 绝不回退到原始代码，避免把纯实现类脚本（如引擎代码）灌进需求上下文。
        content = self._extract_script_text(source)
        lines = [l for l in content.splitlines() if l.strip()]
        logger.info(f"脚本文件文本抽取完成: {len(lines)} 行, 编码 {enc}")
        return {
            "content": content,
            "page_count": 0,
            "paragraph_count": len(lines),
            "structured": self._structure_content(content),
            "metadata": {
                "format": Path(file_path).suffix.lower().lstrip("."),
                "encoding": enc,
                "lines": len(lines),
            },
        }

    # ── 通用结构化提取 ────────────────────────────────────────────────
    def _structure_content(self, text: str) -> Dict[str, Any]:
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        sections, current_title, items = [], None, []
        for line in lines:
            if self._is_heading(line):
                if current_title:
                    sections.append({"title": current_title, "items": items})
                current_title, items = line, []
            else:
                items.append(line)
        if current_title:
            sections.append({"title": current_title, "items": items})
        return {
            "sections": sections,
            "functional_points": self._extract_functional_points(text),
            "validation_rules": self._extract_validation_rules(text),
            "business_flows": self._extract_business_flows(text),
        }

    def _is_heading(self, line: str) -> bool:
        patterns = [
            r"^\d+[\.、]", r"^[一二三四五六七八九十]+[\.、]",
            r"^[A-Z][\.\)]", r"^\[.+\]$", r"^#{1,6}\s",
        ]
        return any(re.match(p, line) for p in patterns) or (len(line) < 50 and line.isupper())

    def _extract_functional_points(self, text: str) -> List[str]:
        pts = []
        for p in [r"功能[：:]\s*(.+?)(?=\n|$)", r"需求[：:]\s*(.+?)(?=\n|$)"]:
            pts.extend(re.findall(p, text))
        return list(set(pts))

    def _extract_validation_rules(self, text: str) -> List[str]:
        rules = []
        for p in [r"校验[规则]?[：:]\s*(.+?)(?=\n|$)", r"规则[：:]\s*(.+?)(?=\n|$)"]:
            rules.extend(re.findall(p, text))
        return list(set(rules))

    def _extract_business_flows(self, text: str) -> List[str]:
        flows = []
        for p in [r"流程[：:]\s*(.+?)(?=\n|$)", r"步骤[：:]\s*(.+?)(?=\n|$)"]:
            flows.extend(re.findall(p, text))
        return list(set(flows))


document_parser = DocumentParser()
