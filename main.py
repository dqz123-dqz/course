#!/usr/bin/env python3
"""
PDF 英文学术论文翻译工具 — 命令行入口
PDF Academic Paper Translator — CLI Entry Point

用法 / Usage:
    python main.py input.pdf output_zh.pdf
    python main.py input.pdf output_zh.pdf --site deepseek
    python main.py input.pdf output_zh.pdf --site kimi --headless
    python main.py input.pdf output_zh.pdf --pages 0 1 2
    python main.py input.pdf output_zh.pdf --user-data-dir /path/to/chrome/profile

功能说明:
    1. 从英文 PDF 提取文本（保留位置、字体、颜色）
    2. 使用 Selenium 驱动 Chrome 浏览器访问 DeepSeek/Kimi/通义千问 网站
    3. 发送翻译请求，包含控制领域专业术语提示
    4. 用翻译后的中文文本覆盖原 PDF，输出格式不变的中文 PDF
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from pdf_translator import PDFTranslator
from pdf_translator.browser_translator import LLMSite


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="将英文学术论文 PDF 翻译为中文（格式保持不变）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  # 使用 DeepSeek（默认）翻译整篇论文
  python main.py paper.pdf paper_zh.pdf

  # 使用 Kimi 翻译，并指定 Chrome 用户目录（保留登录状态）
  python main.py paper.pdf paper_zh.pdf --site kimi \\
      --user-data-dir ~/.config/google-chrome/Default

  # 只翻译第 1-3 页（0-based 索引）
  python main.py paper.pdf paper_zh.pdf --pages 0 1 2

  # 指定外部中文字体（解决字体显示问题）
  python main.py paper.pdf paper_zh.pdf --font /path/to/NotoSansSC.ttf

支持的翻译网站:
  deepseek  —  https://chat.deepseek.com/  （推荐）
  kimi      —  https://kimi.moonshot.cn/
  qwen      —  https://tongyi.aliyun.com/qianwen/
        """,
    )

    parser.add_argument("input", help="输入 PDF 文件路径")
    parser.add_argument("output", help="输出（翻译后）PDF 文件路径")

    parser.add_argument(
        "--site",
        choices=["deepseek", "kimi", "qwen"],
        default="deepseek",
        help="使用哪个大模型网站（默认: deepseek）",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="无头模式运行浏览器（首次使用需登录时请勿使用此选项）",
    )
    parser.add_argument(
        "--user-data-dir",
        metavar="DIR",
        help="Chrome 用户数据目录，用于保留登录状态",
    )
    parser.add_argument(
        "--chromedriver",
        metavar="PATH",
        help="chromedriver 可执行文件路径（不指定则自动下载）",
    )
    parser.add_argument(
        "--font",
        metavar="PATH",
        help="中文字体文件路径（.ttf/.otf），解决中文字符显示问题",
    )
    parser.add_argument(
        "--pages",
        nargs="+",
        type=int,
        metavar="N",
        help="只翻译指定页面（0-based 索引），例如: --pages 0 1 2",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=3,
        metavar="N",
        help="每批翻译的段落数量（默认: 3）",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        metavar="SECONDS",
        help="等待模型回复的超时时间（默认: 120 秒）",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="显示详细日志",
    )

    return parser.parse_args(argv)


def setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    setup_logging(args.verbose)

    # 验证输入文件
    input_path = Path(args.input)
    if not input_path.exists():
        print(f"错误：输入文件不存在: {args.input}", file=sys.stderr)
        return 1
    if not input_path.suffix.lower() == ".pdf":
        print(f"警告：输入文件可能不是 PDF 格式: {args.input}")

    # 确保输出目录存在
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # 选择大模型网站
    site_map = {
        "deepseek": LLMSite.DEEPSEEK,
        "kimi": LLMSite.KIMI,
        "qwen": LLMSite.QWEN,
    }
    site = site_map[args.site]

    print(f"\n{'='*60}")
    print("  英文学术论文 PDF 翻译工具")
    print(f"{'='*60}")
    print(f"  输入:     {args.input}")
    print(f"  输出:     {args.output}")
    print(f"  翻译引擎: {args.site.upper()} ({site_map[args.site].value})")
    if args.pages:
        print(f"  翻译页面: {args.pages}")
    else:
        print("  翻译页面: 全部")
    if args.user_data_dir:
        print(f"  Chrome目录: {args.user_data_dir}")
    print(f"{'='*60}\n")

    # 提示用户
    if not args.headless and not args.user_data_dir:
        print("提示：程序将打开浏览器窗口。如需登录大模型网站账号，")
        print("      请在浏览器中完成登录后，回到终端按 Enter 继续。\n")

    # 执行翻译
    translator = PDFTranslator(
        site=site,
        headless=args.headless,
        user_data_dir=args.user_data_dir,
        chromedriver_path=args.chromedriver,
        font_path=args.font,
        batch_size=args.batch_size,
        response_timeout=args.timeout,
    )

    try:
        translator.translate(
            input_pdf=args.input,
            output_pdf=args.output,
            pages=args.pages,
        )
        print(f"\n翻译完成！输出文件: {args.output}")
        return 0
    except KeyboardInterrupt:
        print("\n用户中断。", file=sys.stderr)
        return 130
    except FileNotFoundError as exc:
        print(f"\n错误：{exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        logging.getLogger(__name__).exception("翻译过程中发生错误")
        print(f"\n翻译失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
