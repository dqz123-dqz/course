"""
翻译协调器
Translation Orchestrator

整合 PDF 处理、浏览器翻译和术语词典，
提供一个高层接口 PDFTranslator，供用户直接调用。
"""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Optional

from .browser_translator import BrowserTranslator, LLMSite
from .pdf_processor import PageContent, PDFProcessor, TextBlock, merge_spans_into_paragraphs
from .terminology import build_terminology_prompt

logger = logging.getLogger(__name__)


class PDFTranslator:
    """
    英文学术论文 PDF → 中文 PDF 翻译器。

    使用方式
    --------
    >>> translator = PDFTranslator(user_data_dir="/path/to/chrome/profile")
    >>> translator.translate("input.pdf", "output_zh.pdf")

    Parameters
    ----------
    site : LLMSite
        要使用的大模型网站，默认 DeepSeek。
    headless : bool
        是否无头模式运行浏览器。首次使用需要登录，建议 False。
    user_data_dir : str, optional
        Chrome 用户数据目录，保存登录状态，避免每次重新登录。
        推荐设置，例如：
          - Linux/macOS: "/home/user/.config/google-chrome/Default"
          - Windows:     "C:\\Users\\user\\AppData\\Local\\Google\\Chrome\\User Data"
    chromedriver_path : str, optional
        手动指定 chromedriver 可执行文件路径。
    font_path : str, optional
        中文字体文件路径（.ttf/.otf）。不指定则使用 PyMuPDF 内置 CJK 字体。
    batch_size : int
        每批翻译的文本段数量。较大的值减少浏览器交互次数，
        但提示词变长可能降低翻译质量。
    request_delay : tuple[float, float]
        两次翻译请求之间的随机等待时间范围（秒）。
    response_timeout : float
        等待模型回复的最长时间（秒）。
    """

    def __init__(
        self,
        site: LLMSite = LLMSite.DEEPSEEK,
        headless: bool = False,
        user_data_dir: Optional[str] = None,
        chromedriver_path: Optional[str] = None,
        font_path: Optional[str] = None,
        batch_size: int = 3,
        request_delay: tuple[float, float] = (3.0, 7.0),
        response_timeout: float = 120.0,
    ) -> None:
        self.site = site
        self.headless = headless
        self.user_data_dir = user_data_dir
        self.chromedriver_path = chromedriver_path
        self.font_path = font_path
        self.batch_size = batch_size
        self.request_delay = request_delay
        self.response_timeout = response_timeout

        self._processor = PDFProcessor(font_path=font_path)
        self._translator: Optional[BrowserTranslator] = None
        self._terminology_hint = build_terminology_prompt()

    # ------------------------------------------------------------------
    # 主翻译接口
    # ------------------------------------------------------------------

    def translate(
        self,
        input_pdf: str,
        output_pdf: str,
        pages: Optional[list[int]] = None,
    ) -> None:
        """
        将输入 PDF 翻译为中文并保存到输出路径。

        Parameters
        ----------
        input_pdf : str
            源英文 PDF 文件路径。
        output_pdf : str
            输出中文 PDF 文件路径。
        pages : list[int], optional
            指定只翻译哪些页（0-based）。None 表示翻译全部页面。
        """
        input_pdf = str(input_pdf)
        output_pdf = str(output_pdf)

        logger.info("开始翻译: %s -> %s", input_pdf, output_pdf)
        start_time = time.time()

        # 1. 提取 PDF 文本
        logger.info("正在提取 PDF 文本...")
        page_contents = self._processor.extract_pages(input_pdf)

        if pages is not None:
            page_contents = [p for p in page_contents if p.page_num in pages]

        total_blocks = sum(len(p.blocks) for p in page_contents)
        logger.info(
            "共提取 %d 页，%d 个文本块，开始翻译...",
            len(page_contents),
            total_blocks,
        )

        # 2. 启动浏览器翻译器
        translator = BrowserTranslator(
            site=self.site,
            headless=self.headless,
            user_data_dir=self.user_data_dir,
            chromedriver_path=self.chromedriver_path,
            request_delay=self.request_delay,
            response_timeout=self.response_timeout,
        )

        with translator:
            # 3. 逐页翻译（段落分组后批量发送）
            for page_content in page_contents:
                self._translate_page(page_content, translator)
                logger.info(
                    "第 %d 页翻译完成 (%d 块)",
                    page_content.page_num + 1,
                    len(page_content.blocks),
                )

        # 4. 将翻译写回 PDF
        logger.info("正在生成翻译后的 PDF...")
        self._processor.build_translated_pdf(
            source_pdf=input_pdf,
            pages=page_contents,
            output_pdf=output_pdf,
        )

        elapsed = time.time() - start_time
        logger.info(
            "翻译完成！耗时 %.1f 秒，输出文件: %s",
            elapsed,
            output_pdf,
        )

    # ------------------------------------------------------------------
    # 内部辅助
    # ------------------------------------------------------------------

    def _translate_page(
        self,
        page_content: PageContent,
        translator: BrowserTranslator,
    ) -> None:
        """翻译单页的所有文本块（按段落批量发送）。"""
        if not page_content.blocks:
            return

        # 将文本块按段落分组，同一段落的文本合并后一起翻译（保证上下文连贯）
        paragraphs = merge_spans_into_paragraphs(page_content)

        for para_blocks in paragraphs:
            para_text = " ".join(b.text for b in para_blocks if b.text.strip())
            if not para_text.strip():
                continue

            translated = translator.translate(
                para_text,
                terminology_hint=self._terminology_hint,
            )

            # 将段落翻译结果按比例分配回各个文本块
            self._distribute_translation(para_blocks, translated)

    @staticmethod
    def _distribute_translation(
        blocks: list[TextBlock], translated: str
    ) -> None:
        """
        将一段翻译文本按各块原文长度比例分配。

        简单策略：若段落只有一块，直接赋值；
        若有多块，将翻译文本按空格/标点切分并依次分配。
        更精确的分配依赖复杂的对齐算法，此处采用简化方案。
        """
        if not blocks:
            return

        if len(blocks) == 1:
            blocks[0].translated_text = translated
            return

        # 多块：按原始文本长度比例切分翻译文本
        total_en_len = sum(len(b.text) for b in blocks)
        if total_en_len == 0:
            for b in blocks:
                b.translated_text = ""
            return

        # 尝试按句子切分翻译结果
        zh_sentences = _split_chinese_text(translated)

        if len(zh_sentences) == len(blocks):
            for block, sentence in zip(blocks, zh_sentences):
                block.translated_text = sentence
        else:
            # 回退：按字符比例切分中文文本
            zh_chars = list(translated)
            pos = 0
            for i, block in enumerate(blocks):
                if i == len(blocks) - 1:
                    block.translated_text = "".join(zh_chars[pos:])
                else:
                    ratio = len(block.text) / total_en_len
                    count = max(1, int(len(translated) * ratio))
                    block.translated_text = "".join(zh_chars[pos : pos + count])
                    pos += count


def _split_chinese_text(text: str) -> list[str]:
    """
    按中文句子分隔符切分文本，返回非空句子列表。
    """
    # 按句号、感叹号、问号切分（保留分隔符）
    parts = re.split(r"(?<=[。！？；])", text)
    return [p.strip() for p in parts if p.strip()]
