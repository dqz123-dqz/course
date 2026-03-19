"""
浏览器翻译模块
Browser-based Translation Module

使用 Selenium 驱动 Chrome 浏览器，自动操作 DeepSeek 聊天界面
（https://chat.deepseek.com/）完成翻译，也支持切换到其他大模型网站。

注意：
  - 首次使用时可能需要手动登录 DeepSeek 账号。
  - 程序会暂停等待用户完成登录后再继续。
  - 为减少频繁请求触发风控，每次翻译之间有随机延迟。
"""

from __future__ import annotations

import logging
import random
import re
import time
from enum import Enum
from typing import Optional

try:
    from selenium import webdriver
    from selenium.common.exceptions import (
        NoSuchElementException,
        TimeoutException,
        WebDriverException,
    )
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.chrome.service import Service
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "Selenium 未安装，请运行: pip install selenium"
    ) from exc

try:
    from webdriver_manager.chrome import ChromeDriverManager
    _WDM_AVAILABLE = True
except ImportError:
    _WDM_AVAILABLE = False

logger = logging.getLogger(__name__)


class LLMSite(Enum):
    """支持的大模型网站。"""
    DEEPSEEK = "deepseek"
    KIMI = "kimi"
    QWEN = "qwen"  # 通义千问


# 各大模型网站配置
_SITE_CONFIG: dict[str, dict] = {
    LLMSite.DEEPSEEK.value: {
        "url": "https://chat.deepseek.com/",
        "input_selectors": [
            "textarea#chat-input",
            "textarea[placeholder]",
            "div[contenteditable='true']",
            "textarea",
        ],
        "send_selectors": [
            "button[aria-label='Send message']",
            "button[type='submit']",
            "button.send-btn",
        ],
        "response_selectors": [
            "div.ds-markdown",
            "div.message-content",
            "div[class*='markdown']",
            "div[class*='response']",
            "div[class*='message']:last-child",
        ],
        "login_check": "https://chat.deepseek.com/sign_in",
    },
    LLMSite.KIMI.value: {
        "url": "https://kimi.moonshot.cn/",
        "input_selectors": [
            "div[contenteditable='true']",
            "textarea",
        ],
        "send_selectors": [
            "button[aria-label='发送']",
            "button[type='submit']",
        ],
        "response_selectors": [
            "div.markdown-body",
            "div[class*='message']",
        ],
        "login_check": None,
    },
    LLMSite.QWEN.value: {
        "url": "https://tongyi.aliyun.com/qianwen/",
        "input_selectors": [
            "textarea",
            "div[contenteditable='true']",
        ],
        "send_selectors": [
            "button[class*='send']",
            "button[type='submit']",
        ],
        "response_selectors": [
            "div[class*='markdown']",
            "div[class*='message']",
        ],
        "login_check": None,
    },
}


