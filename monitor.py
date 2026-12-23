"""
WhatsApp Web Monitor - Monitors a WhatsApp group chat for new messages.

Uses Selenium with a dedicated browser profile (Chrome or Firefox, not the user's main browser).
On first run, the user scans a QR code to log into WhatsApp Web. The session
persists in the dedicated profile for subsequent runs.

Requirements:
    pip install selenium webdriver-manager

Usage:
    python monitor.py

Configuration: Edit config.json (copy from config.example.json)
"""

import json
import time
import logging
import os
import sys
import hashlib
import subprocess
import tempfile
import threading
from datetime import datetime

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.firefox.service import Service as FirefoxService
from selenium.webdriver.firefox.options import Options as FirefoxOptions
from selenium.common.exceptions import (
    TimeoutException,
    NoSuchElementException,
    StaleElementReferenceException,
    WebDriverException,
    ElementClickInterceptedException,
)

from parser import SignalParser
from signal_writer import SignalWriter

# Optional AI parser support. If an AI parser implementation is not available
# the monitor will fall back to the regex `SignalParser` above.
try:
    from ai_parser import AISignalParser  # optional dependency
    AI_AVAILABLE = True
except Exception:
    AISignalParser = None
    AI_AVAILABLE = False

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------

def setup_logging(config):
    log_config = config.get("logging", {})
    level = getattr(logging, log_config.get("level", "INFO").upper(), logging.INFO)
    log_file = log_config.get("log_file", "signal_bridge.log")

    log_dir = os.path.dirname(log_file)
    if log_dir:
        os.makedirs(log_dir, exist_ok=True)

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    from logging.handlers import RotatingFileHandler
    max_bytes = log_config.get("max_log_size_mb", 10) * 1024 * 1024
    backup_count = log_config.get("backup_count", 3)

    file_handler = RotatingFileHandler(
        log_file, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)

    trade_event_log = os.path.join(os.path.dirname(log_file) or ".", "monitor_trade_events.log")
    trade_event_handler = RotatingFileHandler(
        trade_event_log, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
    )
    trade_event_handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)

    trade_event_logger = logging.getLogger("trade_events")
    trade_event_logger.setLevel(level)
    trade_event_logger.propagate = False
    trade_event_logger.handlers.clear()
    trade_event_logger.addHandler(trade_event_handler)
    trade_event_logger.info("monitor_log_test|status=active|path=%s", trade_event_log)


logger = logging.getLogger(__name__)
trade_event_logger = logging.getLogger("trade_events")


def _deep_merge(base, override):
    """Merge dictionaries recursively so local overrides can replace nested config values."""
    result = dict(base or {})
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def resolve_ai_api_key(ai_config=None):
    """Return the AI API key from explicit config, a local secret file, or environment variables."""
    ai_config = ai_config or {}
    configured = ai_config.get("api_key", "")
    if configured and configured not in ("", "YOUR_GROQ_API_KEY_HERE"):
        return configured

    for env_var in ("GROQ_API_KEY", "AI_API_KEY", "OPENAI_API_KEY"):
        env_value = os.getenv(env_var, "").strip()
        if env_value and env_value not in ("YOUR_GROQ_API_KEY_HERE", "YOUR_API_KEY_HERE"):
            return env_value

    return configured


# ---------------------------------------------------------------------------
# WhatsApp Web Monitor
# ---------------------------------------------------------------------------

