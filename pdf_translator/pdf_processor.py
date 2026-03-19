"""
PDF处理模块
PDF Processing Module

使用 PyMuPDF (fitz) 提取 PDF 的文本块（含坐标、字体、字号、颜色），
并在保持原始布局的前提下将翻译后的中文文本写回 PDF。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

try:
    import fitz  # PyMuPDF
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "PyMuPDF 未安装，请运行: pip install pymupdf"
    ) from exc


# 默认嵌入的中文字体名称（PyMuPDF 内置 CJK 支持字体）
CJK_FONT = "china-s"  # PyMuPDF 内置简体中文字体


@dataclass
class TextBlock:
    """代表 PDF 页面中一个文本块的所有信息。"""

    page_num: int
    bbox: tuple[float, float, float, float]  # (x0, y0, x1, y1)
    text: str
    font_size: float
    font_name: str
    color: int  # RGB packed as integer (0xRRGGBB)
    origin: tuple[float, float]  # 基线起点

    # 翻译后的中文文本（填充后使用）
    translated_text: str = ""

    @property
    def width(self) -> float:
        return self.bbox[2] - self.bbox[0]

    @property
    def height(self) -> float:
        return self.bbox[3] - self.bbox[1]


@dataclass
class PageContent:
    """一页 PDF 的所有文本块集合。"""

    page_num: int
    width: float
    height: float
    blocks: list[TextBlock] = field(default_factory=list)

    @property
    def full_text(self) -> str:
        """按阅读顺序返回全页拼接文本（段落间用换行分隔）。"""
        return "\n".join(b.text for b in self.blocks if b.text.strip())


class PDFProcessor:
    """
    PDF 处理器：负责提取文本与重建翻译后的 PDF。

    工作流程：
    1. extract_pages()  —— 从源 PDF 提取各页文本块
    2. （外部翻译各块的 translated_text）
    3. build_translated_pdf() —— 用中文覆盖原文并保存新 PDF
    """

    # 忽略过短或只含数字/符号的文本块（如页码、公式编号）
    MIN_TEXT_LENGTH = 3
    # 公式/特殊符号判断：若文本中字母占比低于此阈值则跳过翻译
    ALPHA_RATIO_THRESHOLD = 0.3

    def __init__(self, font_path: Optional[str] = None) -> None:
        """
        Parameters
        ----------
        font_path : str, optional
            外部中文字体文件路径（.ttf/.otf）。
            若为 None，则使用 PyMuPDF 内置 CJK 字体。
        """
        self.font_path = font_path

    # ------------------------------------------------------------------
    # 公共接口
    # ------------------------------------------------------------------

    def extract_pages(self, pdf_path: str) -> list[PageContent]:
        """
        提取 PDF 所有页面的文本块。

        Returns
        -------
        list[PageContent]
            按页码排列的页面内容列表。
        """
        pdf_path = str(pdf_path)
        doc = fitz.open(pdf_path)
        pages: list[PageContent] = []

        try:
            for page_num in range(len(doc)):
                page = doc[page_num]
                page_content = self._extract_page(page, page_num)
                pages.append(page_content)
        finally:
            doc.close()

        return pages

    def build_translated_pdf(
        self,
        source_pdf: str,
        pages: list[PageContent],
        output_pdf: str,
    ) -> None:
        """
        基于已翻译的文本块，生成保持原始布局的中文 PDF。

        策略：
        1. 对需要翻译的文本块添加 PDF 涂改注释（Redact Annotation）
        2. 调用 apply_redactions() 从 PDF 流中彻底移除原始英文文本
        3. 在同一位置写入中文文本
        4. 未翻译的块（如公式、图注编号）保持不变

        Parameters
        ----------
        source_pdf : str
            原始 PDF 文件路径。
        pages : list[PageContent]
            含翻译结果的页面内容列表（来自 extract_pages 并填充 translated_text）。
        output_pdf : str
            输出 PDF 文件路径。
        """
        source_pdf = str(source_pdf)
        output_pdf = str(output_pdf)

        doc = fitz.open(source_pdf)
        try:
            for page_content in pages:
                if page_content.page_num >= len(doc):
                    continue
                page = doc[page_content.page_num]
                self._apply_translations_to_page(page, page_content)

            doc.save(output_pdf, garbage=4, deflate=True)
        finally:
            doc.close()

    # ------------------------------------------------------------------
    # 私有方法
    # ------------------------------------------------------------------

    def _extract_page(self, page: "fitz.Page", page_num: int) -> PageContent:
        """从单页提取文本块。"""
        rect = page.rect
        page_content = PageContent(
            page_num=page_num,
            width=rect.width,
            height=rect.height,
        )

        # 使用字典模式获取详细文本信息（包含字体、颜色等）
        blocks_data = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)

        for block in blocks_data.get("blocks", []):
            if block.get("type") != 0:  # 0 = 文本块；1 = 图片块
                continue

            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    text = span.get("text", "").strip()
                    if not self._should_translate(text):
                        continue

                    bbox = tuple(span["bbox"])  # (x0, y0, x1, y1)
                    origin = span.get("origin", (bbox[0], bbox[3]))

                    text_block = TextBlock(
                        page_num=page_num,
                        bbox=bbox,
                        text=text,
                        font_size=span.get("size", 11.0),
                        font_name=span.get("font", ""),
                        color=span.get("color", 0),
                        origin=origin,
                    )
                    page_content.blocks.append(text_block)

        return page_content

    def _should_translate(self, text: str) -> bool:
        """
        判断一个文本片段是否需要翻译。
        跳过：过短的文本、纯数字/符号、已经是中文的文本、公式。
        """
        if len(text) < self.MIN_TEXT_LENGTH:
            return False

        # 已经包含中文字符则跳过
        if re.search(r"[\u4e00-\u9fff]", text):
            return False

        # 只有数字、标点、括号等，无字母
        alpha_chars = sum(1 for c in text if c.isalpha())
        if alpha_chars == 0:
            return False

        # 字母占比过低（可能是公式）
        ratio = alpha_chars / max(len(text), 1)
        if ratio < self.ALPHA_RATIO_THRESHOLD:
            return False

        return True

    def _apply_translations_to_page(
        self, page: "fitz.Page", page_content: PageContent
    ) -> None:
        """
        将翻译文本写回单页。

        两步流程：
        1. 对所有有翻译的文本块添加涂改注释，然后应用（彻底删除原始英文）
        2. 在原位置用 insert_text 写入中文文本
        """
        blocks_to_translate = [
            b for b in page_content.blocks if b.translated_text
        ]
        if not blocks_to_translate:
            return

        # 步骤 1：添加涂改注释（覆盖原始英文文本所在区域）
        for block in blocks_to_translate:
            rect = fitz.Rect(block.bbox)
            # 稍微扩大矩形，确保完整覆盖字符（含上下行间距）
            expanded = rect + (-1, -2, 1, 2)
            page.add_redact_annot(expanded)

        # 应用涂改（从 PDF 流中彻底移除被涂改区域内的文本；保留图片）
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE)

        # 步骤 2：在原位置写入中文文本
        for block in blocks_to_translate:
            font_size = self._calc_font_size(block)

            # 将 packed int 颜色转换为 (r, g, b) 浮点元组
            color_int = block.color
            r = ((color_int >> 16) & 0xFF) / 255.0
            g = ((color_int >> 8) & 0xFF) / 255.0
            b_ch = (color_int & 0xFF) / 255.0
            text_color = (r, g, b_ch)

            # 使用 origin（基线起点）插入文本
            self._insert_chinese_text_at_origin(
                page=page,
                origin=block.origin,
                rect=fitz.Rect(block.bbox),
                text=block.translated_text,
                font_size=font_size,
                color=text_color,
            )

    def _calc_font_size(self, block: TextBlock) -> float:
        """
        根据文本块的英文字数与宽度估算合适的中文字号。
        """
        base_size = block.font_size
        en_chars = len(block.text)
        zh_chars = len(block.translated_text)

        if zh_chars == 0:
            return base_size

        # 英文字符平均宽约为 0.6 * font_size，中文字符约为 1.0 * font_size
        # 估算中文文本所需宽度与原始宽度的比例，进而调整字号
        available_width = block.width
        if available_width <= 0:
            return base_size

        estimated_zh_width = zh_chars * base_size * 1.0
        if estimated_zh_width > available_width * 1.2:
            scale = available_width / estimated_zh_width
            adjusted = base_size * scale
            # 字号下限：保证可读性
            return max(adjusted, base_size * 0.5)

        return base_size

    def _insert_chinese_text_at_origin(
        self,
        page: "fitz.Page",
        origin: tuple[float, float],
        rect: "fitz.Rect",
        text: str,
        font_size: float,
        color: tuple[float, float, float],
    ) -> None:
        """
        在指定基线位置插入中文文本。

        若文本超出行宽，会尝试缩小字号自适应。
        """
        if self.font_path:
            fontfile = self.font_path
            fontname = "custom_cjk"
        else:
            fontfile = None
            fontname = CJK_FONT

        # 尝试插入；若返回值小于等于0则说明有文字溢出
        try:
            result = page.insert_text(
                (origin[0], origin[1]),
                text,
                fontname=fontname,
                fontfile=fontfile,
                fontsize=font_size,
                color=color,
            )
        except Exception:
            # 降级：缩小字号后重试
            try:
                page.insert_text(
                    (origin[0], origin[1]),
                    text,
                    fontname=fontname,
                    fontfile=fontfile,
                    fontsize=max(font_size * 0.7, 6.0),
                    color=color,
                )
            except Exception:
                pass  # 无法写入时跳过


def merge_spans_into_paragraphs(
    page_content: PageContent,
    line_gap_threshold: float = 2.0,
) -> list[list[TextBlock]]:
    """
    将同一页的文本块按行间距分组，形成"段落"。
    相邻块的 y 坐标差小于 line_gap_threshold 倍行高时视为同一段落。

    Returns
    -------
    list[list[TextBlock]]
        每个元素是属于同一段落的文本块列表。
    """
    if not page_content.blocks:
        return []

    sorted_blocks = sorted(page_content.blocks, key=lambda b: (b.bbox[1], b.bbox[0]))
    paragraphs: list[list[TextBlock]] = []
    current_para: list[TextBlock] = [sorted_blocks[0]]

    for prev, curr in zip(sorted_blocks, sorted_blocks[1:]):
        prev_height = prev.height or prev.font_size
        y_gap = curr.bbox[1] - prev.bbox[3]  # curr.top - prev.bottom
        if y_gap <= line_gap_threshold * prev_height:
            current_para.append(curr)
        else:
            paragraphs.append(current_para)
            current_para = [curr]

    if current_para:
        paragraphs.append(current_para)

    return paragraphs