class BrowserTranslator:
    """
    通过 Selenium 驱动浏览器访问大模型网站完成翻译。

    Parameters
    ----------
    site : LLMSite
        要使用的大模型网站，默认为 DeepSeek。
    headless : bool
        是否以无头模式运行浏览器（无图形界面）。
        注意：无头模式下某些网站可能拒绝访问，建议首次使用有界面模式登录。
    user_data_dir : str, optional
        Chrome 用户数据目录，用于保留登录状态。
        建议设置，避免每次都要重新登录。
    chromedriver_path : str, optional
        手动指定 chromedriver 路径，不指定则自动下载。
    request_delay : tuple[float, float]
        每次翻译请求间随机等待时间范围（秒），用于避免频繁请求触发风控。
    response_timeout : float
        等待模型回复的最长时间（秒）。
    """

    def __init__(
        self,
        site: LLMSite = LLMSite.DEEPSEEK,
        headless: bool = False,
        user_data_dir: Optional[str] = None,
        chromedriver_path: Optional[str] = None,
        request_delay: tuple[float, float] = (3.0, 7.0),
        response_timeout: float = 120.0,
    ) -> None:
        self.site = site
        self.headless = headless
        self.user_data_dir = user_data_dir
        self.chromedriver_path = chromedriver_path
        self.request_delay = request_delay
        self.response_timeout = response_timeout

        self._config = _SITE_CONFIG[site.value]
        self._driver: Optional[webdriver.Chrome] = None
        self._initialized = False

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    def start(self) -> None:
        """启动浏览器并打开大模型网站。"""
        options = self._build_chrome_options()

        if self.chromedriver_path:
            service = Service(self.chromedriver_path)
        elif _WDM_AVAILABLE:
            service = Service(ChromeDriverManager().install())
        else:
            service = Service()  # 依赖 PATH 中的 chromedriver

        self._driver = webdriver.Chrome(service=service, options=options)
        self._driver.implicitly_wait(5)

        logger.info("正在打开 %s ...", self._config["url"])
        self._driver.get(self._config["url"])
        time.sleep(3)

        self._wait_for_login_if_needed()
        self._initialized = True
        logger.info("浏览器初始化完成，可以开始翻译。")

    def stop(self) -> None:
        """关闭浏览器。"""
        if self._driver:
            try:
                self._driver.quit()
            except Exception:
                pass
            self._driver = None
            self._initialized = False

    def __enter__(self) -> "BrowserTranslator":
        self.start()
        return self

    def __exit__(self, *_) -> None:
        self.stop()

    # ------------------------------------------------------------------
    # 翻译接口
    # ------------------------------------------------------------------

    def translate(self, text: str, terminology_hint: str = "") -> str:
        """
        将英文文本翻译为中文。

        Parameters
        ----------
        text : str
            待翻译的英文文本。
        terminology_hint : str
            专业术语提示（由 terminology.build_terminology_prompt() 生成）。

        Returns
        -------
        str
            翻译后的中文文本。若翻译失败返回原文。
        """
        if not self._initialized:
            raise RuntimeError("请先调用 start() 初始化浏览器。")

        if not text.strip():
            return text

        prompt = self._build_prompt(text, terminology_hint)
        logger.debug("发送翻译请求，文本长度: %d 字符", len(text))

        try:
            response = self._send_and_get_response(prompt)
            # 从回复中提取翻译结果（去掉模型可能添加的说明性文字）
            translation = self._extract_translation(response, text)
            # 随机延迟，避免请求过于密集
            time.sleep(random.uniform(*self.request_delay))
            return translation
        except Exception as exc:
            logger.warning("翻译请求失败: %s，返回原文。", exc)
            return text

    def translate_batch(
        self,
        texts: list[str],
        terminology_hint: str = "",
        batch_size: int = 5,
    ) -> list[str]:
        """
        批量翻译文本列表，将多段文本合并为一次请求以节省交互次数。

        Parameters
        ----------
        texts : list[str]
            待翻译的英文文本列表。
        terminology_hint : str
            专业术语提示。
        batch_size : int
            每批最多合并的段落数。

        Returns
        -------
        list[str]
            与输入列表等长的中文翻译列表。
        """
        results: list[str] = []
        for i in range(0, len(texts), batch_size):
            batch = texts[i : i + batch_size]
            non_empty = [t for t in batch if t.strip()]
            if not non_empty:
                results.extend(batch)
                continue

            combined = self._combine_for_batch(batch)
            prompt = self._build_batch_prompt(combined, terminology_hint, len(batch))

            try:
                response = self._send_and_get_response(prompt)
                parsed = self._parse_batch_response(response, batch)
                results.extend(parsed)
            except Exception as exc:
                logger.warning("批量翻译失败: %s，逐条翻译。", exc)
                for text in batch:
                    results.append(self.translate(text, terminology_hint))

            time.sleep(random.uniform(*self.request_delay))

        return results

    # ------------------------------------------------------------------
    # 内部实现
    # ------------------------------------------------------------------

    def _build_chrome_options(self) -> Options:
        """构建 Chrome 启动选项。"""
        options = Options()
        if self.headless:
            options.add_argument("--headless=new")
        if self.user_data_dir:
            options.add_argument(f"--user-data-dir={self.user_data_dir}")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)
        options.add_argument(
            "--user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        )
        return options

    def _wait_for_login_if_needed(self) -> None:
        """
        检测是否需要登录，若需要则暂停并提示用户手动完成登录。
        """
        if not self._driver:
            return

        current_url = self._driver.current_url
        login_patterns = ["sign_in", "login", "signin", "auth", "sso"]
        needs_login = any(p in current_url.lower() for p in login_patterns)

        if needs_login:
            print("\n" + "=" * 60)
            print("【需要登录】检测到登录页面。")
            print(f"请在已打开的浏览器窗口中登录 {self._config['url']}")
            print("登录完成后，回到终端按 Enter 继续...")
            print("=" * 60)
            input()
            time.sleep(2)

    def _find_element_by_selectors(
        self, selectors: list[str], timeout: float = 15.0
    ):
        """尝试多个 CSS 选择器，返回第一个找到的元素。"""
        wait = WebDriverWait(self._driver, timeout)
        for selector in selectors:
            try:
                elem = wait.until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, selector))
                )
                return elem
            except TimeoutException:
                continue
            except Exception:
                continue
        raise NoSuchElementException(
            f"无法找到任何匹配的元素，尝试的选择器: {selectors}"
        )

    def _send_and_get_response(self, prompt: str) -> str:
        """发送消息到聊天框并等待模型回复。"""
        # 找到输入框
        input_box = self._find_element_by_selectors(
            self._config["input_selectors"]
        )

        # 清空并输入提示
        input_box.click()
        time.sleep(0.5)

        # 对于 textarea，使用 clear + send_keys
        # 对于 contenteditable div，需要全选后删除
        tag = input_box.tag_name.lower()
        if tag == "textarea" or tag == "input":
            input_box.clear()
            input_box.send_keys(prompt)
        else:
            # contenteditable
            input_box.send_keys(Keys.CONTROL + "a")
            input_box.send_keys(Keys.DELETE)
            time.sleep(0.3)
            # 逐行输入以避免换行问题
            for line in prompt.split("\n"):
                input_box.send_keys(line)
                input_box.send_keys(Keys.SHIFT + Keys.RETURN)

        time.sleep(1)

        # 发送消息（按 Enter 或点击发送按钮）
        sent = False
        for selector in self._config["send_selectors"]:
            try:
                btn = self._driver.find_element(By.CSS_SELECTOR, selector)
                if btn.is_enabled():
                    btn.click()
                    sent = True
                    break
            except Exception:
                continue

        if not sent:
            # 尝试直接按 Enter
            input_box.send_keys(Keys.RETURN)

        # 等待回复完成
        return self._wait_for_response()

    def _wait_for_response(self) -> str:
        """等待模型生成完毕并提取回复文本。"""
        # 首先等待回复元素出现
        time.sleep(2)

        # 等待"生成中"的加载状态消失（最多等待 response_timeout 秒）
        deadline = time.time() + self.response_timeout
        last_text = ""
        stable_count = 0

        while time.time() < deadline:
            time.sleep(2)
            current_text = self._get_latest_response_text()
            if current_text and current_text == last_text:
                stable_count += 1
                if stable_count >= 3:
                    # 文本连续 6 秒未变化，认为生成完成
                    return current_text
            else:
                stable_count = 0
                last_text = current_text

        logger.warning("等待模型回复超时（%s 秒），返回当前内容。", self.response_timeout)
        return last_text

    def _get_latest_response_text(self) -> str:
        """获取聊天界面最新一条回复的文本内容。"""
        for selector in self._config["response_selectors"]:
            try:
                elements = self._driver.find_elements(By.CSS_SELECTOR, selector)
                if elements:
                    # 取最后一个（最新的回复）
                    return elements[-1].text.strip()
            except Exception:
                continue
        return ""

    @staticmethod
    def _build_prompt(text: str, terminology_hint: str = "") -> str:
        """
        构建单段翻译提示词。
        """
        parts = [
            "请将以下英文学术论文段落翻译为中文。",
            "要求：",
            "1. 保持学术语体，用词准确专业。",
            "2. 保持原文的语义逻辑和段落结构。",
            "3. 只输出翻译结果，不要输出任何解释或说明。",
        ]
        if terminology_hint:
            parts.append(terminology_hint)
        parts.append(f"\n原文：\n{text}\n\n翻译：")
        return "\n".join(parts)

    @staticmethod
    def _build_batch_prompt(
        combined: str, terminology_hint: str, count: int
    ) -> str:
        """
        构建批量翻译提示词，要求模型按编号返回翻译结果。
        """
        parts = [
            f"请将以下 {count} 段英文学术论文文本分别翻译为中文。",
            "要求：",
            "1. 保持学术语体，用词准确专业。",
            "2. 每段翻译结果前用 [段落N] 标记（N 为段落编号）。",
            "3. 只输出翻译结果，不要解释。",
        ]
        if terminology_hint:
            parts.append(terminology_hint)
        parts.append(f"\n{combined}\n\n翻译结果：")
        return "\n".join(parts)

    @staticmethod
    def _combine_for_batch(texts: list[str]) -> str:
        """将多段文本合并为带编号的格式，方便模型按序输出。"""
        lines = []
        for i, text in enumerate(texts, 1):
            lines.append(f"[段落{i}]\n{text}")
        return "\n\n".join(lines)

    @staticmethod
    def _extract_translation(response: str, original: str) -> str:
        """
        从模型回复中提取翻译内容。
        模型有时会在翻译前后添加说明，尝试去掉这些说明。
        """
        if not response:
            return original

        # 去掉常见的前缀说明
        prefixes = [
            "翻译：", "翻译结果：", "中文翻译：", "以下是翻译：",
            "Translation:", "以下为翻译结果：",
        ]
        text = response
        for prefix in prefixes:
            if text.startswith(prefix):
                text = text[len(prefix):].strip()
                break

        return text.strip() if text.strip() else original

    @staticmethod
    def _parse_batch_response(response: str, originals: list[str]) -> list[str]:
        """
        解析批量翻译的回复，按编号分割成列表。
        """
        if not response:
            return list(originals)

        # 尝试按 [段落N] 标记分割
        parts = re.split(r"\[段落\d+\]", response)
        # 第一个 split 结果通常是空字符串（分隔符之前）
        parsed = [p.strip() for p in parts if p.strip()]

        results = []
        for i, original in enumerate(originals):
            if i < len(parsed):
                results.append(parsed[i] if parsed[i] else original)
            else:
                results.append(original)

        return results