class WhatsAppMonitor:
    """
    Monitors a WhatsApp group chat for new messages using WhatsApp Web.

    Uses data-testid attributes (more stable than class names) with
    multiple fallback selectors for compatibility across WhatsApp versions.
    """

    WHATSAPP_WEB_URL = "https://web.whatsapp.com/"

    # Multiple selectors per element type for resilience against DOM changes.
    # Listed in priority order — first match wins.
    LOGIN_INDICATORS = [
        # Chat list container (logged in)
        '[data-testid="chat-list"]',
        'div[data-testid="cell-frame-container"]',
        '#pane-side',
        'div[role="grid"]',
        # Search box (logged in)
        '[data-testid="chat-list-search"]',
        'div[contenteditable="true"][data-tab="3"]',
        # Message input (logged in, chat open)
        'div[contenteditable="true"][data-tab="10"]',
        'div[contenteditable="true"][data-tab="1"]',
    ]

    QR_INDICATORS = [
        # QR code (not logged in)
        'canvas',
        '[data-testid="qrcode"]',
        'div[role="img"]',
        'img[alt="QR code"]',
        # Phone number linking (alternative login)
        '[data-testid="link-with-phone-number"]',
        'div[role="button"]',
    ]

    CHAT_ENTRY_SELECTORS = [
        '[data-testid="cell-frame-container"]',
        'div[role="listitem"]',
        'div[class*="chat"]',
    ]

    CHAT_TITLE_SELECTORS = [
        'span[title]',
        'span[dir="auto"][title]',
    ]

    MESSAGE_SELECTORS = [
        'div[data-testid="msg-container"]',
        'div.message-in',
        'div.message-out',
        'div[role="row"]',
        'div[data-id^="true_"]',
        'div[class*="message"]',
    ]

    MESSAGE_TEXT_SELECTORS = [
        'span.selectable-text.copyable-text',
        'span.selectable-text',
        'span[dir="ltr"]',
        'span[dir="auto"]',
    ]

    SEARCH_BOX_SELECTORS = [
        '[data-testid="chat-list-search"]',
        'div[contenteditable="true"][data-tab="3"]',
        'div[contenteditable="true"][data-tab="1"]',
        'input[type="text"]',
    ]

    def __init__(self, config: dict):
        self.config = config
        wa_config = config["whatsapp"]

        group_names = wa_config.get("group_names")
        if group_names is None:
            group_names = wa_config.get("group_name")
            if isinstance(group_names, str):
                group_names = [group_names]
            elif group_names is None:
                group_names = []

        if isinstance(group_names, str):
            group_names = [group_names]

        self._group_lock = threading.RLock()
        self.group_names = [str(name).strip() for name in group_names if str(name).strip()]
        self.group_name = self.group_names[0] if self.group_names else ""
        self.config_path = None
        self.browser_type = str(wa_config.get("browser", "firefox")).strip().lower()
        if self.browser_type not in ("chrome", "firefox"):
            logger.warning("Unknown browser '%s'; defaulting to Firefox.", self.browser_type)
            self.browser_type = "firefox"
        self.chrome_profile_path = wa_config.get("chrome_profile_path", os.path.join(os.getcwd(), "chrome-profile"))
        self.firefox_profile_path = wa_config.get("firefox_profile_path", os.path.join(os.getcwd(), "firefox-profile"))
        self.firefox_binary_path = wa_config.get("firefox_binary_path", "")
        os.makedirs(self.firefox_profile_path, exist_ok=True)
        os.makedirs(self.chrome_profile_path, exist_ok=True)
        self.poll_interval = wa_config.get("poll_interval_seconds", 2)
        self.headless = wa_config.get("headless", False)
        self.max_messages = wa_config.get("max_messages_per_scan", 20)
        self.browser_refresh_memory_mb = float(
            wa_config.get("browser_refresh_memory_mb", wa_config.get("browser_restart_memory_mb", 2500))
        )
        self.browser_refresh_interval_seconds = int(
            wa_config.get("browser_refresh_interval_seconds", wa_config.get("browser_restart_interval_seconds", 7200))
        )
        self.browser_memory_log_interval_seconds = int(wa_config.get("browser_memory_log_interval_seconds", 60))
        self._last_browser_refresh = time.time()
        self._memory_refresh_triggered = False
        self._last_memory_log = 0.0

        sf_config = config["signal_file"]
        self.signal_output_path = sf_config["output_path"]
        self.signal_processed_path = sf_config.get("processed_path", os.path.splitext(self.signal_output_path)[0] + ".processed.txt")
        self.clear_signal_queue_on_startup = bool(sf_config.get("clear_on_startup", True))

        p_config = config.get("parser", {})
        self.parser_enabled = p_config.get("enabled", True)

        regex_parser = SignalParser(
            symbol_aliases=p_config.get("symbol_aliases"),
            default_symbol=p_config.get("default_symbol", "XAUUSD"),
            min_confidence=p_config.get("min_confidence", 0.4),
            pip_value=p_config.get("pip_value", 1.0),
            max_limit_sl_distance=p_config.get("max_limit_sl_distance", 10.0),
            limit_sl_cap_distance=p_config.get("limit_sl_cap_distance", 7.0),
            pip_to_price_ratio=p_config.get("pip_to_price_ratio", 0.01),
        )

        # AI parser (if configured and parsing is enabled)
        ai_config = config.get("ai_parser", {})
        resolved_api_key = resolve_ai_api_key(ai_config)
        if self.parser_enabled:
            if ai_config.get("enabled", False) and AI_AVAILABLE and resolved_api_key not in ("", "YOUR_GROQ_API_KEY_HERE"):
                try:
                    self.parser = AISignalParser(
                        api_key=resolved_api_key,
                        model=ai_config.get("model", "llama-3.3-70b-versatile"),
                        base_url=ai_config.get("base_url", "https://api.groq.com/openai/v1"),
                        fallback_parser=regex_parser,
                    )
                    self.parser_source = "AI"
                    logger.info("Using AI-powered parser (with regex fallback)")
                except Exception as exc:
                    self.parser = regex_parser
                    self.parser_source = "regex"
                    logger.error("Failed to initialize AI parser; falling back to regex parser.", exc_info=True)
            else:
                self.parser = regex_parser
                self.parser_source = "regex"
                if ai_config.get("enabled", False) and not AI_AVAILABLE:
                    logger.warning("AI parser enabled in config, but the optional ai_parser module is not installed. Using regex parser.")
                    logger.warning("Install the AI parser package or remove ai_parser.enabled from config.")
                elif ai_config.get("enabled", False) and resolved_api_key in ("", "YOUR_GROQ_API_KEY_HERE"):
                    logger.warning("AI parser enabled but no valid API key provided. Using regex parser.")
                    logger.warning("Set GROQ_API_KEY or create config.local.json with ai_parser.api_key.")
                else:
                    logger.info("Using regex parser (set ai_parser.enabled=true in config to use AI)")
        else:
            self.parser = None
            self.parser_source = "disabled"
            logger.info("Parser is disabled. Incoming messages will not be parsed.")

        self.writer = SignalWriter(
            output_path=self.signal_output_path,
            max_signals=sf_config.get("max_signals_in_file", 50),
            temp_suffix=sf_config.get("temp_suffix", ".tmp"),
            encoding=sf_config.get("encoding", "utf-8"),
            processed_path=self.signal_processed_path,
        )

        self.driver = None
        self._seen_message_hashes = set()
        self._logged_in = False
        self._active_group_name = ""

    # ------------------------------------------------------------------
    # Browser / Selenium setup
    # ------------------------------------------------------------------

    def _create_firefox_driver(self):
        """Create Firefox with a dedicated persistent profile."""
        options = FirefoxOptions()

        if self.headless:
            options.add_argument("-headless")

        options.add_argument("-profile")
        options.add_argument(self.firefox_profile_path)
        options.set_preference("dom.webdriver.enabled", False)
        options.set_preference("useAutomationExtension", False)
        options.set_preference("general.useragent.locale", "en-US")

        firefox_binary = getattr(self, "firefox_binary_path", "")
        if firefox_binary:
            options.binary_location = firefox_binary

        geckodriver_path = None
        try:
            from webdriver_manager.firefox import GeckoDriverManager
            geckodriver_path = GeckoDriverManager().install()
            logger.info("Using geckodriver: %s", geckodriver_path)
        except Exception as exc:
            logger.warning("webdriver-manager Firefox setup failed: %s", exc)

        errors = []
        if geckodriver_path:
            try:
                service = FirefoxService(executable_path=geckodriver_path)
                driver = webdriver.Firefox(service=service, options=options)
                logger.info("Firefox started successfully (webdriver-manager geckodriver)")
                return driver
            except Exception as exc:
                errors.append(f"webdriver-manager geckodriver: {exc}")
                logger.warning("Firefox failed with webdriver-manager geckodriver: %s", exc)

        try:
            service = FirefoxService()
            driver = webdriver.Firefox(service=service, options=options)
            logger.info("Firefox started successfully (system geckodriver)")
            return driver
        except Exception as exc:
            errors.append(f"system geckodriver: {exc}")
            logger.error("=" * 60)
            logger.error("Firefox launch failed!")
            logger.error("1. Install/update Mozilla Firefox.")
            logger.error("2. Install geckodriver or update Selenium/webdriver-manager.")
            logger.error("3. Close Firefox and delete/recreate the profile: %s", self.firefox_profile_path)
            for index, err in enumerate(errors):
                logger.error("  Attempt %d: %s", index + 1, err[:200])
            raise Exception("Could not start Firefox. See errors above.")

    def _create_chrome_driver(self):
        """Create Chrome with a dedicated persistent profile."""
        options = ChromeOptions()

        options.add_argument(f"--user-data-dir={self.chrome_profile_path}")
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_argument("--no-first-run")
        options.add_argument("--no-default-browser-check")
        options.add_argument("--disable-popup-blocking")
        options.add_argument("--start-maximized")
        options.add_argument("--disable-extensions")
        options.add_argument("--disable-gpu")
        options.add_argument("--lang=en-US")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-features=RendererCodeIntegrity")
        options.add_argument("--disable-software-rasterizer")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)

        if self.headless:
            options.add_argument("--headless=new")

        chromedriver_path = None
        try:
            from webdriver_manager.chrome import ChromeDriverManager
            chromedriver_path = ChromeDriverManager().install()
            logger.info("Using chromedriver: %s", chromedriver_path)
        except Exception as exc:
            logger.warning("webdriver-manager failed: %s", exc)

        errors = []
        if chromedriver_path:
            try:
                service = ChromeService(chromedriver_path)
                service.log_output = subprocess.DEVNULL
                driver = webdriver.Chrome(service=service, options=options)
                logger.info("Chrome started successfully (webdriver-manager driver)")
                return driver
            except Exception as exc:
                errors.append(f"webdriver-manager: {exc}")
                logger.warning("Chrome failed with webdriver-manager driver: %s", exc)

        try:
            driver = webdriver.Chrome(service=ChromeService(), options=options)
            logger.info("Chrome started successfully (system driver)")
            return driver
        except Exception as exc:
            errors.append(f"system driver: {exc}")
            logger.error("=" * 60)
            logger.error("Chrome launch failed!")
            logger.error("1. Close all Chrome windows/processes.")
            logger.error("2. Delete/recreate the profile: %s", self.chrome_profile_path)
            logger.error("3. Make sure Chrome and chromedriver are up to date.")
            for index, err in enumerate(errors):
                logger.error("  Attempt %d: %s", index + 1, err[:200])
            raise Exception("Could not start Chrome. See errors above.")

    def _create_driver(self):
        """Create the configured Selenium browser driver."""
        if self.browser_type == "chrome":
            driver = self._create_chrome_driver()
            try:
                driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
                    "source": """
                        Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
                        window.navigator.chrome = {runtime: {}};
                        Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
                        Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
                    """
                })
            except Exception:
                pass
            return driver

        return self._create_firefox_driver()

    def _take_screenshot(self, filename="whatsapp_debug.png"):
        """Take a screenshot and save it for debugging."""
        try:
            screenshot_path = os.path.join(
                os.path.dirname(self.config.get("logging", {}).get("log_file", ".")),
                filename
            )
            self.driver.save_screenshot(screenshot_path)
            logger.info(f"Screenshot saved: {screenshot_path}")
            return screenshot_path
        except Exception as e:
            logger.error(f"Could not take screenshot: {e}")
            return None

    def _find_element_by_selectors(self, selectors, timeout=5):
        """Try multiple CSS selectors to find an element. Returns first match or None."""
        for selector in selectors:
            try:
                element = WebDriverWait(self.driver, timeout).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, selector))
                )
                logger.debug(f"Found element with selector: {selector}")
                return element
            except TimeoutException:
                continue
        return None

    def _find_elements_by_selectors(self, selectors):
        """Try multiple CSS selectors to find elements. Returns first non-empty list."""
        for selector in selectors:
            try:
                elements = self.driver.find_elements(By.CSS_SELECTOR, selector)
                if elements:
                    return elements
            except Exception:
                continue
        return []

    def _click_element(self, element, scroll=True):
        """Click a WhatsApp UI element, falling back to JavaScript when an overlay intercepts it."""
        if scroll:
            try:
                self.driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", element)
                time.sleep(0.25)
            except (StaleElementReferenceException, WebDriverException):
                return False

        try:
            element.click()
            return True
        except ElementClickInterceptedException:
            try:
                self.driver.execute_script("arguments[0].click();", element)
                return True
            except (StaleElementReferenceException, WebDriverException):
                return False
        except (StaleElementReferenceException, WebDriverException):
            return False

    # ------------------------------------------------------------------
    # WhatsApp Web interaction
    # ------------------------------------------------------------------

    def start(self):
        """Start the monitor: open WhatsApp Web and wait for login."""
        logger.info("Starting WhatsApp Web monitor...")
        self.driver = self._create_driver()
        self.driver.get(self.WHATSAPP_WEB_URL)

        # Wait for page to start loading
        time.sleep(5)

        logger.info("WhatsApp Web loaded. Waiting for login...")
        self._wait_for_login()

        if self._logged_in:
            logger.info("Logged in successfully!")
            time.sleep(3)
            self._open_group_chat()
        else:
            logger.error("Failed to log in. Exiting.")
            self._take_screenshot("login_failed.png")
            self.shutdown()
            return False

        return True

    @staticmethod
    def _parse_memory_mb(raw_value):
        """Convert bytes or common human-readable units into MB for threshold checks."""
        if raw_value is None:
            return 0.0

        text = str(raw_value).strip()
        if not text:
            return 0.0

        text = text.replace(",", "")
        lower = text.lower()

        unit_map = {
            "kb": 1024.0,
            "mb": 1024.0 * 1024.0,
            "gb": 1024.0 * 1024.0 * 1024.0,
            "tb": 1024.0 * 1024.0 * 1024.0 * 1024.0,
        }

        for suffix, multiplier in unit_map.items():
            if lower.endswith(suffix):
                try:
                    return float(text[:-len(suffix)]) * multiplier / (1024.0 * 1024.0)
                except ValueError:
                    return 0.0

        try:
            value = float(text)
        except ValueError:
            return 0.0

        if value > 1024 * 1024:
            return value / (1024.0 * 1024.0)
        return value / 1024.0

    def _get_chrome_memory_mb(self):
        """Return the combined RSS/working set of Chrome-related processes in MB."""
        if os.name != "nt":
            return 0.0

        try:
            command = [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'chrome|chromium' } | Measure-Object -Property WorkingSetSize -Sum | Select-Object -ExpandProperty Sum)"
            ]
            result = subprocess.run(command, capture_output=True, text=True, timeout=20, check=False)
            if result.returncode != 0:
                logger.debug("Chrome memory probe failed: %s", result.stderr.strip())
                return 0.0
            return self._parse_memory_mb(result.stdout.strip())
        except Exception as exc:
            logger.debug("Chrome memory probe exception: %s", exc)
            return 0.0

    def _get_firefox_memory_mb(self):
        """Return the combined RSS/working set of Firefox-related processes in MB."""
        if os.name != "nt":
            return 0.0

        try:
            command = [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'firefox' } | Measure-Object -Property WorkingSetSize -Sum | Select-Object -ExpandProperty Sum)"
            ]
            result = subprocess.run(command, capture_output=True, text=True, timeout=20, check=False)
            if result.returncode != 0:
                logger.debug("Firefox memory probe failed: %s", result.stderr.strip())
                return 0.0
            return self._parse_memory_mb(result.stdout.strip())
        except Exception as exc:
            logger.debug("Firefox memory probe exception: %s", exc)
            return 0.0

    def _log_browser_memory(self):
        """Emit periodic memory logs while the monitor is running."""
        now = time.time()
        if self.browser_memory_log_interval_seconds <= 0:
            return
        if now - self._last_memory_log < self.browser_memory_log_interval_seconds:
            return

        self._last_memory_log = now
        if self.browser_type == "chrome":
            memory_mb = self._get_chrome_memory_mb()
        else:
            memory_mb = self._get_firefox_memory_mb()

        # Suppress noisy browser memory logging to keep monitor output clean.

    def _should_refresh_browser(self):
        """Refresh WhatsApp Web when browser memory or runtime reaches its configured limit."""
        if self.driver is None:
            return False

        if self.browser_refresh_memory_mb > 0:
            memory_mb = (
                self._get_chrome_memory_mb()
                if self.browser_type == "chrome"
                else self._get_firefox_memory_mb()
            )
            if (
                memory_mb > 0
                and memory_mb >= self.browser_refresh_memory_mb
                and not self._memory_refresh_triggered
            ):
                self._memory_refresh_triggered = True
                logger.warning(
                    "Browser memory usage reached %.1f MB (limit %.1f MB); refreshing WhatsApp Web.",
                    memory_mb,
                    self.browser_refresh_memory_mb,
                )
                return True
            if 0 < memory_mb < self.browser_refresh_memory_mb:
                self._memory_refresh_triggered = False

        if self.browser_refresh_interval_seconds > 0:
            elapsed = time.time() - self._last_browser_refresh
            if elapsed >= self.browser_refresh_interval_seconds:
                logger.warning(
                    "Browser has been open for %.0f seconds; refreshing WhatsApp Web to limit memory buildup.",
                    elapsed,
                )
                return True

        return False

    def _refresh_browser(self):
        """Refresh WhatsApp Web in the current browser and wait for its logged-in UI."""
        logger.info("Refreshing WhatsApp Web in the existing %s session...", self.browser_type.title())
        self._last_browser_refresh = time.time()
        self._logged_in = False
        try:
            self.driver.refresh()
            self._wait_for_login(timeout=60)
            if not self._logged_in:
                logger.error("WhatsApp Web did not return to its logged-in state after refresh.")
                return False
            logger.info("WhatsApp Web refreshed successfully; continuing to monitor configured groups.")
            return True
        except Exception:
            logger.error("WhatsApp Web refresh failed.", exc_info=True)
            return False

    def _restart_browser(self):
        """Close and reopen the browser session without losing the persistent login."""
        logger.info("Restarting WhatsApp %s browser session...", self.browser_type.title())
        self.shutdown()
        self._last_browser_refresh = time.time()
        self._logged_in = False
        if self.start():
            logger.info("%s browser restarted successfully.", self.browser_type.title())
            return True
        logger.error("%s browser restart failed.", self.browser_type.title())
        return False

    def _wait_for_login(self, timeout=300):
        """
        Wait for the user to scan the QR code and log in.
        Uses multiple selectors and a long timeout.
        Also supports manual confirmation (press Enter in console).
        """
        logger.info("Waiting for WhatsApp Web to load...")
        logger.info("If QR code appears, scan it with your phone:")
        logger.info("  WhatsApp -> Settings -> Linked Devices -> Link a Device")
        logger.info("")
        logger.info("If already logged in, this will be quick.")
        logger.info("You can also press Enter in this console once you see chats loaded.")
        logger.info("")

        start_time = time.time()
        check_interval = 2  # Check every 2 seconds

        while time.time() - start_time < timeout:
            # Check if already logged in (any login indicator found)
            for selector in self.LOGIN_INDICATORS:
                try:
                    elements = self.driver.find_elements(By.CSS_SELECTOR, selector)
                    if elements:
                        self._logged_in = True
                        logger.info(f"Login detected (found: {selector})")
                        return
                except Exception:
                    continue

            # Check if QR code is visible (not logged in yet)
            qr_found = False
            for selector in self.QR_INDICATORS:
                try:
                    elements = self.driver.find_elements(By.CSS_SELECTOR, selector)
                    if elements and elements[0].is_displayed():
                        qr_found = True
                        break
                except Exception:
                    continue

            if qr_found:
                elapsed = int(time.time() - start_time)
                if elapsed % 30 == 0 and elapsed > 0:
                    logger.info(f"QR code visible. Waiting for scan... ({elapsed}s elapsed)")
            else:
                # Neither logged in nor QR visible — page might still be loading
                elapsed = int(time.time() - start_time)
                if elapsed % 15 == 0 and elapsed > 0:
                    logger.info(f"Waiting for WhatsApp Web to fully load... ({elapsed}s elapsed)")

            time.sleep(check_interval)

        # Timeout reached
        logger.error(f"Login timed out after {timeout} seconds.")
        logger.error("Taking screenshot for debugging...")
        self._take_screenshot("login_timeout.png")
        logger.error("Check the screenshot to see what WhatsApp Web is showing.")
        logger.error("You can also try:")
        logger.error("1. Make sure Chrome is up to date")
        logger.error("2. Delete the chrome-profile folder and run again")
        logger.error("3. Check your internet connection")

    def _open_group_chat(self, group_name=None):
        """Open the specified group chat."""
        target_group = group_name or self.group_name
        if not target_group:
            logger.error("No WhatsApp group configured.")
            return False

        #logger.info(f"Opening group chat: {target_group}")

        # Wait for chat list to be present
        chat_list_found = False
        for selector in self.LOGIN_INDICATORS:
            try:
                WebDriverWait(self.driver, 10).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, selector))
                )
                chat_list_found = True
                break
            except TimeoutException:
                continue

        if not chat_list_found:
            logger.error("Chat list not found after login.")
            self._take_screenshot("no_chat_list.png")
            return False

        # Try to find the group by title in the chat list
        group_found = False
        attempts = 0
        max_attempts = 5

        while not group_found and attempts < max_attempts:
            attempts += 1
            entries = self._find_elements_by_selectors(self.CHAT_ENTRY_SELECTORS)
            #logger.info(f"Found {len(entries)} chat entries. Searching for '{target_group}'...")

            for entry in entries:
                try:
                    for title_sel in self.CHAT_TITLE_SELECTORS:
                        try:
                            title_elem = entry.find_element(By.CSS_SELECTOR, title_sel)
                            title = title_elem.get_attribute("title")
                            if title and title.strip().casefold() == target_group.strip().casefold():
                                if self._click_element(entry):
                                    group_found = True
                                #logger.info(f"Found and opened group: {title}")
                                break
                        except (NoSuchElementException, StaleElementReferenceException):
                            continue
                    if group_found:
                        break
                except (NoSuchElementException, StaleElementReferenceException):
                    continue

            # If no exact title exists in the loaded entries, allow a safe partial match.
            if not group_found:
                for entry in entries:
                    try:
                        for title_sel in self.CHAT_TITLE_SELECTORS:
                            try:
                                title_elem = entry.find_element(By.CSS_SELECTOR, title_sel)
                                title = title_elem.get_attribute("title")
                                if title and target_group.lower() in title.lower():
                                    if self._click_element(entry):
                                        group_found = True
                                    break
                            except (NoSuchElementException, StaleElementReferenceException):
                                continue
                        if group_found:
                            break
                    except (NoSuchElementException, StaleElementReferenceException):
                        continue

            if not group_found:
                # Try using the search box without noisy console output.
                try:
                    search_box = self._find_element_by_selectors(self.SEARCH_BOX_SELECTORS, timeout=5)
                    if search_box:
                        if not self._click_element(search_box, scroll=False):
                            raise ElementClickInterceptedException("WhatsApp search box could not be clicked")
                        time.sleep(1)
                        # Clear any existing text
                        self.driver.execute_script("""
                            var el = arguments[0];
                            el.innerHTML = '';
                            el.dispatchEvent(new Event('input', {bubbles: true}));
                        """, search_box)
                        # Type group name character by character
                        for char in target_group:
                            search_box.send_keys(char)
                            time.sleep(0.05)
                        time.sleep(3)

                        # Look for group in search results
                        entries = self._find_elements_by_selectors(self.CHAT_ENTRY_SELECTORS)
                        for entry in entries:
                            try:
                                for title_sel in self.CHAT_TITLE_SELECTORS:
                                    try:
                                        title_elem = entry.find_element(By.CSS_SELECTOR, title_sel)
                                        title = title_elem.get_attribute("title")
                                        if title and title.strip().casefold() == target_group.strip().casefold():
                                            if self._click_element(entry):
                                                group_found = True
                                            break
                                    except (NoSuchElementException, StaleElementReferenceException):
                                        continue
                                if group_found:
                                    break
                            except (NoSuchElementException, StaleElementReferenceException):
                                continue

                        # Clear search (press Escape)
                        from selenium.webdriver.common.keys import Keys
                        search_box.send_keys(Keys.ESCAPE)
                        time.sleep(1)
                except Exception as e:
                    logger.warning(f"Search attempt failed: {e}")

            time.sleep(1)

        if not group_found:
            logger.error(f"Could not find group: {target_group}")
            logger.error("Make sure the group name in config.json matches exactly.")
            self._take_screenshot("group_not_found.png")
            return False

        # WhatsApp swaps conversation DOM asynchronously and header markup is unstable.
        # Once the exact matching chat entry is clicked, wait for the conversation
        # surface to settle instead of guessing the title from unrelated header text.
        try:
            WebDriverWait(self.driver, 8).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, "#main"))
            )
        except TimeoutException:
            logger.warning("Chat '%s' was clicked, but WhatsApp's conversation pane did not appear.", target_group)
            return False

        time.sleep(2)
        self._active_group_name = target_group
        return True

    def _get_active_chat_title(self, expected_group=""):
        """Read the title from the currently open conversation header."""
        try:
            title = self.driver.execute_script("""
                const expected = arguments.length ? String(arguments[0] || '').trim() : '';

                // WhatsApp marks the currently selected chat in the chat list.
                // This is more reliable than the conversation header when WhatsApp
                // exposes group metadata or utility buttons inside that header.
                const selectedSelectors = [
                    '[data-testid="cell-frame-container"][aria-selected="true"]',
                    '[role="listitem"][aria-selected="true"]',
                    '[role="row"][aria-selected="true"]',
                    '[data-testid="cell-frame-container"][data-active="true"]'
                ];
                for (const selector of selectedSelectors) {
                    const selected = document.querySelector(selector);
                    if (!selected) continue;
                    const titled = selected.querySelector('[title]');
                    if (titled) {
                        const value = String(titled.getAttribute('title') || '').trim();
                        if (value) return value;
                    }
                    const named = selected.querySelector('span[dir="auto"][title]');
                    if (named) {
                        const value = String(named.getAttribute('title') || named.textContent || '').trim();
                        if (value) return value;
                    }
                }

                const generic = new Set([
                    'group info', 'chat info', 'contact info', 'search', 'menu',
                    'video call', 'voice call', 'add', 'more', 'you', 'announcements'
                ]);
                const header = document.querySelector('[data-testid="conversation-header"]')
                    || document.querySelector('#main header');
                if (!header) {
                    return "";
                }

                const candidates = [];
                const addCandidate = (value) => {
                    const text = String(value || '').trim();
                    if (text && !generic.has(text.toLowerCase()) && !candidates.includes(text)) {
                        candidates.push(text);
                    }
                };

                header.querySelectorAll('[title]').forEach((element) => {
                    addCandidate(element.getAttribute('title'));
                });
                header.querySelectorAll('span[dir="auto"][title]').forEach((element) => {
                    addCandidate(element.getAttribute('title'));
                    addCandidate(element.textContent);
                });

                if (expected) {
                    const exact = candidates.find((value) =>
                        value.toLowerCase() === expected.toLowerCase()
                    );
                    if (exact) {
                        return exact;
                    }
                    const partial = candidates.find((value) =>
                        value.toLowerCase().includes(expected.toLowerCase())
                        || expected.toLowerCase().includes(value.toLowerCase())
                    );
                    if (partial) {
                        return partial;
                    }
                }

                return candidates[0] || "";
            """, expected_group)
            return str(title).strip() if title else ""
        except WebDriverException:
            return ""

    def _extract_messages(self, expected_group: str = ""):
        """
        Extract loaded messages from the active group chat.
        Returns list of dicts: {"text": str, "sender": str, "timestamp": str}
        """
        messages = []

        if expected_group:
            active_group = getattr(self, "_active_group_name", "")
            if active_group and active_group.strip().casefold() != expected_group.strip().casefold():
                logger.debug(
                    "Skipping message extraction: expected '%s', internal active chat is '%s'",
                    expected_group,
                    active_group,
                )
                return messages

        # WhatsApp Web virtualizes/updates the conversation DOM. Move to the newest
        # part of the chat before reading so bursts are not left above the viewport.
        try:
            self.driver.execute_script("""
                const pane = document.querySelector('[data-testid="conversation-panel-messages"]')
                    || document.querySelector('#main [data-testid="conversation-panel-messages"]');
                if (pane) {
                    pane.scrollTop = pane.scrollHeight;
                } else {
                    const main = document.querySelector('#main');
                    if (main) {
                        const candidates = main.querySelectorAll('div');
                        for (const candidate of candidates) {
                            if (candidate.scrollHeight > candidate.clientHeight + 100) {
                                candidate.scrollTop = candidate.scrollHeight;
                                break;
                            }
                        }
                    }
                }
            """)
            time.sleep(0.15)
        except WebDriverException:
            pass

        message_elements = self._find_elements_by_selectors(self.MESSAGE_SELECTORS)

        for elem in message_elements:
            try:
                # Get message text
                text = ""
                for text_sel in self.MESSAGE_TEXT_SELECTORS:
                    try:
                        text_elems = elem.find_elements(By.CSS_SELECTOR, text_sel)
                        collected = []
                        for te in text_elems:
                            t = te.text.strip()
                            if t and t not in collected:
                                collected.append(t)
                        if collected:
                            text = " ".join(collected)
                            break
                    except (NoSuchElementException, StaleElementReferenceException):
                        continue

                if not text:
                    text = elem.text.strip()

                if not text or len(text) < 3:
                    continue

                # Try to get sender
                sender = ""
                try:
                    parent = elem.find_element(By.XPATH, "..")
                    sender_elems = parent.find_elements(By.CSS_SELECTOR, 'span[dir="auto"]')
                    if sender_elems:
                        sender = sender_elems[0].text.strip()
                except (NoSuchElementException, StaleElementReferenceException):
                    pass

                message_id = elem.get_attribute("data-id") or elem.get_attribute("id") or ""
                if not message_id:
                    message_id = elem.get_attribute("data-pre-plain-text") or ""
                if not message_id:
                    try:
                        message_id = elem.find_element(
                            By.CSS_SELECTOR,
                            '[data-pre-plain-text], [data-id]',
                        ).get_attribute("data-pre-plain-text") or ""
                    except (NoSuchElementException, StaleElementReferenceException):
                        pass

                messages.append({
                    "text": text,
                    "sender": sender,
                    "timestamp": datetime.now().isoformat(),
                    "message_id": message_id,
                })

            except StaleElementReferenceException:
                continue
            except Exception as e:
                logger.debug(f"Error extracting message: {e}")
                continue

        return messages

    def _message_hash(self, msg: dict, group_name: str = "") -> str:
        """Create a stable hash for deduplication using message ID or group/sender/text."""
        if msg.get("message_id"):
            content = msg["message_id"]
        else:
            content = f"{group_name}:{msg.get('sender', '')}:{msg.get('text', '')}"
        return hashlib.md5(content.encode("utf-8")).hexdigest()

    def _get_group_names(self):
        with self._group_lock:
            return list(self.group_names)

    def _is_group_active(self, group_name):
        with self._group_lock:
            return any(name.casefold() == group_name.casefold() for name in self.group_names)

    def _save_group_names(self, group_names):
        if not self.config_path:
            raise RuntimeError("The monitor config path is not set.")

        with open(self.config_path, "r", encoding="utf-8-sig") as config_file:
            config = json.load(config_file)
        whatsapp_config = config.get("whatsapp")
        if not isinstance(whatsapp_config, dict):
            raise ValueError("The config file must contain a 'whatsapp' object.")

        whatsapp_config["group_names"] = list(group_names)
        whatsapp_config["group_name"] = group_names[0] if group_names else ""

        temporary_path = None
        try:
            config_directory = os.path.dirname(os.path.abspath(self.config_path))
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=config_directory,
                prefix=".config-",
                suffix=".tmp",
                delete=False,
            ) as temporary_file:
                temporary_path = temporary_file.name
                json.dump(config, temporary_file, ensure_ascii=False, indent=2)
                temporary_file.write("\n")
            os.replace(temporary_path, self.config_path)
        finally:
            if temporary_path and os.path.exists(temporary_path):
                os.remove(temporary_path)

    def _update_group_names(self, group_names):
        normalized_names = [str(name).strip() for name in group_names if str(name).strip()]
        normalized_keys = [name.casefold() for name in normalized_names]
        if len(normalized_keys) != len(set(normalized_keys)):
            raise ValueError("Group names must be unique, ignoring letter case.")

        with self._group_lock:
            previous_names = list(self.group_names)
            self._save_group_names(normalized_names)
            self.group_names = normalized_names
            self.group_name = normalized_names[0] if normalized_names else ""

            normalized_key_set = set(normalized_keys)
            removed_keys = {
                name.casefold()
                for name in previous_names
                if name.casefold() not in normalized_key_set
            }
            for baseline_key in list(self._startup_baseline_hashes):
                if baseline_key.startswith("group:") and baseline_key[6:].casefold() in removed_keys:
                    del self._startup_baseline_hashes[baseline_key]

    def _handle_group_command(self, command_line):
        command, _, argument = command_line.strip().partition(" ")
        command = command.casefold()
        group_name = argument.strip()

        if command in ("groups", "list"):
            group_names = self._get_group_names()
            logger.info("Currently monitoring groups: %s", ", ".join(group_names) if group_names else "none")
        elif command == "help":
            logger.info("Group commands: add <name>, remove <name>, groups, help")
        elif command == "add":
            if not group_name:
                logger.warning("Usage: add <WhatsApp group name>")
                return
            group_names = self._get_group_names()
            if any(name.casefold() == group_name.casefold() for name in group_names):
                logger.info("Group '%s' is already monitored.", group_name)
                return
            try:
                self._update_group_names(group_names + [group_name])
            except Exception:
                logger.error("Could not save the updated group list; no runtime changes were applied.", exc_info=True)
                return
            logger.info("Added group '%s'. It will be scanned on the next polling cycle.", group_name)
        elif command == "remove":
            if not group_name:
                logger.warning("Usage: remove <WhatsApp group name>")
                return
            group_names = self._get_group_names()
            remaining_names = [
                name for name in group_names if name.casefold() != group_name.casefold()
            ]
            if len(remaining_names) == len(group_names):
                logger.warning("Group '%s' is not currently monitored.", group_name)
                return
            try:
                self._update_group_names(remaining_names)
            except Exception:
                logger.error("Could not save the updated group list; no runtime changes were applied.", exc_info=True)
                return
            logger.info("Removed group '%s'.", group_name)
        elif command_line.strip():
            logger.warning("Unknown group command. Type 'help' to see available commands.")

    def _group_command_loop(self):
        logger.info("Live group commands: add <name>, remove <name>, groups, help")
        while True:
            try:
                command_line = input("groups> ")
            except EOFError:
                logger.info("Console input closed; live group commands are disabled.")
                return
            except OSError:
                logger.error("Could not read live group commands from the console.", exc_info=True)
                return
            self._handle_group_command(command_line)

    # ------------------------------------------------------------------
    # Main monitoring loop
    # ------------------------------------------------------------------

    def monitor_loop(self):
        """Main loop: poll for new messages in each configured group, parse, and write signals."""
        logger.info("Starting message monitoring loop...")
        logger.info(f"Polling every {self.poll_interval} seconds")
        logger.info(f"Signal file: {self.signal_output_path}")
        group_names = self._get_group_names()
        logger.info(f"Monitoring groups: {', '.join(group_names) if group_names else 'NONE'}")

        if self.clear_signal_queue_on_startup:
            logger.info("Clearing stale queued signal file before startup baseline is loaded.")
            self.writer.clear()
        else:
            logger.info("Startup queue clearing disabled by config; keeping existing queued signals.")

        # Ignore all existing visible chat history. Only messages that arrive after startup
        # are considered. Messages already on screen when the monitor opens the group are
        # treated as a startup baseline and never reprocessed.
        self._seen_message_hashes = set()
        self._startup_baseline_hashes = {}

        command_thread = threading.Thread(
            target=self._group_command_loop,
            name="group-command-input",
            daemon=True,
        )
        command_thread.start()
        if not group_names:
            logger.warning("No groups configured. Use 'add <group name>' in the console to start monitoring one.")

        while True:
            try:
                self._log_browser_memory()
                if self._should_refresh_browser():
                    if not self._refresh_browser():
                        logger.warning("Falling back to a full browser restart after the WhatsApp Web refresh failed.")
                        self._restart_browser()
                    continue

                group_names = self._get_group_names()
                if not group_names:
                    time.sleep(self.poll_interval)
                    continue

                for group_name in group_names:
                    if not self._is_group_active(group_name):
                        continue
                    if not self._open_group_chat(group_name):
                        logger.warning(f"Skipping group {group_name} because it could not be opened.")
                        continue
                    if not self._is_group_active(group_name):
                        continue

                    baseline_key = f"group:{group_name}"
                    with self._group_lock:
                        baseline_loaded = baseline_key in self._startup_baseline_hashes
                    if not baseline_loaded:
                        baseline_hashes = {
                            self._message_hash(msg, group_name) for msg in self._extract_messages(group_name)
                        }
                        with self._group_lock:
                            if group_name.casefold() in {
                                name.casefold() for name in self.group_names
                            }:
                                self._startup_baseline_hashes[baseline_key] = baseline_hashes
                                baseline_loaded = True
                        if baseline_loaded:
                            logger.info(f"Startup baseline loaded for group '{group_name}': {len(baseline_hashes)} historical messages ignored.")

                    messages = self._extract_messages(group_name)
                    if not self._is_group_active(group_name):
                        continue
                    with self._group_lock:
                        startup_baseline_hashes = set(
                            self._startup_baseline_hashes.get(baseline_key, set())
                        )

                    new_messages = []
                    for msg in messages:
                        h = self._message_hash(msg, group_name)
                        if h in startup_baseline_hashes:
                            continue
                        if h not in self._seen_message_hashes:
                            self._seen_message_hashes.add(h)
                            new_messages.append(msg)
                        else:
                            logger.debug(f"Skipping duplicate message from {msg.get('sender','unknown')} in group '{group_name}': {msg.get('text','')[:80]}")

                    if new_messages:
                        logger.info(f"Found {len(new_messages)} new message(s) in group '{group_name}'")

                        for msg in new_messages:
                            logger.info(f"New message from {msg['sender'] or 'unknown'} in {group_name}: {msg['text'][:100]}")
                            logger.info(f"Parsing with {self.parser_source} parser")

                            if self.parser is None:
                                logger.info("No parser configured, skipping message parsing.")
                                continue

                            try:
                                signal = self.parser.parse(msg["text"], msg.get("sender", ""))
                            except Exception as exc:
                                logger.error("Parser failed to parse message.", exc_info=True)
                                if self.parser_source == "AI":
                                    logger.error("AI parser failure detected. Check API connectivity, key, model, or base URL settings.")
                                continue

                            if signal is None and self.parser_source == "AI":
                                logger.warning("AI parser returned no signal for this message. This may indicate a low-confidence result or an issue with the AI/parser configuration.")

                            if signal:
                                logger.info(f"Signal detected: {signal.side} {signal.symbol} "
                                           f"Entry: {signal.entry_min}-{signal.entry_max} "
                                           f"SL: {signal.stop_loss} ({signal.sl_type}) "
                                           f"TPs: {signal.take_profits} ({signal.tp_type})")
                                trade_event_logger.info(
                                    "signal_detected signal_id=%s side=%s symbol=%s entry=%s-%s sl=%s tp=%s raw=%s",
                                    getattr(signal, "signal_id", ""),
                                    signal.side,
                                    signal.symbol,
                                    signal.entry_min,
                                    signal.entry_max,
                                    signal.stop_loss,
                                    signal.take_profits,
                                    msg.get("text", "")[:200],
                                )

                                written = self.writer.write_signal(signal)
                                if written:
                                    logger.info(f"Signal written to file: {signal.signal_id}")
                                    trade_event_logger.info(
                                        "signal_written signal_id=%s side=%s symbol=%s file=%s",
                                        signal.signal_id,
                                        signal.side,
                                        signal.symbol,
                                        getattr(self.writer, "output_path", "signals.txt"),
                                    )
                                else:
                                    logger.debug(f"Signal not written (duplicate or error): {signal.signal_id}")
                                    trade_event_logger.warning(
                                        "signal_skipped signal_id=%s reason=duplicate_or_error",
                                        getattr(signal, "signal_id", ""),
                                    )
                            else:
                                logger.debug(f"Not a signal: {msg['text'][:80]}")

                    time.sleep(self.poll_interval)

            except KeyboardInterrupt:
                logger.info("Monitoring stopped by user (Ctrl+C)")
                break
            except ElementClickInterceptedException as e:
                logger.warning("WhatsApp UI temporarily obscured a click; retrying: %s", e)
                time.sleep(2)
            except StaleElementReferenceException:
                logger.debug("WhatsApp refreshed an element while polling; retrying.")
                time.sleep(1)
            except WebDriverException as e:
                logger.error(f"Browser error: {e}")
                logger.info("Attempting to reconnect in 10 seconds...")
                time.sleep(10)
                try:
                    self.driver.get(self.WHATSAPP_WEB_URL)
                    time.sleep(10)
                    if self.group_names:
                        self._open_group_chat(self.group_names[0])
                except Exception:
                    logger.error("Reconnection failed. Restarting monitor...")
                    self._take_screenshot("reconnect_failed.png")
                    break
            except Exception as e:
                logger.error(f"Unexpected error in monitor loop: {e}", exc_info=True)
                time.sleep(5)

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------

    def shutdown(self):
        """Clean up and close the browser."""
        if self.driver:
            try:
                self.driver.quit()
            except Exception:
                pass
            self.driver = None
        logger.info("Monitor shut down.")


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def load_config(config_path="config.json", extra_config_paths=None) -> dict:
    """Load config.json, then overlay additional local secret files. This allows a public repo to keep the main config template checked in while storing real secrets locally."""
    merged = {}
    paths = [config_path]
    if extra_config_paths:
        paths.extend(extra_config_paths)

    for path in paths:
        if not path or not os.path.exists(path):
            continue
        with open(path, "r", encoding="utf-8") as f:
            merged = _deep_merge(merged, json.load(f))

    return merged


def main():
    config_path = sys.argv[1] if len(sys.argv) > 1 else "config.json"
    local_config_path = os.path.join(os.path.dirname(os.path.abspath(config_path)), "config.local.json") if os.path.dirname(os.path.abspath(config_path)) else "config.local.json"

    if not os.path.exists(config_path):
        print(f"Config file not found: {config_path}")
        print("Copy config.example.json to config.json and edit it.")
        sys.exit(1)

    extra_local_paths = [local_config_path] if os.path.exists(local_config_path) else []
    config = load_config(config_path, extra_local_paths)
    setup_logging(config)

    if not config.get("whatsapp", {}).get("enabled", False):
        if config.get("wechat", {}).get("enabled", False):
            logger.info("WhatsApp monitoring is disabled; starting the WeChat monitor.")
            from wechat_monitor import main as wechat_main
            wechat_main()
        else:
            logger.info("WhatsApp and WeChat monitoring are both disabled.")
        return

    monitor = WhatsAppMonitor(config)
    monitor.config_path = os.path.abspath(config_path)

    try:
        if monitor.start():
            monitor.monitor_loop()
        else:
            logger.error("Failed to start monitor.")
    except KeyboardInterrupt:
        logger.info("Shutting down...")
    finally:
        monitor.shutdown()


if __name__ == "__main__":
    main()
