# Android release: v1.147; manual read-only history diagnostics; paper trading only.
import os
import sys
import traceback
import json
import re
import math
import ssl
import threading
import time
import queue

# Capture failures that happen BEFORE Kivy creates the App instance. In
# particular, import-time exceptions previously bypassed build()/on_start()
# diagnostics and looked like an unexplained Android splash-screen exit.
_BOOTSTRAP_LOG_HANDLES = []
def _install_early_crash_diagnostics():
    candidates = []
    for key in ("ANDROID_PRIVATE", "ANDROID_ARGUMENT"):
        value = os.environ.get(key)
        if value:
            candidates.append(value)
    candidates.extend([
        "/data/user/0/org.tabdeal.futuresanalyzer/files/app",
        "/data/data/org.tabdeal.futuresanalyzer/files/app",
    ])
    for directory in candidates:
        try:
            os.makedirs(directory, exist_ok=True)
            path = os.path.join(directory, "startup-crash.log")
            handle = open(path, "a", encoding="utf-8", buffering=1)
            handle.write("\\n--- startup diagnostic session ---\\n")
            import faulthandler
            faulthandler.enable(file=handle, all_threads=True)
            _BOOTSTRAP_LOG_HANDLES.append(handle)
            break
        except Exception:
            continue

    def _write_early_error(kind, value, tb):
        rendered = "".join(traceback.format_exception(kind, value, tb))
        for handle in list(_BOOTSTRAP_LOG_HANDLES):
            try:
                handle.write("\\nUNHANDLED PYTHON EXCEPTION\\n" + rendered + "\\n")
                handle.flush()
            except Exception:
                pass
        try:
            sys.__excepthook__(kind, value, tb)
        except Exception:
            pass

    sys.excepthook = _write_early_error
    if hasattr(threading, "excepthook"):
        def _write_thread_error(args):
            _write_early_error(args.exc_type, args.exc_value, args.exc_traceback)
        threading.excepthook = _write_thread_error

_install_early_crash_diagnostics()

# Install crash hooks before importing third-party packages: import-time native
# failures in requests/certifi must be captured in startup-crash.log as well.
import requests
import certifi

# After the Android Python runtime is available, mirror early diagnostics to
# app-specific external storage so the owner can retrieve the log with a phone
# file manager (Android/data/<package>/files/startup-crash.log), without ADB.
try:
    from jnius import autoclass as _early_autoclass
    _python_activity = _early_autoclass("org.kivy.android.PythonActivity")
    _activity = _python_activity.mActivity
    _external_dir = _activity.getExternalFilesDir(None)
    if _external_dir is not None:
        _external_log_path = str(_external_dir.getAbsolutePath()) + "/startup-crash.log"
        _external_log = open(_external_log_path, "a", encoding="utf-8", buffering=1)
        _external_log.write("\\n--- external startup diagnostic session ---\\n")
        _BOOTSTRAP_LOG_HANDLES.append(_external_log)
        try:
            import faulthandler as _early_faulthandler
            _early_faulthandler.enable(file=_external_log, all_threads=True)
        except Exception:
            pass
except Exception as _external_log_error:
    for _handle in list(_BOOTSTRAP_LOG_HANDLES):
        try:
            _handle.write("\\nEXTERNAL LOG SETUP FAILED: " + repr(_external_log_error) + "\\n")
            _handle.flush()
        except Exception:
            pass

from android_tls import (mount_tabdeal_tls_compat,
                         tabdeal_websocket_ssl_options_with_diagnostics)

# v1.114 CI/release gate: diagnostics and package metadata are version-aligned.
APP_VERSION = "1.166"  # Field-level diagnostics for local/server candle comparison
# v1.107: arm direct no-proxy retry from low-level connect exceptions; callbacks are not invoked by WebSocket.connect().
# v1.95: separate transport heartbeat from market-data silence; preserve safe candle warm-up gates.
# v1.90: both market monitoring modes require explicit manual activation.
# Trigger the full Android regression/build validation for the corrected v1.70 source.
# Worker wrapper also finalizes every ordinary return, including early exits.
# Release candidate: durable candle recovery and paper-only engine validation.
# Validation rerun after aligning diagnostic version.
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VENDOR_DIR = os.path.join(BASE_DIR, "vendor")
if os.path.isdir(VENDOR_DIR) and VENDOR_DIR not in sys.path:
    sys.path.insert(0, VENDOR_DIR)

try:
    import arabic_reshaper
    from bidi.algorithm import get_display
except Exception:
    arabic_reshaper = None
    get_display = None

from kivy.app import App
from kivy.clock import Clock
from kivy.metrics import dp, sp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.gridlayout import GridLayout
from kivy.uix.label import Label
from kivy.uix.popup import Popup
from kivy.uix.scrollview import ScrollView
from kivy.uix.textinput import TextInput
from kivy.uix.widget import Widget
from kivy.graphics import Color, Line
from kivy.uix.spinner import Spinner, SpinnerOption
from kivy.core.window import Window
from kivy.core.clipboard import Clipboard
from kivy.core.text import LabelBase
from kivy.resources import resource_add_path
# Compare market identifiers by normalized BASEUSDT pair, while retaining
# the exact exchange-native spelling for REST requests and UI display.
from market_symbols import (select_market_symbol, list_market_symbols,
                            normalize_market_symbol)
from orderbook_poller import fetch_order_book_snapshot
from risk_analysis import (analyze_klines, analyze_live_one_minute,
                            calculate_position_risk, recommend_leverage)
from market_format import format_market_value
from market_candles import TradeCandleBuilder
from candle_history import (load_candle_cache, save_candle_cache,
                            validate_closed_candles, archive_candle_cache)
from worker_shadow_monitor import WorkerShadowMonitor
from server_candle_feed import ServerCandleFeed
from candle_archive import (record_closed_candles, count_closed_candles,
                            load_latest_contiguous_candles)
from paper_risk_diagnostics import build_paper_risk_diagnostic_lines
from paper_trader import (PaperTradingEngine, diagnose_signal,
                          prepare_live_market_snapshot, paper_scan_due,
                          reconcile_paper_market_tick, PAPER_SCAN_INTERVAL_SECONDS,
                          summarize_closed_trades)
from trade_stream_probe import (
    BROADCAST_URL, parse_trade_message, is_trade_timestamp_fresh,
)
from market_data_worker import ReadOnlyMarketDataWorker, _safe_close_websocket
from openai_assistant import analyze_with_openai
from ai_diagnostics import (build_ai_diagnostic_context,
                             build_engine_health_report_lines,
                             build_orderbook_health_report_lines,
                             build_worker_status_line)
from trade_stream_watchdog import reconnect_backoff_seconds
from app_runtime_guard import AppRuntimeGuard
from trade_coordinator_session import TradeCoordinatorSession
from paper_runner_gate import ensure_paper_runner_ready, PaperRunnerGateError
from tabdeal_account import read_futures_account
from secure_credentials import CredentialStore
from multi_market_scan import scan_market_universe
from multi_symbol_stream import (
    select_broadcast_symbols, include_required_symbol,
    subscribe_broadcast_symbols,
)
from multi_symbol_paper_coordinator import MultiSymbolPaperCoordinator
from paper_gap_policy import (
    MAX_CONTINUOUS_RECONNECT_SECONDS,
    position_recovery_requires_flatten, effective_position_risk_gap,
    paper_data_gap_history_ready,
    paper_halt_requires_worker_stop, paper_halt_should_preserve_existing_lock,
)
from market_monitor_intent import (
    save_market_monitor_intent, load_market_monitor_intent,
    clear_market_monitor_intent,
)

# Resolve the bundled font from both the app directory and Kivy resources.
# Resolve bundled Arabic/Persian font robustly. Prefer Noto Sans Arabic, which
# covers Persian letters and Latin digits in one face; also check Android's
# system Noto font locations as a last-resort fallback.
FONT_CANDIDATES = [
    # Preserve the proven v1.15 rendering path: use the unified Noto Sans
    # Arabic + Latin face first, with Naskh only as a fallback.
    os.path.join(BASE_DIR, "NotoSansArabic-Regular.ttf"),
    os.path.join(BASE_DIR, "assets", "NotoSansArabic-Regular.ttf"),
    os.path.join(BASE_DIR, "NotoNaskhArabic-Regular.ttf"),
    os.path.join(BASE_DIR, "assets", "NotoNaskhArabic-Regular.ttf"),
    "/system/fonts/NotoSansArabic-Regular.ttf",
    "/system/fonts/NotoNaskhArabicUI-Regular.ttf",
    "/system/fonts/NotoNaskhArabic-Regular.ttf",
]
FONT_PATH = next((p for p in FONT_CANDIDATES if os.path.isfile(p)), None)
FONT_LOAD_ERROR = None
if FONT_PATH:
    try:
        resource_add_path(os.path.dirname(FONT_PATH))
        LabelBase.register(
            name="PersianNoto",
            fn_regular=FONT_PATH,
            fn_bold=FONT_PATH,
            fn_italic=FONT_PATH,
            fn_bolditalic=FONT_PATH,
        )
        # Kivy widgets such as Popup titles, Spinner dropdown rows and some
        # Buttons use the built-in "Roboto" default unless font_name is set.
        # Register the bundled Arabic-capable Noto face under that default
        # name too, so Persian glyphs never fall back to tofu squares.
        LabelBase.register(
            name="Roboto",
            fn_regular=FONT_PATH,
            fn_bold=FONT_PATH,
            fn_italic=FONT_PATH,
            fn_bolditalic=FONT_PATH,
        )
        FONT_NAME = "PersianNoto"
    except Exception as exc:
        FONT_LOAD_ERROR = "{}: {}".format(type(exc).__name__, str(exc))
        FONT_NAME = "Roboto"
else:
    FONT_LOAD_ERROR = "No bundled or Android system Noto Arabic font was found."
    FONT_NAME = "Roboto"

# Use a separate Noto Sans Latin face for ASCII-only content (tickers,
# English diagnostics, prices and numeric inputs). Persian/mixed RTL text keeps
# the Arabic-capable face to avoid glyph fallback inconsistencies on Android.
LATIN_FONT_CANDIDATES = [
    os.path.join(BASE_DIR, "NotoSans-Regular.ttf"),
    os.path.join(BASE_DIR, "assets", "NotoSans-Regular.ttf"),
    "/system/fonts/Roboto-Regular.ttf",
]
LATIN_FONT_PATH = next((p for p in LATIN_FONT_CANDIDATES if os.path.isfile(p)), None)
if LATIN_FONT_PATH:
    try:
        resource_add_path(os.path.dirname(LATIN_FONT_PATH))
        LabelBase.register(
            name="LatinNoto",
            fn_regular=LATIN_FONT_PATH,
            fn_bold=LATIN_FONT_PATH,
            fn_italic=LATIN_FONT_PATH,
            fn_bolditalic=LATIN_FONT_PATH,
        )
        NUMERIC_FONT_NAME = "LatinNoto"
    except Exception:
        NUMERIC_FONT_NAME = "Roboto"
else:
    NUMERIC_FONT_NAME = "Roboto"


# Keep Latin-only labels on the bundled Noto Sans Latin face. Forcing every
# widget onto the Arabic face caused tofu/square glyphs in English diagnostics,
# tickers and numeric controls on some Android/Kivy builds. Mixed Persian text
# continues to use FONT_NAME through font_for_text().


def font_for_text(text):
    """Choose a font with glyph coverage for the text's script."""
    value = str(text)
    if any("\u0600" <= ch <= "\u06ff" or "\u0750" <= ch <= "\u077f"
           or "\u08a0" <= ch <= "\u08ff" for ch in value):
        return FONT_NAME
    return NUMERIC_FONT_NAME

class LatinSpinnerOption(SpinnerOption):
    """Render every market-symbol dropdown row with the bundled Latin font."""
    def __init__(self, **kwargs):
        kwargs.setdefault("font_name", NUMERIC_FONT_NAME)
        kwargs.setdefault("font_size", sp(16))
        kwargs.setdefault("color", (1, 1, 1, 1))
        super().__init__(**kwargs)


TABDEAL_WEBSITE = "https://tabdeal.org/"
FUTURES_API = "https://api1.tabdeal.org/r/fapi/v1"


def normalize_digits(value):
    """Convert Persian and Arabic-Indic digits to ASCII before numeric parsing."""
    return str(value).translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))


def contains_arabic(text):
    """Return whether text contains Arabic-script code points."""
    return any(
        0x0600 <= ord(char) <= 0x06FF
        or 0x0750 <= ord(char) <= 0x077F
        or 0x08A0 <= ord(char) <= 0x08FF
        for char in str(text)
    )


def fa_plain(text):
    """Shape Persian text for widgets that do not support Kivy markup."""
    value = str(text)
    if not contains_arabic(value):
        return value
    try:
        if arabic_reshaper is not None and get_display is not None:
            return get_display(arabic_reshaper.reshape(value), base_dir="R")
    except Exception:
        pass
    return value

def assistant_rtl_text(text):
    """Resolve Persian shaping and bidi order once before a neutral-direction Kivy widget."""
    value = str(text)
    if not contains_arabic(value):
        return value
    try:
        if arabic_reshaper is not None and get_display is not None:
            # get_display returns presentation-form glyphs in visual order.
            # Assistant widgets must then use base_direction='ltr' so Kivy
            # does not apply a second RTL reorder to the already-resolved text.
            return get_display(arabic_reshaper.reshape(value), base_dir="R")
    except Exception:
        pass
    return value


def fa(text):
    """Shape Persian text and mark Latin runs to use the Latin-capable font."""
    value = str(text)
    if not contains_arabic(value):
        return value
    try:
        if arabic_reshaper is not None and get_display is not None:
            value = get_display(arabic_reshaper.reshape(value), base_dir="R")
            # Kivy Label markup lets a mixed RTL/LTR sentence use the correct
            # font for each run instead of asking the Arabic font for Latin glyphs.
            value = re.sub(
                r"[\x20-\x7e]+",
                lambda match: "[font=LatinNoto]{}[/font]".format(
                    match.group(0).replace("&", "&amp;").replace("[", "&bl;").replace("]", "&br;")
                ),
                value,
            )
    except Exception:
        pass
    return value


def rtl_runtime_status():
    """Return a compact runtime check for the actual Persian shaping pipeline."""
    if FONT_LOAD_ERROR:
        return "persian_font=FAIL; " + FONT_LOAD_ERROR[:180]
    if arabic_reshaper is None or get_display is None:
        return "rtl_libraries=FAIL; reshaper_or_bidi_unavailable"
    try:
        sample = "فارسی آزمایش پشتیبانی"
        shaped = arabic_reshaper.reshape(sample)
        displayed = get_display(shaped, base_dir="R")
        forms = [
            ord(char) for char in displayed
            if 0xFB50 <= ord(char) <= 0xFDFF
            or 0xFE70 <= ord(char) <= 0xFEFF
        ]
        if not forms:
            return "rtl_libraries=PARTIAL; no_presentation_forms"
        return "rtl_libraries=OK; shaping=OK; font=" + str(FONT_NAME)
    except Exception as exc:
        return "rtl_libraries=ERROR; {}: {}".format(
            type(exc).__name__, str(exc)[:120]
        )


class LivePriceChart(Widget):
    """Lightweight rolling live-price line chart; no candle wait or extra deps."""
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.prices = []
        self.bind(pos=self._redraw, size=self._redraw)

    def add_price(self, price):
        try:
            value = float(price)
            if not (value > 0 and value < float("inf")):
                return
        except (TypeError, ValueError, OverflowError):
            return
        self.prices.append(value)
        del self.prices[:-120]
        self._redraw()

    def _redraw(self, *_args):
        self.canvas.clear()
        x, y = self.pos
        width, height = self.size
        if width <= 2 or height <= 2:
            return
        with self.canvas:
            Color(0.055, 0.075, 0.105, 1)
            from kivy.graphics import Rectangle
            Rectangle(pos=self.pos, size=self.size)
            Color(0.20, 0.28, 0.36, 0.8)
            for fraction in (0.25, 0.5, 0.75):
                gy = y + height * fraction
                Line(points=[x + dp(5), gy, x + width - dp(5), gy], width=0.7)
            if len(self.prices) < 2:
                return
            low, high = min(self.prices), max(self.prices)
            span = high - low
            if span <= max(abs(high), 1.0) * 1e-9:
                span = max(abs(high) * 0.0002, 1e-8)
                low -= span
            points = []
            left, right = x + dp(7), x + width - dp(7)
            bottom, top = y + dp(8), y + height - dp(8)
            for index, value in enumerate(self.prices):
                px = left + (right - left) * index / max(1, len(self.prices) - 1)
                py = bottom + (top - bottom) * (value - low) / span
                points.extend([px, py])
            Color(0.20, 0.85, 0.66, 1)
            Line(points=points, width=1.7)

class FuturesAnalyzerApp(App):
    def build(self):
        """Keep Android alive and expose a readable log if UI construction fails."""
        try:
            return self._build_unprotected()
        except Exception as exc:
            detail = traceback.format_exc()
            self.startup_error = "{}: {}".format(type(exc).__name__, str(exc)[:240])
            try:
                os.makedirs(self.user_data_dir, exist_ok=True)
                with open(os.path.join(self.user_data_dir, "startup-crash.log"), "w", encoding="utf-8") as stream:
                    stream.write(detail)
            except Exception:
                pass
            Window.clearcolor = (0.035, 0.045, 0.065, 1)
            fallback = BoxLayout(orientation="vertical", padding=dp(16), spacing=dp(10))
            fallback.add_widget(Label(
                text="خطا در راه‌اندازی برنامه؛ گزارش خطا ذخیره شد",
                size_hint_y=None, height=dp(56), font_size=sp(16),
            ))
            fallback.add_widget(TextInput(
                text=self.startup_error + "\\n\\n" + detail[-5000:],
                readonly=True, multiline=True, font_size=sp(11),
            ))
            return fallback

    def _build_unprotected(self):
        # User-editable capital is kept locally on this device between launches.
        self.settings_path = os.path.join(self.user_data_dir, "settings.json")
        try:
            os.makedirs(self.user_data_dir, exist_ok=True)
        except OSError:
            pass
        self.capital_usdt = 8.0
        try:
            with open(self.settings_path, "r", encoding="utf-8") as settings_file:
                saved = json.load(settings_file)
            saved_capital = float(saved.get("capital_usdt", 8.0))
            if saved_capital > 0 and saved_capital < 1000000000:
                self.capital_usdt = saved_capital
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            pass
        Window.clearcolor = (0.035, 0.045, 0.065, 1)
        root = BoxLayout(orientation="vertical", padding=[dp(16), dp(14), dp(16), dp(14)], spacing=dp(10))

        root.add_widget(Label(text="Futures Analyzer", font_name=NUMERIC_FONT_NAME, font_size=sp(23), bold=True,
                              color=(0.35, 0.78, 1, 1), size_hint_y=None, height=dp(48)))
        root.add_widget(self.make_label("تحلیل‌گر بازار فیوچرز", size=18, height=dp(42)))

        scroll = ScrollView(do_scroll_x=False)
        content = BoxLayout(orientation="vertical", spacing=dp(12), size_hint_y=None,
                            padding=[0, dp(4), 0, dp(8)])
        content.bind(minimum_height=content.setter("height"))

        content.add_widget(self.section_title("وضعیت اتصال"))
        self.connection = self.make_label("وضعیت اینترنت و سایت تبدیل هنوز بررسی نشده است",
                                          size=15, color=(1, 0.72, 0.35, 1), height=dp(58))
        content.add_widget(self.connection)

        self.account_summary = self.make_label(
            "حساب تبدیل هنوز متصل نشده است؛ اطلاعات حساب فقط با درخواست دستی خوانده می‌شود.",
            size=13, color=(0.75, 0.82, 0.92, 1), height=dp(62))
        content.add_widget(self.account_summary)
        self.account_button = Button(
            markup=True, text=fa("اتصال امن و فقط‌خواندنی به حساب تبدیل"),
            font_name=FONT_NAME, font_size=sp(15), size_hint_y=None,
            height=dp(48), background_normal="",
            background_color=(0.12, 0.34, 0.42, 1), color=(1, 1, 1, 1))
        self.account_button.bind(on_press=self.open_account_connection)
        content.add_widget(self.account_button)

        content.add_widget(self.section_title("نماد معاملاتی"))
        # Keep Latin ticker and Persian contract text in separate labels.
        # Mixing LTR ticker/punctuation with RTL text caused tofu boxes on some
        # Android/Kivy font fallback combinations on the home screen.
        self.current_symbol = "BTC_USDT"
        self.verified_market_symbols = set()
        self.orderbook_poll_event = None
        self.orderbook_poll_stop = threading.Event()
        self.orderbook_poll_lock = threading.Lock()
        self.orderbook_poll_thread = None
        self.orderbook_last_success_at = None
        self.orderbook_last_error = None
        self.orderbook_update_count = 0
        self.orderbook_price_history = []
        self.symbol_spinner = Spinner(
            text=self.current_symbol,
            values=(self.current_symbol,),
            font_name=NUMERIC_FONT_NAME,
            option_cls=LatinSpinnerOption,
            font_size=sp(16),
            size_hint_y=None,
            height=dp(46),
            background_normal="",
            background_color=(0.10, 0.20, 0.30, 1),
            color=(1, 1, 1, 1),
        )
        self.symbol_spinner.bind(text=self.on_symbol_selected)
        content.add_widget(self.symbol_spinner)
        content.add_widget(self.make_label("قرارداد فیوچرز فعال تبدیل", size=17, height=dp(34)))

        content.add_widget(self.section_title("اطلاعات بازار"))
        cards = GridLayout(cols=2, spacing=dp(8), size_hint_y=None, height=dp(142))
        card, self.price_value = self.info_card("قیمت میانی دفتر سفارش", "هنوز دریافت نشده")
        cards.add_widget(card)
        card, self.bid_value = self.info_card("بهترین قیمت خرید", "-")
        cards.add_widget(card)
        card, self.ask_value = self.info_card("بهترین قیمت فروش", "—")
        cards.add_widget(card)
        cards.add_widget(self.info_card("نوع داده", "تصویر دفتر سفارش")[0])
        content.add_widget(cards)

        # Tappable order-book header refreshes live data. Each level is also
        # a real button so the user can inspect that exact bid/ask price and size.
        book_title_button = Button(
            markup=True, text=fa("دفتر سفارش  -  لمس برای به‌روزرسانی"),
            font_name=FONT_NAME, font_size=sp(17),
            size_hint_y=None, height=dp(42),
            background_normal="", background_color=(0.08, 0.28, 0.42, 1),
            color=(0.35, 0.78, 1, 1),
        )
        book_title_button.bind(on_press=self._manual_refresh_order_book)
        content.add_widget(book_title_button)
        self.orderbook_freshness = self.make_label(
            "به‌روزرسانی خودکار پس از دریافت نخستین دفتر سفارش فعال می‌شود",
            size=11, height=dp(32), color=(0.72, 0.80, 0.90, 1)
        )
        content.add_widget(self.orderbook_freshness)
        book_grid = BoxLayout(orientation="vertical", spacing=dp(10), size_hint_y=None, height=dp(520))
        self.bid_rows = []
        self.ask_rows = []

        def make_book_panel(title, rows, title_color):
            panel = BoxLayout(orientation="vertical", spacing=dp(3), size_hint_y=None, height=dp(255))
            panel.add_widget(self.make_label(title, size=15, color=title_color, height=dp(34)))
            header = GridLayout(cols=2, spacing=dp(2), size_hint_y=None, height=dp(28))
            header.add_widget(self.make_label("قیمت", size=11, color=(0.7, 0.78, 0.88, 1), height=dp(28)))
            header.add_widget(self.make_label("مقدار", size=11, color=(0.7, 0.78, 0.88, 1), height=dp(28)))
            panel.add_widget(header)
            for _ in range(5):
                row_button = Button(
                    text="--       --", font_name=NUMERIC_FONT_NAME, font_size=sp(14),
                    color=(0.95, 0.97, 1, 1), size_hint_y=None, height=dp(34),
                    background_normal="", background_color=(0.10, 0.13, 0.18, 1),
                )
                row_button.bind(
                    on_press=lambda instance, side=title: self.open_order_level(
                        side, instance.text
                    )
                )
                panel.add_widget(row_button)
                rows.append(row_button)
            return panel

        book_grid.add_widget(make_book_panel("خرید", self.bid_rows, (0.3, 0.85, 0.55, 1)))
        book_grid.add_widget(make_book_panel("فروش", self.ask_rows, (1, 0.48, 0.42, 1)))
        content.add_widget(book_grid)

        content.add_widget(self.section_title("تحلیل تکنیکال"))
        self.analysis_signal = self.make_label("برای تحلیل تکنیکال، معامله‌گر آزمایشی را اجرا کنید؛ ابتدا داده کافی جمع‌آوری می‌شود.", size=15, height=dp(42))
        content.add_widget(self.analysis_signal)
        self.analysis_metrics = self.make_label("SMA10: --   SMA20: --   RSI14: --   ATR14: --", size=12, height=dp(38))
        self.analysis_metrics.font_name = NUMERIC_FONT_NAME

        self.smart_analysis_button = Button(
            markup=True, text=fa("تحلیل هوشمند و پیشنهاد معامله"), font_name=FONT_NAME,
            font_size=sp(16), size_hint_y=None, height=dp(50),
            background_normal="", background_color=(0.12, 0.38, 0.58, 1),
            color=(1, 1, 1, 1),
        )
        self.smart_analysis_button.bind(on_press=self.open_smart_analysis)

        content.add_widget(self.smart_analysis_button)

        self.openai_assistant_button = Button(
            markup=True, text=fa("اتصال به هوش مصنوعی رایگان"), font_name=FONT_NAME,
            font_size=sp(16), size_hint_y=None, height=dp(50),
            background_normal="", background_color=(0.18, 0.34, 0.48, 1),
            color=(1, 1, 1, 1))
        self.openai_assistant_button.bind(on_press=self.open_openai_assistant)
        content.add_widget(self.openai_assistant_button)
        self.latest_technical_analysis = None
        content.add_widget(self.analysis_metrics)

        self.risk_button = Button(markup=True, text=fa("محاسبه مدیریت ریسک"), font_name=FONT_NAME, font_size=sp(16),
                                  size_hint_y=None, height=dp(48), background_normal="",
                                  background_color=(0.12, 0.48, 0.38, 1), color=(1, 1, 1, 1))
        self.risk_button.bind(on_press=self.open_risk_calculator)
        content.add_widget(self.risk_button)

        self.diagnostics_button = Button(
            markup=True, text=fa("مرکز عیب‌یابی و تعمیر برنامه"), font_name=FONT_NAME,
            font_size=sp(16), size_hint_y=None, height=dp(50),
            background_normal="", background_color=(0.30, 0.24, 0.48, 1),
            color=(1, 1, 1, 1))
        self.diagnostics_button.bind(on_press=self.open_diagnostics)
        content.add_widget(self.diagnostics_button)
        self.last_diagnostic_results = {}
        self.last_diagnostic_time = "هنوز اجرا نشده"
        self.ai_font_loaded = bool(FONT_PATH)
        self.ai_font_error = str(FONT_LOAD_ERROR or "")
        self.check_in_progress = False

        self.auto_trader_button = Button(
            markup=True, text=fa("معامله‌گر خودکار آزمایشی"), font_name=FONT_NAME,
            font_size=sp(16), size_hint_y=None, height=dp(50),
            background_normal="", background_color=(0.42, 0.30, 0.12, 1),
            color=(1, 1, 1, 1))
        self.auto_trader_button.bind(on_press=self.open_auto_trader)
        content.add_widget(self.auto_trader_button)

        self.multi_scan_button = Button(
            markup=True, text=fa("اسکن همه نمادهای فعال فیوچرز"),
            font_name=FONT_NAME, font_size=sp(16), size_hint_y=None,
            height=dp(50), background_normal="",
            background_color=(0.10, 0.36, 0.34, 1), color=(1, 1, 1, 1))
        self.multi_scan_button.bind(on_press=self.open_multi_market_scan)
        content.add_widget(self.multi_scan_button)
        self.multi_scan_thread = None
        self.multi_scan_status_label = None

        self.auto_stop_event = threading.Event()
        self.auto_trader_thread = None
        self.auto_engine = None
        self.read_only_shared_stream_mode = False
        # The WebSocket callback and periodic scan worker may persist the same
        # engine concurrently. Serialize snapshot creation and atomic replace.
        self._paper_state_lock = threading.RLock()
        self.auto_status_label = None
        self.latest_market_price = None

        content.add_widget(self.section_title("نتیجه بررسی"))
        self.analysis = self.make_label(
            "برای بررسی، دکمه پایین را بزنید. این آزمایش دسترسی سایت و API عمومی فیوچرز را می‌سنجد.",
            size=15, height=dp(105))
        content.add_widget(self.analysis)

        content.add_widget(self.make_label(
            "معامله‌گر آزمایشی فقط با داده معاملات لحظه‌ای و بدون ارسال سفارش واقعی کار می‌کند.",
            size=13, color=(1, 0.68, 0.35, 1), height=dp(66)))
        scroll.add_widget(content)
        root.add_widget(scroll)

        self.check_button = Button(markup=True, text=fa("بررسی اتصال"), font_name=FONT_NAME, font_size=sp(17),
                                   size_hint_y=None, height=dp(54), background_normal="",
                                   background_color=(0.08, 0.42, 0.68, 1), color=(1, 1, 1, 1))
        self.check_button.bind(on_press=self.show_status)
        root.add_widget(self.check_button)
        return root

    def make_label(self, text, size=15, color=(1, 1, 1, 1), height=dp(48)):
        return Label(text=fa(text), font_name=font_for_text(text), markup=True, font_size=sp(size), color=color,
                     size_hint_y=None, height=height, halign="center", valign="middle",
                     text_size=(Window.width - dp(40), None))

    def section_title(self, text):
        return self.make_label(text, size=17, color=(0.35, 0.78, 1, 1), height=dp(38))

    def info_card(self, heading, value):
        card = BoxLayout(orientation="vertical", padding=dp(7), spacing=dp(4))
        card.add_widget(self.make_label(heading, size=14, color=(0.45, 0.78, 1, 1), height=dp(42)))
        # Keep Persian placeholders and mixed ticker labels on the bundled
        # Persian font. Switch to Roboto only after a numeric market value arrives.
        value_label = self.make_label(value, size=12, color=(0.9, 0.93, 0.98, 1), height=dp(52))
        card.add_widget(value_label)
        return card, value_label

    def on_symbol_selected(self, spinner, value):
        if value:
            selected = str(value).strip().upper()
            if selected == self.current_symbol:
                return
            self.current_symbol = selected
            # Never leave another contract's prices visible under the new ticker.
            for label in (self.price_value, self.bid_value, self.ask_value):
                label.text = "--"
            for row in self.bid_rows + self.ask_rows:
                row.text = "--       --"
                row.disabled = True
            self.orderbook_freshness.text = fa("در انتظار دریافت دفتر سفارش نماد جدید...")
            matched = next((item for item in self.verified_market_symbols
                            if normalize_market_symbol(item) == normalize_market_symbol(selected)), None)
            if matched is not None:
                # Keep the exchange-native spelling used by exchangeInfo.
                self.current_symbol = matched
                self._schedule_order_book_poll(0)

    def update_symbol_options(self, symbols):
        if not symbols:
            return
        self.verified_market_symbols = set(str(item) for item in symbols)
        cache_manager = getattr(self, "multi_symbol_candle_cache", None)
        if cache_manager is not None:
            cache_manager.set_allowed_symbols(self.verified_market_symbols - {self.current_symbol})
        current = self.current_symbol
        matched_current = next((item for item in symbols
                                if normalize_market_symbol(item) == normalize_market_symbol(current)), None)
        self.symbol_spinner.values = tuple(symbols)
        if matched_current is not None:
            self.current_symbol = matched_current
            self.symbol_spinner.text = matched_current
        else:
            self.symbol_spinner.text = symbols[0]
            self.current_symbol = symbols[0]

    def show_status(self, instance):
        if self.check_in_progress:
            return
        self.check_in_progress = True
        self.check_button.disabled = True
        self.symbol_spinner.disabled = True
        self.check_button.text = fa("در حال بررسی...")
        self.connection.text = fa("در حال آزمایش سایت و API بازار فیوچرز...")
        self.analysis.text = fa("لطفاً چند لحظه صبر کنید.")
        # Never leave a previous symbol's book visible while a new request runs.
        self.last_market_snapshot = None
        for label in (self.price_value, self.bid_value, self.ask_value):
            label.font_name = FONT_NAME
            label.text = fa("در حال دریافت...")
        for row in self.bid_rows + self.ask_rows:
            row.text = "--       --"
            row.disabled = True
            row.background_color = (0.10, 0.13, 0.18, 1)
        selected_symbol = self.current_symbol
        threading.Thread(
            target=self.check_services, args=(selected_symbol,), daemon=True
        ).start()

    def check_services(self, requested_symbol="BTC_USDT"):
        session = requests.Session()
        mount_tabdeal_tls_compat(session, certifi.where())
        session.headers.update({
            "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36",
            "Accept": "application/json",
            "Connection": "close",
        })
        results = {}

        def get_response(path, params=None, timeout=22):
            # Safe GET retry policy: transient transport failures, HTTP 429,
            # and HTTP 5xx are retried. Permanent 4xx errors fail immediately.
            # TLS certificate verification remains enabled on every attempt.
            url = FUTURES_API + path
            last_error = None
            last_http_error = None
            for attempt in range(3):
                response = None
                try:
                    response = session.get(
                        url, params=params, timeout=timeout,
                        verify=certifi.where(), headers={"Connection": "close"}
                    )
                    status_code = response.status_code
                    results[path.strip("/").replace("/", "_") + "_status"] = status_code
                    if status_code == 429 or status_code >= 500:
                        detail = response.text[:500].replace("\n", " ")
                        if path == "/depth":
                            results["depth_diagnostic"] = "HTTP {} {} body={}".format(
                                status_code, response.url, detail
                            )
                        retry_after = response.headers.get("Retry-After", "")
                        try:
                            delay = min(8.0, max(0.5, float(retry_after)))
                        except (TypeError, ValueError, OverflowError):
                            delay = min(4.0, 1.0 * (attempt + 1))
                        last_http_error = RuntimeError(
                            "{} returned temporary HTTP {}: {}".format(path, status_code, detail)
                        )
                        response.close()
                        response = None
                        if attempt < 2:
                            time.sleep(delay)
                            continue
                        raise last_http_error
                    if not response.ok:
                        detail = response.text[:500].replace("\n", " ")
                        if path == "/depth":
                            results["depth_diagnostic"] = "HTTP {} {} body={}".format(
                                status_code, response.url, detail
                            )
                        response.close()
                        response = None
                        raise RuntimeError("{} returned HTTP {}: {}".format(
                            path, status_code, detail
                        ))
                    successful_response = response
                    response = None  # caller owns and closes the successful response
                    return successful_response
                except (requests.exceptions.ConnectionError,
                        requests.exceptions.SSLError,
                        requests.exceptions.Timeout) as exc:
                    last_error = exc
                    if attempt < 2:
                        time.sleep(1.0 * (attempt + 1))
                finally:
                    if response is not None:
                        response.close()
            if last_error is not None:
                raise RuntimeError("{}: ارتباط امن برقرار نشد پس از 3 تلاش: {}".format(
                    path, "{}: {}".format(type(last_error).__name__, str(last_error)[:220])
                ))
            raise RuntimeError("{}: درخواست پس از 3 تلاش ناموفق بود: {}".format(
                path, str(last_http_error or "unknown HTTP error")[:220]
            ))

        try:
            try:
                web = session.get(TABDEAL_WEBSITE, timeout=18, allow_redirects=True,
                                  verify=certifi.where())
                results["website"] = web.status_code
                web.close()
            except Exception as exc:
                results["website_error"] = "{}: {}".format(type(exc).__name__, str(exc)[:180])

            # These are Tabdeal's documented public Futures read-only endpoints.
            try:
                ping = get_response("/ping", timeout=12)
                ping.close()
                results["market_ping"] = 200
            except Exception as ping_exc:
                # /ping is only a health probe. A transient failure must not
                # prevent independent exchangeInfo and depth requests.
                results["ping_error"] = "{}: {}".format(
                    type(ping_exc).__name__, str(ping_exc)[:260]
                )

            # Do not make connectivity depend on an undocumented /time route.
            # /ping, /exchangeInfo and /depth are the verified public endpoints.

            # exchangeInfo is useful for refreshing the symbol list, but it is
            # not a prerequisite for the depth endpoint. On mobile networks one
            # request can fail TLS while the next succeeds. Keep the last selected
            # symbol as a safe fallback and always attempt depth independently.
            market_symbol = requested_symbol or "BTC_USDT"
            try:
                info = get_response("/exchangeInfo", timeout=25)
                try:
                    data = info.json()
                except Exception as exc:
                    raise RuntimeError("/exchangeInfo returned invalid JSON: {}".format(str(exc)[:120]))
                finally:
                    info.close()

                symbols = data
                if isinstance(data, dict):
                    symbols = data.get("symbols")
                    if symbols is None and isinstance(data.get("data"), dict):
                        symbols = data["data"].get("symbols")
                    if symbols is None and isinstance(data.get("data"), list):
                        symbols = data["data"]
                if not isinstance(symbols, list):
                    preview = str(data)[:220]
                    raise RuntimeError("/exchangeInfo HTTP 200 but unexpected response format: {}".format(preview))
                results["market_info"] = 200
                from market_symbols import list_market_symbols
                available_symbols = list_market_symbols(symbols)
                if not available_symbols:
                    raise RuntimeError("/exchangeInfo contained no active USDT perpetual symbols")
                results["symbol_count"] = len(available_symbols)
                results["verified_symbols"] = list(available_symbols)
                Clock.schedule_once(
                    lambda dt, values=available_symbols: self.update_symbol_options(values), 0
                )
                try:
                    market_symbol = select_market_symbol(symbols, requested_symbol)
                except ValueError:
                    market_symbol = available_symbols[0]
            except Exception as info_exc:
                results["market_info_error"] = "{}: {}".format(
                    type(info_exc).__name__, str(info_exc)[:260]
                )                # Fail closed: a syntactically plausible ticker is not proof
                # that the contract exists or is active. Never query depth for
                # an unverified/stale symbol when exchangeInfo is unavailable.
                market_symbol = None

            if not market_symbol:
                results["market_symbol"] = "UNVERIFIED"
                raise RuntimeError(
                    "Futures symbol could not be verified because exchangeInfo was unavailable"
                )

            results["market_symbol"] = market_symbol
            results["symbol_verified"] = True
            depth = get_response("/depth", params={"symbol": market_symbol, "limit": 5}, timeout=25)
            results["depth_http"] = depth.status_code
            results["depth_url"] = depth.url
            results["depth_content_type"] = depth.headers.get("Content-Type", "unknown")
            try:
                raw_text = depth.text[:1200]
                try:
                    book = depth.json()
                except Exception:
                    results["depth_diagnostic"] = (
                        "HTTP {}; non-JSON response; content-type={}; body={}".format(
                            depth.status_code, results["depth_content_type"],
                            raw_text.replace("\n", " ")
                        )
                    )
                    raise RuntimeError("depth endpoint returned non-JSON data")
            finally:
                depth.close()

            from orderbook import parse_order_book
            bids, asks = parse_order_book(book)
            bid, ask = bids[0][0], asks[0][0]
            if bid <= 0 or ask <= 0 or ask < bid:
                results["depth_diagnostic"] = "HTTP 200; invalid best prices; bid={} ask={}".format(bid, ask)
                raise RuntimeError("depth returned invalid prices")
            results["depth_status"] = 200
            results["best_bid"], results["best_ask"] = bid, ask
            results["bids"] = bids[:5]
            results["asks"] = asks[:5]
            results["mid_price"] = bid / 2.0 + ask / 2.0
            results["depth_diagnostic"] = "HTTP 200; bids={}; asks={}; parsed=OK".format(len(bids), len(asks))

            # The documented public Futures REST API currently exposes
            # ping, time, exchangeInfo and depth, but no public kline or
            # 24h ticker endpoint. Do not substitute another exchange's paths.
            # The order-book midpoint is an estimate, not a last-trade price.
            results["market_price_source"] = "order_book_midpoint_estimate"
            results["market_summary"] = None
            results["technical_analysis"] = None

        except Exception as exc:
            results["market_error"] = "{}: {}".format(type(exc).__name__, str(exc)[:320])
        finally:
            session.close()
        Clock.schedule_once(lambda dt, res=results: self.show_result(res), 0)



    def _manual_refresh_order_book(self, *_args):
        """Refresh the visible order book immediately when its header is tapped."""
        if self.orderbook_poll_stop.is_set():
            self.orderbook_freshness.text = fa("به‌روزرسانی در دسترس نیست؛ پایش بازار متوقف است.")
            return
        if self.current_symbol not in self.verified_market_symbols:
            self.orderbook_freshness.text = fa("ابتدا نماد را با بررسی اتصال تأیید کنید.")
            return
        self.orderbook_freshness.text = fa("درخواست دفتر سفارش جدید ارسال شد…")
        self.orderbook_freshness.color = (0.85, 0.78, 0.35, 1)
        self._schedule_order_book_poll(0)

    def _start_order_book_polling(self):
        """Start or resume one foreground-only Kivy timer."""
        # on_stop cancels the old timer and signals in-flight reads. A later
        # Activity resume must clear that stop flag before polling can restart.
        self.orderbook_poll_stop.clear()
        if self.orderbook_poll_event is None:
            self.orderbook_poll_event = Clock.schedule_interval(
                self._schedule_order_book_poll, 2.0
            )
        self._schedule_order_book_poll(0)

    def _schedule_order_book_poll(self, _dt):
        """Schedule a depth read every two seconds without allowing overlap."""
        if self.orderbook_poll_stop.is_set():
            return False
        requested_symbol = str(self.current_symbol).strip().upper()
        symbol = next((item for item in self.verified_market_symbols
                       if normalize_market_symbol(item) == normalize_market_symbol(requested_symbol)), None)
        if symbol is None:
            return True
        if not self.orderbook_poll_lock.acquire(False):
            return True
        worker = threading.Thread(
            target=self._order_book_poll_worker, args=(symbol,), daemon=True
        )
        self.orderbook_poll_thread = worker
        try:
            worker.start()
        except Exception:
            self.orderbook_poll_lock.release()
            raise
        return True

    def _order_book_poll_worker(self, symbol):
        snapshot = None
        error = None
        session = None
        try:
            session = requests.Session()
            mount_tabdeal_tls_compat(session, certifi.where())
            session.headers.update({
                "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36",
                "Accept": "application/json",
                "Connection": "close",
            })
            snapshot = fetch_order_book_snapshot(
                session, FUTURES_API, symbol, certifi.where(),
                timeout=(3.05, 6.0)
            )
        except Exception as exc:
            error = "{}: {}".format(type(exc).__name__, str(exc)[:220])
        finally:
            try:
                if session is not None:
                    session.close()
            except Exception:
                pass
            self.orderbook_poll_lock.release()
        if not self.orderbook_poll_stop.is_set():
            Clock.schedule_once(
                lambda _dt, data=snapshot, failure=error:
                    self._apply_order_book_poll(data, failure), 0
            )

    def _apply_order_book_poll(self, snapshot, error):
        """Publish only a validated fresh snapshot; failures never refresh old prices."""
        if self.orderbook_poll_stop.is_set():
            return
        if snapshot is not None:
            if normalize_market_symbol(snapshot.get("symbol")) != normalize_market_symbol(self.current_symbol):
                return
            self.orderbook_last_success_at = snapshot["received_at"]
            self.orderbook_last_error = None
            self.latest_market_price = snapshot["mid_price"]
            self.orderbook_update_count += 1
            self.orderbook_price_history.append({
                "timestamp": snapshot["received_at"],
                "symbol": snapshot["symbol"],
                "bid": snapshot["best_bid"],
                "ask": snapshot["best_ask"],
                "mid": snapshot["mid_price"],
            })
            # Keep a bounded ten-minute rolling sample; never write every tick
            # to flash storage or let market polling grow memory without limit.
            if len(self.orderbook_price_history) > 300:
                del self.orderbook_price_history[:-300]
            for label, value in (
                (self.price_value, snapshot["mid_price"]),
                (self.bid_value, snapshot["best_bid"]),
                (self.ask_value, snapshot["best_ask"]),
            ):
                label.font_name = NUMERIC_FONT_NAME
                label.text = format_market_value(value)
            for row_buttons, levels in (
                (self.bid_rows, snapshot["bids"]),
                (self.ask_rows, snapshot["asks"]),
            ):
                for index, row in enumerate(row_buttons):
                    if index < len(levels):
                        price, quantity = levels[index]
                        row.text = "{}       {}".format(
                            format_market_value(price),
                            format_market_value(quantity)
                        )
                        row.disabled = False
                        row.background_color = (
                            (0.10, 0.18, 0.20, 1)
                            if row_buttons is self.bid_rows
                            else (0.22, 0.13, 0.13, 1)
                        )
                    else:
                        row.text = "--       --"
                        row.disabled = True
            # Keep the AI's read-only market context aligned with the latest
            # verified book. This snapshot is never passed to the paper engine.
            current = dict(getattr(self, "last_market_snapshot", {}) or {})
            current.update({
                "symbol": snapshot["symbol"],
                "snapshot_time": snapshot["received_at"],
                "best_bid": snapshot["best_bid"],
                "best_ask": snapshot["best_ask"],
                "midpoint_estimate": snapshot["mid_price"],
                "bids": snapshot["bids"],
                "asks": snapshot["asks"],
                "data_kind": "order_book_snapshot",
            })
            self.last_market_snapshot = current
            diagnostic = dict(getattr(self, "last_diagnostic_results", {}) or {})
            diagnostic.update({
                "market_symbol": snapshot["symbol"],
                "symbol_verified": True,
                "depth_status": 200,
                "depth_http": 200,
                "best_bid": snapshot["best_bid"],
                "best_ask": snapshot["best_ask"],
                "mid_price": snapshot["mid_price"],
                "bids": snapshot["bids"],
                "asks": snapshot["asks"],
                "orderbook_poll_last_success": snapshot["received_at"],
                "orderbook_poll_updates": self.orderbook_update_count,
                "orderbook_poll_error": None,
            })
            self.last_diagnostic_results = diagnostic
            self.orderbook_freshness.text = fa(
                "آخرین ثبت موفق: {} | هدف به‌روزرسانی: ۲ ثانیه | ثبت‌های موفق: {}".format(
                    snapshot["received_at"].split("T")[-1],
                    self.orderbook_update_count
                )
            )
            self.orderbook_freshness.color = (0.35, 0.9, 0.55, 1)
            return

        self.orderbook_last_error = str(error or "unknown error")[:220]
        diagnostic = dict(getattr(self, "last_diagnostic_results", {}) or {})
        diagnostic["orderbook_poll_error"] = self.orderbook_last_error
        diagnostic["orderbook_poll_updates"] = self.orderbook_update_count
        self.last_diagnostic_results = diagnostic
        last_time = self.orderbook_last_success_at
        if last_time:
            last_clock = last_time.split("T")[-1]
            message = (
                "دریافت جدید ناموفق؛ قیمت قبلی تازه محسوب نمی‌شود. "
                "آخرین ثبت موفق: {} | علت: {}"
            ).format(last_clock, self.orderbook_last_error)
        else:
            message = "دریافت دفتر سفارش ناموفق است؛ علت: " + self.orderbook_last_error
        self.orderbook_freshness.text = fa(message)
        self.orderbook_freshness.color = (1, 0.55, 0.4, 1)

    def open_account_connection(self, instance):
        """Read account data; persist credentials only after a successful GET."""
        store = CredentialStore(os.path.join(self.user_data_dir, "account-credentials.enc"))
        body = BoxLayout(orientation="vertical", padding=dp(10), spacing=dp(6))
        body.add_widget(self.make_label(
            "کلید فقط‌خواندنی فیوچرز؛ ذخیره‌سازی فقط با رمزگذاری Android Keystore انجام می‌شود.",
            size=11, height=dp(44), color=(1, 0.76, 0.38, 1)))
        key_input = TextInput(
            hint_text="API Key", multiline=False, password=False,
            font_name=NUMERIC_FONT_NAME, font_size=sp(13),
            size_hint_y=None, height=dp(38))
        secret_input = TextInput(
            hint_text="API Secret", multiline=False, password=True,
            font_name=NUMERIC_FONT_NAME, font_size=sp(13),
            size_hint_y=None, height=dp(38))
        load_status = None
        saved_credentials_available = False
        try:
            saved = store.load()
            if saved:
                # Keep secrets out of visible text fields. The read action can
                # retrieve them directly from the encrypted Android Keystore file.
                saved_credentials_available = True
                load_status = "کلید رمزگذاری‌شده روی دستگاه موجود است؛ برای خواندن موجودی نیازی به نمایش دوباره کلیدها نیست."
        except Exception as load_exc:
            # Never expose credentials after a failed authentication/decryption,
            # but do not hide the reason the saved values were not restored.
            key_input.text = ""
            secret_input.text = ""
            load_status = (
                "بازیابی کلید ذخیره‌شده ناموفق بود؛ "
                + type(load_exc).__name__
                + ". کلیدها را دوباره وارد و ذخیره امن را آزمایش کنید."
            )
        body.add_widget(key_input)
        body.add_widget(secret_input)
        status = self.make_label(
            load_status or "مجوز برداشت و معامله را برای این کلید فعال نکنید.",
            size=11, height=dp(40), color=(1, 0.68, 0.35, 1))
        body.add_widget(status)
        buttons = BoxLayout(orientation="vertical", size_hint_y=None,
                            height=dp(88), spacing=dp(6))
        primary_actions = BoxLayout(size_hint_y=None, height=dp(40), spacing=dp(6))
        secondary_actions = BoxLayout(size_hint_y=None, height=dp(40), spacing=dp(6))
        save_button = Button(markup=True, text=fa("ذخیره کلید"), font_name=FONT_NAME, font_size=sp(12))
        connect = Button(markup=True, text=fa("خواندن موجودی"), font_name=FONT_NAME, font_size=sp(12))
        delete_saved = Button(markup=True, text=fa("حذف کلید ذخیره‌شده"), font_name=FONT_NAME, font_size=sp(11))
        cancel = Button(markup=True, text=fa("انصراف"), font_name=FONT_NAME, font_size=sp(11))
        primary_actions.add_widget(save_button)
        primary_actions.add_widget(connect)
        secondary_actions.add_widget(delete_saved)
        secondary_actions.add_widget(cancel)
        buttons.add_widget(primary_actions)
        buttons.add_widget(secondary_actions)
        body.add_widget(buttons)
        popup = Popup(title=fa_plain("اتصال فقط‌خواندنی حساب"), title_font=FONT_NAME,
                      content=body, size_hint=(0.94, 0.70), auto_dismiss=False)
        cancel.bind(on_press=popup.dismiss)

        def remove_saved(instance):
            nonlocal saved_credentials_available
            try:
                store.delete()
                saved_credentials_available = False
                key_input.text = ""
                secret_input.text = ""
                status.text = fa("کلید ذخیره‌شده و کلید رمزگذاری حذف شد.")
            except Exception as exc:
                status.text = fa("حذف امن انجام نشد: " + type(exc).__name__)
        delete_saved.bind(on_press=remove_saved)

        def save_credentials(instance):
            nonlocal saved_credentials_available
            api_key = key_input.text.strip()
            api_secret = secret_input.text.strip()
            if not api_key or not api_secret:
                status.text = fa("برای ذخیره امن، هر دو فیلد API Key و API Secret الزامی هستند.")
                return
            save_button.disabled = True
            connect.disabled = True
            delete_saved.disabled = True
            status.text = fa("در حال رمزگذاری و ذخیره کلیدها با Android Keystore...")
            def save_worker(key_value, secret_value):
                try:
                    store.save(key_value, secret_value)
                    outcome = (True, "کلیدها با رمزگذاری Android Keystore ذخیره و بازیابی آن‌ها بررسی شد.")
                except Exception as exc:
                    outcome = (False, "{}: {}".format(type(exc).__name__, str(exc)[:160]))
                finally:
                    key_value = ""
                    secret_value = ""
                def finish_save(_dt):
                    nonlocal saved_credentials_available
                    save_button.disabled = False
                    connect.disabled = False
                    delete_saved.disabled = False
                    if outcome[0]:
                        saved_credentials_available = True
                        key_input.text = ""
                        secret_input.text = ""
                        status.text = fa(outcome[1] + " اکنون می‌توانید موجودی را جداگانه بخوانید.")
                    else:
                        status.text = fa("ذخیره امن انجام نشد؛ کلیدها ذخیره‌شده محسوب نمی‌شوند. " + outcome[1])
                Clock.schedule_once(finish_save, 0)
            threading.Thread(target=save_worker, args=(api_key, api_secret), daemon=True).start()

        save_button.bind(on_press=save_credentials)

        def start_read(instance):
            key = key_input.text.strip()
            secret = secret_input.text.strip()
            if not key or not secret:
                try:
                    saved = store.load()
                except Exception as load_exc:
                    status.text = fa("بازیابی امن کلید ناموفق بود: " + type(load_exc).__name__)
                    return
                if saved:
                    key, secret = saved
                else:
                    status.text = fa("هر دو فیلد الزامی هستند؛ ابتدا کلیدها را وارد و ذخیره کنید.")
                    return
            # Keep the user's input visible until both account verification and
            # encrypted persistence have succeeded. Clearing it before the worker
            # finishes made a Keystore/storage failure look like a lost credential.
            key_input.disabled = True
            secret_input.disabled = True
            save_button.disabled = True
            connect.disabled = True
            delete_saved.disabled = True
            status.text = fa("در حال دریافت امن اطلاعات حساب...")
            # Capture credentials as worker arguments. Reassigning the outer
            # names inside worker would make them local and trigger
            # UnboundLocalError before the first account request.
            def worker(api_key, api_secret):
                try:
                    data = read_futures_account(api_key, api_secret, timeout=22)
                    try:
                        store.save(api_key, api_secret)
                        storage_status = "ذخیره امن روی همین دستگاه انجام شد."
                    except Exception as storage_exc:
                        storage_status = (
                            "حساب خوانده شد، اما ذخیره امن ممکن نشد؛ "
                            + "{}: {}".format(type(storage_exc).__name__, str(storage_exc)[:180])
                        )
                    result = (True, data, storage_status)
                except Exception as exc:
                    result = (False, "{}: {}".format(type(exc).__name__, str(exc)[:220]), "")
                finally:
                    # Drop the worker's references as soon as the request finishes.
                    api_key = ""
                    api_secret = ""
                Clock.schedule_once(lambda dt, value=result: finish(value), 0)
            def finish(result):
                key_input.disabled = False
                secret_input.disabled = False
                save_button.disabled = False
                connect.disabled = False
                delete_saved.disabled = False
                if result[0]:
                    data = result[1]
                    lines = [
                        "موجودی کیف پول: {}".format(data["wallet_balance"]),
                        "موجودی آزاد: {}".format(data["available_balance"]),
                        "سود/زیان شناور: {}".format(data["unrealized_pnl"]),
                        result[2],
                    ]
                    positions = data.get("positions", [])
                    if positions:
                        lines.append("موقعیت‌های باز:")
                        for pos in positions[:8]:
                            lines.append("{} | مقدار {} | ورود {} | PnL {}".format(
                                pos["symbol"], pos["amount"], pos["entry_price"],
                                pos["unrealized_pnl"]))
                    else:
                        lines.append("موقعیت باز فعالی گزارش نشد.")
                    self.account_summary.text = fa("\n".join(lines))
                    if result[2].startswith("ذخیره امن روی همین دستگاه انجام شد"):
                        saved_credentials_available = True
                        # Clear the sensitive fields only after the encrypted file
                        # has been written successfully, then close the dialog.
                        key_input.text = ""
                        secret_input.text = ""
                        popup.dismiss()
                        status.text = fa("اتصال حساب و ذخیره امن کلید با موفقیت انجام شد.")
                    else:
                        # Keep the dialog open and preserve input so the user can
                        # retry after a Keystore/storage problem without retyping.
                        status.text = fa(result[2] + " کلیدها هنوز ذخیره نشده‌اند؛ پس از رفع خطا دوباره تلاش کنید.")
                else:
                    self.account_summary.text = fa("خطا در خواندن حساب: " + result[1])
                    # Do not discard the user's credentials on a transient API,
                    # permission, clock-skew, or network failure.
                    status.text = fa("اتصال موفق نشد: " + result[1][:150])
            worker_thread = threading.Thread(
                target=worker, args=(key, secret), daemon=True
            )
            # Remove the UI callback's copies; the worker owns the short-lived
            # arguments and clears them in its finally block.
            key = ""
            secret = ""
            worker_thread.start()

        connect.bind(on_press=start_read)
        popup.open()

    def open_order_level(self, side, row_text):
        parts = row_text.split()
        if len(parts) < 2 or parts[0] == "--" or parts[1] == "--":
            return
        body = BoxLayout(orientation="vertical", padding=dp(14), spacing=dp(10))
        body.add_widget(self.make_label("سمت سفارش: " + side, size=16, height=dp(42)))
        body.add_widget(self.make_label("قیمت: " + parts[0], size=15, height=dp(38)))
        body.add_widget(self.make_label("مقدار: " + parts[1], size=15, height=dp(38)))
        close_button = Button(markup=True, text=fa("بستن"), font_name=FONT_NAME,
                              size_hint_y=None, height=dp(44))
        popup = Popup(title=fa_plain("جزئیات ردیف دفتر سفارش"),
                      title_font=FONT_NAME, content=body,
                      size_hint=(0.88, 0.42))
        close_button.bind(on_press=popup.dismiss)
        body.add_widget(close_button)
        popup.open()

    def open_openai_assistant(self, instance):
        """Multi-turn Groq conversation with a session-only key and read-only app context."""
        body = BoxLayout(orientation="vertical", padding=dp(14), spacing=dp(9))

        key_label = self.make_label(
            "کلید رایگان Groq (فقط در همین نشست؛ ذخیره نمی‌شود)",
            size=13, height=dp(40))
        key_label.halign = "right"
        key_label.bind(width=lambda widget, width: setattr(widget, "text_size", (width, None)))
        body.add_widget(key_label)

        # API credentials are Latin text and remain left-to-right.
        key_input = TextInput(
            multiline=False, password=True, hint_text="gsk_...",
            font_name=NUMERIC_FONT_NAME, font_size=sp(14),
            base_direction="ltr", text_language="en", halign="left",
            size_hint_y=None, height=dp(46))
        body.add_widget(key_input)

        chat_history = []
        # Kivy's native RTL pass produced reversed/misordered Persian on the
        # actual Android device. Resolve shaping and bidi once for this display
        # Label, then keep the widget LTR so Android/Kivy cannot reorder it again.
        # Keep chat_history and API payloads in logical Unicode; transform only
        # the presentation string assigned to this read-only result Label.
        greeting = "سلام! من دستیار هوشمند برنامه هستم. پیام خود را بنویسید."
        result = Label(
            text=assistant_rtl_text(greeting),
            font_name=FONT_NAME, font_size=sp(13), markup=False,
            color=(1, 1, 1, 1), size_hint_y=None, height=dp(110),
            halign="right", valign="top",
            base_direction="ltr", text_language="en",
        )
        result.bind(width=lambda widget, width: setattr(widget, "text_size", (width, None)))
        result.bind(texture_size=lambda widget, size: setattr(
            widget, "height", max(dp(110), size[1] + dp(16))))
        result_scroll = ScrollView(
            do_scroll_x=False, do_scroll_y=True, bar_width=dp(4),
            size_hint=(1, 1))
        result_scroll.add_widget(result)
        body.add_widget(result_scroll)

        prompt_label = self.make_label("پیام شما", size=13, height=dp(28))
        prompt_label.halign = "right"
        prompt_label.bind(width=lambda widget, width: setattr(widget, "text_size", (width, None)))
        body.add_widget(prompt_label)
        prompt_input = TextInput(
            multiline=True, font_name=FONT_NAME, font_size=sp(14),
            # Persian prompt entry must use RTL direction explicitly. Keep
            # the stored text as logical Unicode; do not reshape/reorder input
            # before sending it to the AI API.
            # Use the Android/Kivy Persian-language shaping path for Persian
            # input. The TextInput retains logical Unicode for the API request.
            base_direction="rtl", text_language="ar", halign="right",
            padding=[dp(10), dp(10), dp(10), dp(10)],
            size_hint_y=None, height=dp(92))
        body.add_widget(prompt_input)

        controls = BoxLayout(orientation="horizontal", spacing=dp(8),
                             size_hint_y=None, height=dp(48))
        send_button = Button(markup=True, text=fa("ارسال به هوش مصنوعی"),
                             font_name=FONT_NAME, font_size=sp(14))
        close_button = Button(markup=True, text=fa("بستن"),
                              font_name=FONT_NAME, font_size=sp(14))
        controls.add_widget(close_button)
        controls.add_widget(send_button)
        body.add_widget(controls)

        popup = Popup(title=fa_plain("گفت‌وگو با هوش مصنوعی Groq"),
                      title_font=FONT_NAME, content=body, size_hint=(0.95, 0.92))

        def render_chat():
            lines = []
            for item in chat_history:
                label = "شما" if item["role"] == "user" else "Groq"
                lines.append(label + ":\n" + item["content"])
            result.text = assistant_rtl_text("\n\n".join(lines))
            Clock.schedule_once(lambda _dt: setattr(
                result_scroll, "scroll_y", 0), 0)

        def send_request(_button):
            api_key = key_input.text.strip()
            prompt = prompt_input.text.strip()
            if not api_key or not prompt:
                result.text = assistant_rtl_text("کلید Groq و پیام خود را وارد کنید.")
                return

            # This context is allow-listed; account data, balances, positions,
            # orders and credentials are never included in requests.
            context = build_ai_diagnostic_context(self)
            history_snapshot = list(chat_history)
            send_button.disabled = True
            send_button.text = fa("در حال دریافت پاسخ...")
            prompt_input.disabled = True

            def worker():
                try:
                    answer = analyze_with_openai(
                        api_key, prompt, context,
                        conversation_history=history_snapshot)
                    success = True
                    message = answer
                except Exception as exc:
                    success = False
                    message = "خطا در ارتباط با Groq: {}: {}".format(
                        type(exc).__name__, str(exc)[:240])

                def finish(_dt):
                    if success:
                        chat_history.append({"role": "user", "content": prompt})
                        chat_history.append({"role": "assistant", "content": message})
                        prompt_input.text = ""
                        render_chat()
                    else:
                        result.text = assistant_rtl_text(message)
                    send_button.disabled = False
                    send_button.text = fa("ارسال به هوش مصنوعی")
                    prompt_input.disabled = False

                Clock.schedule_once(finish, 0)

            threading.Thread(target=worker, daemon=True).start()

        send_button.bind(on_press=send_request)

        def close_popup(_button):
            key_input.text = ""
            chat_history[:] = []
            popup.dismiss()

        close_button.bind(on_press=close_popup)
        popup.bind(on_dismiss=lambda *_: setattr(key_input, "text", ""))
        popup.open()

    def open_smart_analysis(self, instance):
        technical = self.latest_technical_analysis
        body = BoxLayout(orientation="vertical", padding=dp(14), spacing=dp(10))
        report = BoxLayout(orientation="vertical", spacing=dp(8),
                           size_hint_y=None)
        report.bind(minimum_height=report.setter("height"))

        def add_line(text, size=15, height=dp(42), color=(0.94, 0.96, 1, 1), font=FONT_NAME):
            label = Label(text=fa(text), font_name=font, markup=True, font_size=sp(size),
                          color=color, size_hint_y=None, height=height,
                          halign="center", valign="middle",
                          text_size=(Window.width * 0.82, None))
            report.add_widget(label)

        # Render the Persian caption and Latin market symbol separately so each uses a font with the required glyphs.
        add_line("نماد:", size=15, font=FONT_NAME)
        add_line(self.current_symbol, size=17, font=NUMERIC_FONT_NAME)
        if not technical:
            add_line("API عمومی مستندشده تبدیل در حال حاضر داده کندل تاریخی ارائه نمی‌کند.", height=dp(70))
            add_line("بنابراین هیچ سیگنال خرید یا فروش و هیچ ورود آزمایشی بر پایه داده حدسی صادر نمی‌شود.", size=13, color=(1, 0.72, 0.35, 1), height=dp(65))
        else:
            signal = technical.get("signal", "NEUTRAL")
            price = float(technical["price"])
            signal_atr = float(technical["atr14"])
            timeframe = technical.get("timeframe_analysis")
            risk_ranges = (
                timeframe.get("risk_range_by_timeframe")
                if isinstance(timeframe, dict) else None
            )
            try:
                five_minute_range = float(risk_ranges["5"])
                risk_atr = max(signal_atr, five_minute_range)
                if (not math.isfinite(risk_atr) or risk_atr <= 0
                        or not math.isfinite(signal_atr) or signal_atr <= 0):
                    risk_atr = None
            except (KeyError, TypeError, ValueError, OverflowError):
                risk_atr = None
            if signal == "BULLISH":
                decision = "تمایل صعودی — بررسی فرصت خرید"
                stop = price - 3.0 * risk_atr if risk_atr is not None else None
                target = price + 6.0 * risk_atr if risk_atr is not None else None
                decision_color = (0.35, 0.9, 0.55, 1)
            elif signal == "BEARISH":
                decision = "تمایل نزولی — بررسی فرصت فروش"
                stop = price + 3.0 * risk_atr if risk_atr is not None else None
                target = price - 6.0 * risk_atr if risk_atr is not None else None
                decision_color = (1, 0.55, 0.42, 1)
            else:
                decision = "سیگنال روشن نیست — فعلاً صبر کن"
                stop = target = None
                decision_color = (1, 0.75, 0.35, 1)

            add_line("نتیجه: " + decision, size=17, height=dp(58), color=decision_color)
            leverage_plan = recommend_leverage(technical, max_leverage=3)
            add_line("اهرم پیشنهادی خودکار: {}x (سقف مجاز: 3x)".format(
                leverage_plan["leverage"]), size=16, color=(0.35, 0.82, 1, 1),
                font=FONT_NAME)
            add_line("نوسان نسبی بازار: {:.2f}% — {}".format(
                leverage_plan["volatility_pct"], leverage_plan["reason"]),
                size=12, height=dp(48), font=FONT_NAME)
            add_line("ریسک پیشنهادی هر معامله: حداکثر 0.5% سرمایه", size=13)
            add_line("قیمت مبنا: {}".format(format_market_value(price)), font=FONT_NAME)
            add_line("RSI 14: {:.1f}    SMA10: {}".format(
                float(technical["rsi14"]), format_market_value(technical["sma10"])),
                size=13, font=NUMERIC_FONT_NAME)
            add_line("SMA20: {}    ATR یک‌دقیقه‌ای: {}".format(
                format_market_value(technical["sma20"]),
                format_market_value(signal_atr)), size=13, font=FONT_NAME)
            if risk_atr is not None:
                add_line("ATR مبنای ریسک (یک‌دقیقه‌ای): {}".format(
                    format_market_value(risk_atr)), size=13, font=FONT_NAME)
            if stop is not None and target is not None and stop > 0 and target > 0:
                add_line("حد ضرر تخمینی بر پایه ATR یک‌دقیقه‌ای: {}".format(
                    format_market_value(stop)), font=FONT_NAME)
                add_line("هدف سود تخمینی بر پایه ATR یک‌دقیقه‌ای: {}".format(
                    format_market_value(target)), font=FONT_NAME)
                add_line("نسبت سود به زیان هدف: 2 به 1", size=14)
            else:
                add_line("ATR یک‌دقیقه‌ای معتبر نیست؛ حد ضرر و هدف تخمینی نمایش داده نمی‌شود.", size=13)
            add_line("این نتیجه فقط بر اساس کندل‌های بسته‌شده و شاخص‌های SMA، RSI و ATR است؛ تضمین سود نیست.",
                     size=12, height=dp(68), color=(1, 0.72, 0.35, 1))

        report_scroll = ScrollView(do_scroll_x=False)
        report_scroll.add_widget(report)
        body.add_widget(report_scroll)
        close_button = Button(markup=True, text=fa("بستن"), font_name=FONT_NAME,
                              size_hint_y=None, height=dp(46))
        body.add_widget(close_button)
        popup = Popup(title=fa_plain("تحلیل هوشمند بازار"), title_font=FONT_NAME,
                      content=body, size_hint=(0.94, 0.82))
        close_button.bind(on_press=popup.dismiss)
        popup.open()

    def open_risk_calculator(self, instance):
        body = BoxLayout(orientation="vertical", padding=dp(12), spacing=dp(8), size_hint_y=None)
        body.bind(minimum_height=body.setter("height"))
        fields = {}

        def add_field(key, label, value):
            row = BoxLayout(orientation="horizontal", spacing=dp(8),
                            size_hint_y=None, height=dp(52))
            label_widget = self.make_label(label, size=13, height=dp(48))
            label_widget.size_hint_x = 0.46
            label_widget.halign = "right"
            label_widget.bind(width=lambda widget, width: setattr(widget, "text_size", (width, None)))
            row.add_widget(label_widget)
            field = TextInput(
                text=value, multiline=False,
                font_name=NUMERIC_FONT_NAME, font_size=sp(15),
                size_hint_x=0.54, size_hint_y=None, height=dp(46),
                hint_text="0",
            )
            row.add_widget(field)
            body.add_widget(row)
            fields[key] = field

        # Keep field labels Persian-only; avoid mixed RTL/LTR unit strings.
        add_field("capital", "سرمایه به تتر", "{:.2f}".format(self.capital_usdt))
        add_field("entry", "قیمت ورود (تخمین دفتر سفارش)", format_market_value(self.latest_market_price) if self.latest_market_price else "")
        add_field("risk", "ریسک هر معامله", "1")
        add_field("stop", "فاصله حد ضرر", "1")
        add_field("leverage", "اهرم (حداکثر 3)", "3")
        add_field("fee", "کارمزد هر سمت (درصد)", "0.05")
        add_field("slippage", "لغزش هر سمت (درصد)", "0.02")

        result_box = BoxLayout(orientation="vertical", spacing=dp(5),
                               size_hint_y=None, height=dp(10 * 38 + 68 + 10 * 5))
        result_rows = {}

        def add_result_row(key, label):
            row = BoxLayout(orientation="horizontal", spacing=dp(8),
                            size_hint_y=None, height=dp(38))
            label_widget = self.make_label(label, size=13, height=dp(36))
            label_widget.size_hint_x = 0.60
            label_widget.halign = "right"
            label_widget.bind(width=lambda widget, width: setattr(widget, "text_size", (width, None)))
            value_widget = Label(
                text="—", font_name=NUMERIC_FONT_NAME, font_size=sp(13),                color=(0.95, 0.97, 1, 1), size_hint_x=0.40,
                size_hint_y=None, height=dp(36), halign="left",
                valign="middle",
            )
            value_widget.bind(width=lambda widget, width: setattr(widget, "text_size", (width, None)))
            row.add_widget(label_widget)
            row.add_widget(value_widget)
            result_box.add_widget(row)
            result_rows[key] = value_widget

        add_result_row("risk", "ریسک مجاز به تتر")
        add_result_row("quantity", "حجم تخمینی")
        add_result_row("notional", "ارزش موقعیت به تتر")
        add_result_row("margin", "وجه تضمین تقریبی")
        add_result_row("stop_buy", "حد ضرر خرید")
        add_result_row("stop_sell", "حد ضرر فروش")
        add_result_row("target_buy", "هدف خرید")
        add_result_row("target_sell", "هدف فروش")
        add_result_row("fees", "کارمزد رفت‌وبرگشت تخمینی")
        add_result_row("slippage", "هزینه لغزش تخمینی")
        result_note = self.make_label(
            "فرض اولیه مدل: کارمزد ۰٫۰۵٪ و لغزش ۰٫۰۲٪ هر سمت؛ نرخ واقعی را بررسی کنید. هزینه تأمین مالی لحاظ نشده است.",
            size=11, height=dp(68)
        )
        result_box.add_widget(result_note)
        body.add_widget(result_box)

        actions = BoxLayout(orientation="horizontal", spacing=dp(8),
                            size_hint_y=None, height=dp(46))
        calculate_button = Button(markup=True, text=fa("محاسبه"), font_name=FONT_NAME)
        close_button = Button(markup=True, text=fa("بستن"), font_name=FONT_NAME)
        actions.add_widget(calculate_button)
        actions.add_widget(close_button)
        body.add_widget(actions)

        risk_scroll = ScrollView(do_scroll_x=False, bar_width=dp(4))
        risk_scroll.add_widget(body)
        popup = Popup(title=fa_plain("مدیریت ریسک معامله"), title_font=FONT_NAME,
                      content=risk_scroll, size_hint=(0.98, 0.94), auto_dismiss=False)

        def calculate(_button):
            try:
                capital_value = float(normalize_digits(fields["capital"].text))
                result = calculate_position_risk(
                    capital_value,
                    normalize_digits(fields["risk"].text),
                    normalize_digits(fields["entry"].text),
                    normalize_digits(fields["stop"].text),
                    normalize_digits(fields["leverage"].text),
                    2.0,
                    fee_rate=float(normalize_digits(fields["fee"].text)) / 100.0,
                    slippage_rate=float(normalize_digits(fields["slippage"].text)) / 100.0,
                )
                # Save only a validated capital value; it will be prefilled next time.
                self.capital_usdt = capital_value
                try:
                    with open(self.settings_path, "w", encoding="utf-8") as settings_file:
                        json.dump({"capital_usdt": self.capital_usdt}, settings_file)
                except OSError:
                    pass
                result_rows["risk"].text = "{:.2f}".format(result["risk_amount"])
                result_rows["quantity"].text = format_market_value(result["quantity"])
                result_rows["notional"].text = "{:.2f}".format(result["notional"])
                result_rows["margin"].text = "{:.2f}".format(result["margin_estimate"])
                result_rows["stop_buy"].text = format_market_value(result["stop_price_long"])
                result_rows["stop_sell"].text = format_market_value(result["stop_price_short"])
                result_rows["target_buy"].text = format_market_value(result["target_price_long"])
                result_rows["target_sell"].text = format_market_value(result["target_price_short"])
                result_rows["fees"].text = "{:.4f}".format(result["fees_round_trip_estimate"])
                result_rows["slippage"].text = "{:.4f}".format(result["slippage_estimate"])
                if result["margin_estimate"] > capital_value:
                    result_note.text = fa(
                        "هشدار: وجه تضمین تخمینی از سرمایه واردشده بیشتر است؛ این حجم قابل اجرا نیست."
                    )
                elif result["liquidation_warning"]:
                    result_note.text = fa("هشدار: اهرم بالا خطر لیکویید شدن را افزایش می‌دهد.")
                else:
                    result_note.text = fa(
                        "ریسک شامل کارمزد و لغزش واردشده است؛ نرخ واقعی حساب را بررسی کنید. "
                        "هزینه تأمین مالی و تغییر نرخ کارمزد لحاظ نشده است."
                    )
            except (TypeError, ValueError, ZeroDivisionError):
                result_note.text = fa("ورودی نامعتبر است؛ مقادیر را بررسی کنید.")
                for value_widget in result_rows.values():
                    value_widget.text = "—"

        calculate_button.bind(on_press=calculate)
        close_button.bind(on_press=popup.dismiss)
        popup.open()

    def show_result(self, results):
        automatic_market_check = bool(
            getattr(self, "_automatic_market_check_active", False)
        )
        self._automatic_market_check_active = False
        self.check_in_progress = False
        self.last_diagnostic_results = dict(results)
        # Preserve a compact snapshot for the read-only AI assistant. This is
        # diagnostic market data only; it contains no account credentials.
        if results.get("verified_symbols"):
            self.verified_market_symbols = set(results["verified_symbols"])
        self.last_market_snapshot = {
            key: results.get(key) for key in (
                "market_symbol", "symbol_verified", "depth_status", "depth_diagnostic",
                "best_bid", "best_ask", "mid_price", "market_price_source",
                "market_error", "market_info_error", "depth_http", "depth_content_type"
            ) if key in results
        }
        self.last_diagnostic_time = __import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        self.last_diagnostic_monotonic = time.monotonic()
        self.check_button.disabled = False
        self.symbol_spinner.disabled = False
        self.check_button.text = fa("بررسی دوباره اتصال")
        website_status = results.get("website", results.get("website_error", "ناموفق"))
        # The ping endpoint is advisory only. Real market availability
        # is established by exchangeInfo plus a successfully parsed depth book.
        market_ok = (
            "depth_status" in results and 200 <= results["depth_status"] < 400
            and "mid_price" in results
            and bool(results.get("bids")) and bool(results.get("asks"))
        )
        # No documented public REST candle/ticker feed is available.
        # Keep all technical signals disabled until a verified trade-stream
        # candle builder is implemented and tested.
        self.latest_technical_analysis = None
        self.latest_market_price = results.get("mid_price") if market_ok else None
        self.analysis_signal.text = fa(
            "تحلیل تکنیکال غیرفعال است؛ API عمومی مستندشده تبدیل کندل ارائه نمی‌کند."
        )
        self.analysis_metrics.text = "No verified candle feed; midpoint is not a candle close"

        if market_ok:
            # Switch to Roboto only for actual ASCII numeric values.
            for value_label in (self.price_value, self.bid_value, self.ask_value):
                value_label.font_name = NUMERIC_FONT_NAME
            self.price_value.text = format_market_value(results["mid_price"])
            self.bid_value.text = format_market_value(results["best_bid"])
            self.ask_value.text = format_market_value(results["best_ask"])
        else:
            # Persian failure/placeholder text must never be rendered with Roboto.
            for value_label in (self.price_value, self.bid_value, self.ask_value):
                value_label.font_name = FONT_NAME
            self.price_value.text = fa("دریافت نشد")
            self.bid_value.text = "—"
            self.ask_value.text = "—"

        # Render valid depth data independently from website/ping status.
        # A parsed order book remains visible if an unrelated check fails.
        book_ok = bool(results.get("bids")) and bool(results.get("asks"))
        for row_buttons, levels in ((self.bid_rows, results.get("bids", [])),
                                    (self.ask_rows, results.get("asks", []))):
            for index, row_button in enumerate(row_buttons):
                if book_ok and index < len(levels):
                    level_price, level_qty = levels[index]
                    row_button.text = "{}       {}".format(
                        format_market_value(level_price), format_market_value(level_qty)
                    )
                    row_button.disabled = False
                    row_button.background_color = (0.10, 0.18, 0.20, 1) if row_buttons is self.bid_rows else (0.22, 0.13, 0.13, 1)
                else:
                    row_button.text = "--       --"
                    row_button.disabled = True
                    row_button.background_color = (0.10, 0.13, 0.18, 1)

        if market_ok:
            self.connection.text = fa("اتصال API بازار و دریافت دفتر سفارش برقرار است")
            self.connection.color = (0.35, 0.9, 0.55, 1)
            message = (
                "وضعیت سایت: {}\nپینگ بازار: {}\nاطلاعات بازار: {}\n"
                "دفتر سفارش: کد {}\nنماد معاملاتی: {}\n"
                "بهترین خرید: {}\nبهترین فروش: {}\n"
                "قیمت میانی تقریبی: {}"
            ).format(website_status, results.get("market_ping", "ناموفق؛ غیرمسدودکننده"),
                     results.get("market_info", "ناموفق؛ نماد انتخاب‌شده استفاده شد"),
                     results["depth_status"], results.get("market_symbol", "نامشخص"),
                     format_market_value(results["best_bid"]),
                     format_market_value(results["best_ask"]),
                     format_market_value(results["mid_price"]))
            popup_title = "دریافت داده بازار موفق"
        else:
            self.connection.text = fa("دریافت کامل داده بازار برقرار نشد")
            self.connection.color = (1, 0.55, 0.4, 1)
            message = "سایت: {}\nپینگ بازار: {}\nاطلاعات بازار: {}\nدفتر سفارش: {}\nجزئیات: {}".format(
                results.get("website", results.get("website_error", "ناموفق")),
                results.get("market_ping", "ناموفق (بررسی سلامت؛ غیرمسدودکننده)"),
                results.get("market_info", "ناموفق"),
                results.get("depth_status", "ناموفق"),
                results.get("market_error", results.get("website_error", "پاسخ کامل دریافت نشد")))
            popup_title = "گزارش اتصال"

        # Keep the main-page summary short. The detailed report belongs in
        # the popup; long mixed Persian/ASCII diagnostics clipped and
        # overlapped the safety notice on small screens.
        if market_ok and book_ok:
            self.analysis.text = fa(
                "تصویر فعلی دفتر سفارش دریافت شد.\n"
                "قیمت‌ها مربوط به همین پاسخ API هستند، نه جریان معاملات لحظه‌ای.\n"
                "گزارش کامل اتصال در پنجره جزئیات نمایش داده می‌شود."
            )
        else:
            self.analysis.text = fa(
                "دریافت کامل اطلاعات بازار موفق نبود.\n"
                "دفتر سفارش ممکن است به‌روزرسانی نشده باشد.\n"
                "برای دیدن علت، گزارش جزئیات را بررسی کنید."
            )

        body = BoxLayout(orientation="vertical", padding=dp(12), spacing=dp(10))

        # Keep the Persian summary and technical diagnostics in one scrollable
        # report. The previous fixed 145dp summary clipped long Persian text
        # and let the ASCII diagnostic overlap it on smaller Android screens.
        report_scroll = ScrollView(do_scroll_x=False, size_hint=(1, 1))
        report_content = BoxLayout(orientation="vertical", spacing=dp(12),
                                   size_hint_y=None, padding=[0, dp(4), 0, dp(8)])
        report_content.bind(minimum_height=report_content.setter("height"))

        # Avoid Latin acronyms/tickers inside the Arabic-script font. The
        # technical endpoint details below remain ASCII and use Roboto.
        message = message.replace("API پینگ", "پینگ بازار")
        message = message.replace("نماد BTCUSDT", "نماد معاملاتی بیت‌کوین")
        message_label = Label(
            text=fa(message), font_name=FONT_NAME, markup=True, font_size=sp(15),
            halign="center", valign="middle", size_hint=(1, None),            text_size=(Window.width * 0.80, None)
        )
        message_label.bind(texture_size=lambda widget, size: setattr(widget, "height", size[1] + dp(20)))
        report_content.add_widget(message_label)

        # Technical diagnostics are ASCII-only and therefore rendered with Roboto.
        diagnostic_parts = []
        for key in ("depth_diagnostic", "ping_error", "market_info_error", "market_error"):
            value = results.get(key)
            if value:
                diagnostic_parts.append("{}: {}".format(key, str(value)))
        for key in ("depth_http", "depth_content_type", "depth_url"):
            value = results.get(key)
            if value:
                diagnostic_parts.append("{}: {}".format(key, str(value)))
        diagnostic_text = "\n\n".join(diagnostic_parts) or "No detailed API diagnostic was returned."
        diagnostic_label = Label(
            text=diagnostic_text[:3500], font_name=NUMERIC_FONT_NAME, font_size=sp(11),
            color=(0.82, 0.88, 0.95, 1), halign="left", valign="top",
            size_hint=(1, None), text_size=(Window.width * 0.80, None)
        )
        diagnostic_label.bind(texture_size=lambda widget, size: setattr(widget, "height", size[1] + dp(16)))
        report_content.add_widget(diagnostic_label)
        report_scroll.add_widget(report_content)
        body.add_widget(report_scroll)

        close_button = Button(markup=True, text=fa("متوجه شدم"), font_name=FONT_NAME, size_hint_y=None, height=dp(46))
        body.add_widget(close_button)
        popup = Popup(title=fa_plain(popup_title), title_font=FONT_NAME, content=body,
                      size_hint=(0.94, 0.78), auto_dismiss=False)
        close_button.bind(on_press=popup.dismiss)
        if not automatic_market_check:
            popup.open()
        if market_ok and book_ok and results.get("symbol_verified"):
            self._start_order_book_polling()
        elif automatic_market_check:
            # Retry transient network/TLS failures quietly. A user should not
            # have to tap the connection button after every app relaunch.
            self._schedule_automatic_market_check(delay=12.0, force=True)


    def open_diagnostics(self, instance):
        """Show an on-device health report and let the user copy it for support."""
        body = BoxLayout(orientation="vertical", padding=dp(12), spacing=dp(9))
        report_scroll = ScrollView(do_scroll_x=False)
        report = BoxLayout(orientation="vertical", spacing=dp(8), size_hint_y=None)
        report.bind(minimum_height=report.setter("height"))

        results = getattr(self, "last_diagnostic_results", {}) or {}
        font_status = "OK: " + str(FONT_PATH) if FONT_PATH else "MISSING: Persian font"
        latin_status = "OK: " + str(LATIN_FONT_PATH) if LATIN_FONT_PATH else "MISSING: Latin font"
        depth_status = "OK" if results.get("bids") and results.get("asks") else "NOT VERIFIED"
        coordinator_status = "UNAVAILABLE"
        paper_state_status = "NOT FOUND"
        paper_risk_lines = []
        try:
            session = getattr(self, "coordinator_session", None)
            if session is not None:
                coordinator_state = session.snapshot()
                coordinator_status = (
                    "halted={}; reason={!r}; pending_intents={}".format(
                        coordinator_state.get("halted"),
                        coordinator_state.get("halt_reason"),
                        len(coordinator_state.get("intents", {}))
                        if isinstance(coordinator_state.get("intents"), dict) else "INVALID"
                    )
                )
            elif getattr(self, "coordinator_session_error", None):
                coordinator_status = "ERROR: " + str(self.coordinator_session_error)[:180]
        except Exception as coordinator_exc:
            coordinator_status = "ERROR: {}: {}".format(
                type(coordinator_exc).__name__, str(coordinator_exc)[:140]
            )
        try:
            paper_path = os.path.join(self.user_data_dir, "paper-engine-state.json")
            if os.path.isfile(paper_path):
                with open(paper_path, "r", encoding="utf-8") as paper_file:
                    paper_state = json.load(paper_file)
                if isinstance(paper_state, dict):
                    paper_risk_lines = build_paper_risk_diagnostic_lines(paper_state)
                    paper_state_status = "halted={}; reason={!r}; detail={!r}; has_position={}; closed_trades={}".format(
                        paper_state.get("halted"), paper_state.get("halt_reason"),
                        paper_state.get("halt_detail"), paper_state.get("position") is not None,
                        len(paper_state.get("closed_trades", []))
                        if isinstance(paper_state.get("closed_trades"), list) else "INVALID"
                    )
                else:
                    paper_state_status = "ERROR: invalid JSON state shape"
        except Exception as paper_exc:
            paper_state_status = "ERROR: {}: {}".format(
                type(paper_exc).__name__, str(paper_exc)[:140]
            )
        try:
            credential_status = CredentialStore(
                os.path.join(self.user_data_dir, "account-credentials.enc")
            ).check_status()
            credential_status = (
                "OK: encrypted credentials decrypt successfully"
                if credential_status == "SAVED"
                else "NOT CONFIGURED: no saved credentials"
            )
        except Exception as credential_exc:
            credential_status = "ERROR: " + type(credential_exc).__name__
        lines = [
            "مرکز عیب‌یابی برنامه",
            "نسخه برنامه: " + APP_VERSION,
            "سیستم: Android / Kivy",
            "فونت فارسی: " + font_status,
            "فونت لاتین: " + latin_status,
            "وضعیت بارگذاری فونت: " + (FONT_LOAD_ERROR or "OK"),
            "آزمایش راست‌به‌چپ: " + rtl_runtime_status(),
            "نماد انتخاب‌شده: " + str(self.current_symbol),
            "دفتر سفارش: " + depth_status,
            "هدف به‌روزرسانی دفتر سفارش: هر ۲ ثانیه؛ درخواست هم‌زمان تکراری اجرا نمی‌شود",
            "ثبت‌های موفق خودکار دفتر سفارش: " + str(getattr(self, "orderbook_update_count", 0)),
            "نمونه‌های نگهداری‌شده قیمت: " + str(len(getattr(self, "orderbook_price_history", []))),
            "آخرین ثبت موفق دفتر سفارش: " + str(getattr(self, "orderbook_last_success_at", "هنوز ثبت نشده")),
            "آخرین خطای دریافت خودکار دفتر سفارش: " + str(getattr(self, "orderbook_last_error", "") or "ندارد")[:180],
            "تعداد ردیف خرید: " + str(len(results.get("bids", []))),
            "تعداد ردیف فروش: " + str(len(results.get("asks", []))),
            "رشته پس‌زمینه معامله‌گر: " + build_worker_status_line(self),
            "وضعیت پایدار هماهنگ‌کننده: " + coordinator_status,
            "وضعیت پایدار موتور آزمایشی: " + paper_state_status,
            "آخرین وضعیت موتور: " + str(getattr(self, "auto_worker_status", "هنوز گزارشی از موتور ثبت نشده"))[:240],
            "زمان آخرین وضعیت موتور: " + str(getattr(self, "auto_worker_status_time", "نامشخص")),
            "آخرین بررسی اتصال: " + str(getattr(self, "last_diagnostic_time", "نامشخص")),
            "وضعیت کلید امن API: " + credential_status,
            "آزمایش مسیر بازیابی کندل: " + str(getattr(self, "history_probe_status", "هنوز اجرا نشده؛ فقط با درخواست دستی اجرا می‌شود"))[:240],
            "اتصال سایه‌ای سرور: " + self._worker_shadow_diagnostic_line(),
        ]
        lines.extend(paper_risk_lines)
        lines.extend(build_engine_health_report_lines(self))
        lines.extend(build_orderbook_health_report_lines(self))
        for key in ("website", "market_ping", "ping_error", "market_info", "depth_status",
                    "depth_http", "depth_content_type", "market_symbol",
                    "depth_diagnostic", "market_error", "analysis_error", "summary_error"):
            if key in results:
                lines.append("{}: {}".format(key, str(results[key])[:260]))
        if not results:
            lines.append("هنوز گزارش اتصال ثبت نشده است؛ ابتدا بررسی اتصال را اجرا کنید.")
        report_text = "\n".join(lines)

        # Render each Persian field name and its Latin/numeric value separately.
        # A single mixed-direction Label can select the Arabic font for ASCII
        # text too, producing tofu rectangles on some Android/Kivy devices.
        def render_report(extra_text=""):
            report.clear_widgets()
            display_lines = list(lines)
            if extra_text:
                display_lines.append(extra_text)
            for line in display_lines:
                if ": " in line:
                    field_name, field_value = line.split(": ", 1)
                    field_label = Label(
                        text=fa(field_name), font_name=FONT_NAME, markup=True,
                        font_size=sp(12), size_hint=(1, None),
                        text_size=(Window.width * 0.82, None),
                        halign="center", valign="middle",
                        color=(0.45, 0.78, 1, 1)
                    )
                    field_label.bind(texture_size=lambda widget, size: setattr(widget, "height", size[1] + dp(5)))
                    report.add_widget(field_label)
                    value_label = Label(
                        text=fa(field_value), font_name=font_for_text(field_value), markup=True,
                        font_size=sp(12), size_hint=(1, None),
                        text_size=(Window.width * 0.82, None),
                        halign="center", valign="middle",
                        color=(0.9, 0.94, 1, 1)
                    )
                    value_label.bind(texture_size=lambda widget, size: setattr(widget, "height", size[1] + dp(7)))
                    report.add_widget(value_label)
                else:
                    line_label = Label(
                        text=fa(line), font_name=font_for_text(line), markup=True,
                        font_size=sp(13), size_hint=(1, None),
                        text_size=(Window.width * 0.82, None),
                        halign="center", valign="middle",
                        color=(0.9, 0.94, 1, 1)
                    )
                    line_label.bind(texture_size=lambda widget, size: setattr(widget, "height", size[1] + dp(8)))
                    report.add_widget(line_label)

        report_text_state = {"value": "\n".join(lines)}
        render_report()
        report_scroll.add_widget(report)
        body.add_widget(report_scroll)

        history_probe_button = Button(
            markup=True, text=fa("آزمایش مسیر بازیابی کندل (فقط خواندنی)"),
            font_name=FONT_NAME, size_hint_y=None, height=dp(44),
        )
        body.add_widget(history_probe_button)

        actions = BoxLayout(orientation="horizontal", spacing=dp(8),
                            size_hint_y=None, height=dp(46))
        copy_button = Button(markup=True, text=fa("کپی گزارش"), font_name=FONT_NAME)
        check_button = Button(markup=True, text=fa("آزمایش دوباره"), font_name=FONT_NAME)
        close_button = Button(markup=True, text=fa("بستن"), font_name=FONT_NAME)
        actions.add_widget(copy_button)
        actions.add_widget(check_button)
        actions.add_widget(close_button)
        body.add_widget(actions)
        popup = Popup(title=fa_plain("مرکز عیب‌یابی"), title_font=FONT_NAME,
                      content=body, size_hint=(0.96, 0.82))
        def refresh_history_probe_line(value):
            prefix = "آزمایش مسیر بازیابی کندل: "
            replacement = prefix + str(value)[:240]
            for index, line in enumerate(lines):
                if line.startswith(prefix):
                    lines[index] = replacement
                    break
            else:
                lines.append(replacement)
            report_text_state["value"] = "\n".join(lines)
            render_report()

        def finish_history_probe(value):
            self.history_probe_status = value
            refresh_history_probe_line(value)
            history_probe_button.disabled = False
            history_probe_button.text = fa("آزمایش دوباره مسیر بازیابی کندل")

        def start_history_probe(_button):
            running = getattr(self, "history_probe_thread", None)
            if running is not None and running.is_alive():
                refresh_history_probe_line("آزمایش قبلی هنوز در حال اجراست.")
                return
            history_probe_button.disabled = True
            history_probe_button.text = fa("در حال آزمایش مسیرهای عمومی...")
            refresh_history_probe_line("در حال بررسی دستی؛ فقط درخواست GET عمومی، بدون کلید و بدون سفارش.")

            def worker():
                try:
                    from tabdeal_candle_endpoint_probe import probe
                    result = probe(timeout=3)
                    rows = result.get("results", []) if isinstance(result, dict) else []
                    valid_candles = sum(1 for item in rows if item.get("valid") and item.get("kind") == "candle")
                    valid_trades = sum(1 for item in rows if item.get("valid") and item.get("kind") == "trades")
                    counts = {}
                    for item in rows:
                        code = str(item.get("http_status") or item.get("detail") or "unknown")
                        counts[code] = counts.get(code, 0) + 1
                    tls_failed = any(
                        "CERTIFICATE_VERIFY_FAILED" in str(item.get("detail", "")).upper()
                        for item in rows
                    )
                    not_found_only = bool(rows) and all(
                        item.get("http_status") == 404 for item in rows
                    )
                    if valid_candles:
                        outcome = "کندل تاریخی معتبر پیدا شد: {} مورد؛ پیش از استفاده نیازمند ممیزی جداگانه است.".format(valid_candles)
                    elif valid_trades:
                        outcome = "ردیف معامله عمومی معتبر پیدا شد: {} مورد؛ منبع کندل هنوز تأیید نشده است.".format(valid_trades)
                    elif tls_failed:
                        outcome = "اعتبارسنجی گواهی TLS ناموفق بود؛ درباره وجود مسیر تاریخچه نمی‌توان نتیجه گرفت."
                    elif not_found_only:
                        outcome = "تمام مسیرهای بررسی‌شده پاسخ 404 دادند؛ API عمومی تاریخچه تأیید نشد."
                    else:
                        outcome = "هیچ مسیر تاریخچه معتبری تأیید نشد."
                    outcome += " بررسی: {}؛ پاسخ‌ها: {}؛ سفارش واقعی: غیرفعال.".format(
                        len(rows), ", ".join("{}×{}".format(key, value) for key, value in sorted(counts.items()))[:100]
                    )
                except Exception as exc:
                    outcome = "آزمایش ناموفق: {}: {}".format(type(exc).__name__, str(exc)[:120])
                Clock.schedule_once(lambda _dt, value=outcome: finish_history_probe(value), 0)

            self.history_probe_thread = threading.Thread(
                target=worker, name="tabdeal-history-probe", daemon=True
            )
            self.history_probe_thread.start()

        def copy_report(_button):
            try:
                Clipboard.copy(report_text_state["value"])
                render_report("گزارش کپی شد؛ آن را در گفتگو جای‌گذاری کنید.")
            except Exception as exc:
                render_report("کپی گزارش انجام نشد: " + str(exc)[:100])
        def rerun(_button):
            popup.dismiss()
            self.show_status(self.check_button)
        copy_button.bind(on_press=copy_report)
        history_probe_button.bind(on_press=start_history_probe)
        check_button.bind(on_press=rerun)
        close_button.bind(on_press=popup.dismiss)
        popup.open()

    def open_multi_market_scan(self, instance):
        """Open a read-only scan of every active USDT futures order book."""
        body = BoxLayout(orientation="vertical", padding=dp(12), spacing=dp(8))
        scroll = ScrollView(do_scroll_x=False)
        self.multi_scan_status_label = Label(
            text=assistant_rtl_text(
                "اسکن بازار فقط دفتر سفارش نمادهای فعال را می‌خواند. "
                "از این داده‌ها سیگنال تکنیکال یا معامله ساخته نمی‌شود. "
                "برای شروع، دکمه اسکن را بزنید."
            ),
            font_name=FONT_NAME, font_size=sp(13), markup=False,
            base_direction="ltr", text_language="ar",
            size_hint=(1, None), height=dp(360),
            halign="center", valign="top",
            text_size=(Window.width - dp(60), None),
            color=(0.88, 0.92, 0.98, 1),
        )
        self.multi_scan_status_label.bind(
            texture_size=lambda widget, size: setattr(widget, "height", max(dp(360), size[1] + dp(24)))
        )
        scroll.add_widget(self.multi_scan_status_label)
        body.add_widget(scroll)
        controls = BoxLayout(orientation="horizontal", spacing=dp(8),
                             size_hint_y=None, height=dp(48))
        scan_button = Button(markup=True, text=fa("شروع اسکن"), font_name=FONT_NAME)
        close_button = Button(markup=True, text=fa("بستن"), font_name=FONT_NAME)
        controls.add_widget(scan_button)
        controls.add_widget(close_button)
        body.add_widget(controls)
        popup = Popup(title=fa_plain("اسکن چندنمادی بازار"),
                      title_font=FONT_NAME, content=body,
                      size_hint=(0.96, 0.82), auto_dismiss=False)
        self.multi_scan_popup = popup
        scan_button.bind(on_press=lambda _button: self.start_multi_market_scan())
        close_button.bind(on_press=popup.dismiss)
        popup.open()

    def _set_multi_scan_status(self, message):
        label = getattr(self, "multi_scan_status_label", None)
        if label is not None:
            label.text = assistant_rtl_text(message)
            label.font_name = FONT_NAME
            label.base_direction = "ltr"
            label.text_language = "ar"

    def start_multi_market_scan(self):
        """Run a bounded, read-only order-book scan off the UI thread."""
        if self.multi_scan_thread is not None and self.multi_scan_thread.is_alive():
            self._set_multi_scan_status("اسکن قبلی هنوز در حال اجراست؛ لطفاً صبر کنید.")
            return
        self._set_multi_scan_status(
            "در حال دریافت فهرست نمادهای فعال و دفتر سفارش آن‌ها... "
            "حداکثر ۴ درخواست هم‌زمان؛ هیچ سفارش واقعی ارسال نمی‌شود."
        )
        self.multi_scan_thread = threading.Thread(
            target=self._multi_market_scan_worker, daemon=True
        )
        self.multi_scan_thread.start()

    def _multi_market_scan_worker(self):
        try:
            result = scan_market_universe(max_workers=4)
            lines = [
                "گزارش اسکن چندنمادی بازار",
                "نمادهای فعال: {} | دفتر سفارش موفق: {} | خطا: {}".format(
                    result["active_count"], result["success_count"], result["error_count"]
                ),
                "نوع داده: تصویر لحظه‌ای دفتر سفارش؛ نه کندل تاریخی.",
                "سیگنال تکنیکال: غیرفعال برای این اسکن.",
                "معامله واقعی: غیرفعال؛ هیچ سفارشی ارسال نشده است.",
                "",
                "کمترین اختلاف خرید و فروش:",
            ]
            for item in result["snapshots"][:12]:
                lines.append(
                    "{} | bid {} | ask {} | spread {:.4f}%".format(
                        item["symbol"], item["best_bid"], item["best_ask"],
                        item["spread_pct"]
                    )
                )
            if result["errors"]:
                lines.extend(["", "نمونه خطاها:"])
                for item in result["errors"][:5]:
                    lines.append("{}: {}".format(item["symbol"], item["error"]))
            message = "\n".join(lines)
        except Exception as exc:
            message = "اسکن انجام نشد: {}: {}".format(
                type(exc).__name__, str(exc)[:220]
            )
        Clock.schedule_once(
            lambda _dt, value=message: self._set_multi_scan_status(value), 0
        )

    def open_auto_trader(self, instance):
        """Show an explicitly paper-only live-trade simulation controller."""
        body = BoxLayout(orientation="vertical", padding=dp(14), spacing=dp(10))
        symbol = self.current_symbol
        initial_status = (
            "شبیه‌ساز فقط برای نماد انتخاب‌شده کار می‌کند: " + symbol + "\n"
            "نمودار خطی با هر معامله معتبر به‌صورت زنده به‌روزرسانی می‌شود؛ برای دیدن نمودار نیازی به بسته‌شدن کندل نیست.\n"
            "تحلیل اندیکاتوری و ورود آزمایشی همچنان به ۲۳ کندل بسته و پیوسته نیاز دارد؛ تاریخچه معتبر در صورت دسترسی بازیابی می‌شود.\n"
            "نمودار زنده به‌تنهایی سیگنال یا مجوز معامله نیست. هیچ سفارش واقعی ارسال نمی‌شود."
        )
        # Shape Persian text once; keep Kivy's bidi direction LTR to avoid
        # a second RTL reorder in this popup on Android.
        self.auto_status_label = Label(
            text=assistant_rtl_text(initial_status),
            font_name=FONT_NAME,
            font_size=sp(13),
            markup=False,
            base_direction="ltr",
            text_language="ar",
            size_hint=(1, None),
            height=dp(160),
            halign="center",
            valign="middle",
            text_size=(Window.width - dp(56), None),
            color=(1, 0.82, 0.48, 1),
        )
        self.auto_status_label.bind(
            texture_size=lambda widget, size: setattr(widget, "height", max(dp(160), size[1] + dp(20)))
        )
        status_scroll = ScrollView(do_scroll_x=False, bar_width=dp(4),
                                   size_hint_y=None, height=dp(142))
        status_scroll.add_widget(self.auto_status_label)
        body.add_widget(status_scroll)
        body.add_widget(self.make_label("نمودار زنده قیمت (آخرین ۱۲۰ معامله)",
                                         size=13, height=dp(28),
                                         color=(0.35, 0.82, 1, 1)))
        self.live_price_label = self.make_label(
            "قیمت زنده: در انتظار اولین معامله معتبر", size=13, height=dp(28))
        self.live_price_chart = LivePriceChart(size_hint_y=None, height=dp(150))
        body.add_widget(self.live_price_label)
        body.add_widget(self.live_price_chart)
        history_button = Button(
            markup=True, text=fa("مشاهده تاریخچه معاملات انجام‌شده"),
            font_name=FONT_NAME, size_hint_y=None, height=dp(44),
            background_normal="", background_color=(0.12, 0.34, 0.42, 1),
        )
        history_button.bind(on_press=lambda _button: self.open_paper_trade_history())
        body.add_widget(history_button)
        rearm_button = Button(
            markup=True, text=fa("بازنشانی قفل توقف اضطراری"),
            font_name=FONT_NAME, size_hint_y=None, height=dp(42),
        )
        rearm_button.bind(on_press=lambda _button: self.request_rearm_paper_runner())
        body.add_widget(rearm_button)
        data_controls = BoxLayout(orientation="horizontal", spacing=dp(7),
                                  size_hint_y=None, height=dp(42))
        data_start_button = Button(
            markup=True, text=fa("شروع پایش فقط داده"), font_name=FONT_NAME,
            background_normal="", background_color=(0.10, 0.38, 0.34, 1),
        )
        data_stop_button = Button(
            markup=True, text=fa("توقف پایش داده"), font_name=FONT_NAME,
        )
        data_controls.add_widget(data_start_button)
        data_controls.add_widget(data_stop_button)
        body.add_widget(data_controls)
        controls = BoxLayout(orientation="horizontal", spacing=dp(7),
                             size_hint_y=None, height=dp(48))
        start_button = Button(markup=True, text=fa("شروع آزمایش"), font_name=FONT_NAME)
        stop_button = Button(markup=True, text=fa("توقف اضطراری"), font_name=FONT_NAME,
                             background_normal="", background_color=(0.58, 0.16, 0.16, 1))
        close_button = Button(markup=True, text=fa("بستن"), font_name=FONT_NAME)
        controls.add_widget(start_button)
        controls.add_widget(stop_button)
        controls.add_widget(close_button)
        body.add_widget(controls)
        popup = Popup(title=fa_plain("معامله‌گر آزمایشی زنده"),
                      title_font=FONT_NAME, content=body,
                      size_hint=(0.96, 0.78), auto_dismiss=False)
        self.auto_popup = popup
        start_button.bind(on_press=lambda _button: self.start_auto_paper_trader())
        stop_button.bind(on_press=lambda _button: self.stop_auto_paper_trader())
        data_start_button.bind(on_press=lambda _button: self.start_read_only_market_data())
        data_stop_button.bind(on_press=lambda _button: self.stop_read_only_market_data())
        close_button.bind(on_press=popup.dismiss)
        popup.open()
        if not getattr(self, "runtime_lock_ready", False):
            detail = getattr(self, "runtime_lock_error", None) or "قفل اجرا برقرار نیست."
            self.update_auto_status("شروع شبیه‌ساز مسدود شد؛ قفل ایمنی حافظه داخلی برقرار نشد. " + detail)
        elif (getattr(self, "auto_trader_thread", None) is not None
              and self.auto_trader_thread.is_alive()):
            # Preserve the actual startup/stream phase instead of replacing it
            # with a generic lock-ready message when the operator opens the panel.
            self.update_auto_status(getattr(
                self, "auto_worker_status",
                "شبیه‌ساز آزمایشی در حال اجراست؛ سفارش واقعی ارسال نمی‌شود."
            ))
        else:
            self.update_auto_status("قفل انحصاری اجرای برنامه در حافظه داخلی برقرار است؛ شبیه‌ساز فقط آزمایشی است و سفارش واقعی ارسال نمی‌کند.")

    def start_read_only_market_data(self):
        """Start public collection and persist read-only or paused-position monitor mode."""
        symbol = str(getattr(self, "current_symbol", "BTC_USDT")).upper()
        if symbol != "BTC_USDT":
            self.update_auto_status("سرور کندل فعلاً فقط BTC_USDT را پشتیبانی می‌کند؛ منبع محلی یا WebSocket گوشی استفاده نخواهد شد.")
            return
        intent_path = os.path.join(self.user_data_dir, "market-monitor-intent.json")
        intent_warning = ""

        def persist_intent(mode):
            nonlocal intent_warning
            try:
                save_market_monitor_intent(intent_path, symbol, mode=mode)
            except Exception as exc:
                intent_warning = (
                    " ذخیرهٔ وضعیت پایش ناموفق بود: "
                    + type(exc).__name__ + "."
                )

        paper_thread = getattr(self, "auto_trader_thread", None)
        if paper_thread is not None and paper_thread.is_alive():
            paper_stop_event = getattr(self, "auto_stop_event", None)
            if paper_stop_event is None or paper_stop_event.is_set():
                self.update_auto_status(
                    "رشتهٔ موتور قبلی هنوز در حال توقف است؛ برای جلوگیری از اتصال تکراری، "
                    "پایش داده تا خروج کامل آن شروع نمی‌شود."
                )
                return
            paper_health = getattr(self, "auto_health", {})
            paper_phase = (
                paper_health.get("worker_phase")
                if isinstance(paper_health, dict) else None
            )
            if paper_phase in ("stopping", "stopped", "halted_by_safety", "worker_crashed"):
                self.update_auto_status(
                    "رشتهٔ موتور در وضعیت پایان یا توقف ایمنی است؛ ابتدا باید خروج آن کامل شود."
                )
                return
            # Reuse the already-open public market stream. The paper engine's
            # pause flag blocks new entries while preserving tick-based risk
            # management and any existing simulated position.
            engine = getattr(self, "auto_engine", None)
            if engine is None:
                self.update_auto_status(
                    "پایش فقط داده فعال نشد؛ برای جلوگیری از اتصال تکراری، "
                    "اتصال موجود دست‌نخورده ماند. وضعیت موتور برای قفل ورودهای جدید در دسترس نیست."
                )
                return
            if getattr(engine, "halted", False) is True and getattr(
                    engine, "halt_reason", None) != "DATA_GAP":
                self.update_auto_status(
                    "موتور دارای قفل ایمنی است؛ پایش مشترک بدون بازآماده‌سازی مجاز شروع نمی‌شود."
                )
                return
            try:
                engine.set_entries_paused(True)
                self._persist_paper_engine_state(engine)
            except Exception as exc:
                self.update_auto_status(
                    "فعال‌سازی حالت فقط داده ناموفق بود؛ اتصال موجود حفظ شد: "
                    + type(exc).__name__
                )
                return
            persist_intent("paper_monitor")
            self.read_only_shared_stream_mode = True
            self.update_auto_status(
                "پایش فقط داده فعال شد؛ از همان اتصال بازار استفاده می‌شود و "
                "اتصال تکراری ساخته نشد. ورود معاملات آزمایشی جدید قفل است؛ "
                "مدیریت حد ضرر و خروج موقعیت باز ادامه دارد. برای بازگشت به "
                "معامله آزمایشی، دکمه «شروع آزمایش» را بزنید."
                + intent_warning
            )
            return
        thread = getattr(self, "read_only_market_data_thread", None)
        if thread is not None and thread.is_alive():
            worker = getattr(self, "read_only_market_data_worker", None)
            worker_stop_event = getattr(worker, "stop_event", None) if worker is not None else None
            worker_phase = None
            try:
                snapshot = worker.status() if worker is not None else {}
                if isinstance(snapshot, dict):
                    worker_phase = snapshot.get("worker_phase")
            except Exception:
                worker_phase = "unknown"
            if (
                worker_stop_event is None
                or worker_stop_event.is_set()
                or worker_phase in ("stopping", "stopped", "unavailable", "stop_timeout")
            ):
                self.update_auto_status(
                    "رشتهٔ پایش قبلی هنوز در حال خروج است؛ برای جلوگیری از WebSocket تکراری، "
                    "تا پایان توقف آن صبر کنید."
                )
                return
            persist_intent("read_only")
            self.update_auto_status(
                "پایش فقط داده از قبل فعال است؛ اتصال موجود حفظ شد و هیچ معامله‌ای اجرا نمی‌شود."
                + intent_warning
            )
            return
        previous_builder = getattr(self, "auto_candle_builder", None)
        builder = (
            previous_builder if getattr(previous_builder, "symbol", None) == symbol
            else TradeCandleBuilder(symbol, max_candles=2000)
        )
        # No local cache or SQLite archive is imported. The Worker is the sole
        # source of closed history and the current forming candle.
        cache_import_note = " منبع تاریخچه: فقط سرور؛ کش و آرشیو محلی برای تحلیل خوانده نمی‌شود."
        def report_health(snapshot):
            # Health callbacks originate on the socket thread. Kivy may execute
            # scheduled callbacks later, after newer candle state has arrived.
            # Read the shared builder at UI-publication time instead of rendering
            # a stale callback snapshot that can disagree with per-symbol health.
            def publish_current_health(_dt):
                if getattr(self, "read_only_market_data_worker", None) is not worker:
                    return
                try:
                    with worker._lock:
                        live_builder = builder.status()
                except Exception:
                    live_builder = {}
                phase = snapshot.get("worker_phase", "running")
                exit_reason = str(snapshot.get("worker_exit_reason") or "—")[:80]
                count = live_builder.get("closed_candles", snapshot.get("closed_candles", 0))
                analysis_count = live_builder.get(
                    "usable_closed_candles",
                    live_builder.get(
                        "contiguous_closed_candles",
                        snapshot.get("builder_analysis_usable_closed_candles", 0),
                    ),
                )
                analysis_required = live_builder.get(
                    "analysis_required_candles",
                    snapshot.get("builder_analysis_required_candles", 23),
                )
                builder_ready = bool(live_builder.get("ready", snapshot.get("builder_ready", False)))
                blocker_codes = live_builder.get(
                    "ready_blockers", snapshot.get("builder_ready_blockers", [])
                )
                blocker_labels = {
                    "insufficient_contiguous_closed_candles": "۲۳ کندل کامل و پیوسته هنوز تکمیل نشده",
                    "missing_forming_candle": "در انتظار اولین معامله و تشکیل کندل جاری",
                    "forming_candle_not_adjacent": "کندل جاری به تاریخچه متصل نیست",
                    "first_partial_candle_pending": "در انتظار بسته‌شدن کندل ناقص آغاز نشست",
                    "reconnect_continuity_check_pending": "در حال بررسی پیوستگی پس از اتصال مجدد",
                    "reconnect_warmup_pending": "در حال ساخت تاریخچه تازه پس از اتصال مجدد",
                }
                blocker_label = "؛ ".join(
                    blocker_labels.get(code, str(code)) for code in blocker_codes
                ) or "بدون مانع ثبت‌شده"
                restored = snapshot.get("startup_restored_closed_candles")
                restored_label = "--" if restored is None else str(restored)
                durable = snapshot.get("durable_candle_count", 0)
                session_started = snapshot.get("worker_started_at_ms", 0)
                reconnects = live_builder.get(
                    "reconnect_count", snapshot.get("builder_reconnect_count", 0)
                )
                gaps = live_builder.get("gaps", snapshot.get("builder_gaps", 0))
                clears = live_builder.get(
                    "history_clear_count", snapshot.get("builder_history_clear_count", 0)
                )
                reset_reason = str(
                    live_builder.get("last_reset_reason")
                    or snapshot.get("builder_last_reset_reason") or "--"
                )[:52]
                clear_reason = str(
                    live_builder.get("last_history_clear_reason")
                    or snapshot.get("builder_last_history_clear_reason") or "--"
                )[:52]
                missing = live_builder.get(
                    "last_gap_missing_minutes",
                    snapshot.get("builder_last_gap_missing_minutes"),
                )
                missing_label = "--" if missing is None else str(missing)
                partials = live_builder.get(
                    "partial_buckets_discarded",
                    snapshot.get("builder_partial_buckets_discarded", 0),
                )
                received = snapshot.get("received_messages", 0)
                valid = snapshot.get("valid_market_trades", 0)
                connected = bool(snapshot.get("upstream_connected", False))
                message = (
                    "پایش فقط داده: {} | اتصال سرور: {} | کندل‌های بسته‌شده: {} | "
                    "قابل‌استفاده برای تحلیل: {}/{} | آمادگی: {} | مانع: {} | "
                    "بازیابی شروع نشست: {} | آرشیو دائمی: {} | شروع نشست: {} | "
                    "معاملات معتبر: {} از پیام‌های {} | reconnect: {} | "
                    "شکاف‌ها: {} | پاک‌سازی تاریخچه: {} | دقیقه ازدست‌رفته: {} | "
                    "کندل ناقص حذف‌شده: {} | علت آخرین reset: {} | علت پاک‌سازی: {} | "
                    "علت توقف کارگر: {}. معامله و سفارش واقعی غیرفعال است."
                ).format(
                    symbol, "متصل" if connected else phase, count,
                    analysis_count, analysis_required,
                    "آماده" if builder_ready else "در حال تکمیل", blocker_label,
                    restored_label, durable, session_started, valid, received,
                    reconnects, gaps, clears, missing_label, partials,
                    reset_reason, clear_reason, exit_reason,
                )
                self.update_auto_status(message)

            Clock.schedule_once(publish_current_health, 0)

        worker = ServerCandleFeed(
            symbol, builder=builder, on_health=report_health,
        )
        # The server feed and paper engine share one in-memory builder. It is
        # populated only after a fully validated Worker snapshot is received.
        worker.sync_builder_snapshot()
        self.read_only_market_data_worker = worker
        self.auto_candle_builder = builder
        self.auto_candle_archive_path = None
        self.auto_candle_cache_path = None
        from market_stream_lease import run_worker_with_market_stream_lease
        market_stream_lock = os.path.join(self.user_data_dir, "market-stream.lock")
        thread = threading.Thread(
            target=run_worker_with_market_stream_lease,
            args=(worker, market_stream_lock),
            name="ReadOnlyMarketData-" + symbol,
            daemon=True,
        )
        self.read_only_market_data_thread = thread
        persist_intent("read_only")
        thread.start()
        keepalive_started = self._start_background_market_service()
        message = (
            "پایش فقط داده برای {} شروع شد. قفل معاملات دست‌نخورده است؛ "
            "قیمت و کندل‌ها فقط از سرور دریافت می‌شوند؛ هیچ اتصال مستقیم بازار روی گوشی باز نمی‌شود."
        ).format(symbol)
        if not keepalive_started:
            message += (
                " سرویس نگهدارنده پس‌زمینه فعال نشد؛ پایداری دریافت داده هنگام "
                "خاموشی صفحه تضمین‌شده نیست: "
                + str(getattr(self, "_background_service_error", "unknown"))
            )
        self.update_auto_status(message + cache_import_note + intent_warning)

    def stop_read_only_market_data(self, timeout=3.0, reason="manual_stop"):
        """Stop independent collection, or retain a shared stream needed for position protection."""
        intent_path = os.path.join(self.user_data_dir, "market-monitor-intent.json")
        paper_thread = getattr(self, "auto_trader_thread", None)
        if paper_thread is not None and paper_thread.is_alive() and getattr(
                self, "read_only_shared_stream_mode", False):
            # The shared socket may be managing an open paper position. Never
            # close it from this button because that could remove tick protection.
            # Keep the persisted mode read-only and keep entries paused.
            self.read_only_shared_stream_mode = True
            try:
                save_market_monitor_intent(
                    intent_path, str(getattr(self, "current_symbol", "BTC_USDT")).upper(),
                    mode="paper_monitor",
                )
            except Exception:
                pass
            self.update_auto_status(
                "پایش داده از اتصال مشترک استفاده می‌کند و برای حفظ دریافت قیمت و "
                "حفاظت موقعیت احتمالی، اتصال ادامه دارد. ورودهای جدید همچنان قفل "
                "می‌ماند؛ برای فعال‌کردن دوباره ورود آزمایشی، «شروع آزمایش» را بزنید."
            )
            return False
        worker = getattr(self, "read_only_market_data_worker", None)
        thread = getattr(self, "read_only_market_data_thread", None)
        if worker is None or thread is None:
            try:
                save_market_monitor_intent(
                    intent_path, str(getattr(self, "current_symbol", "BTC_USDT")).upper(),
                    mode="stopped",
                )
            except Exception:
                pass
            self.update_auto_status("پایش فقط داده در حال اجرا نیست؛ توقف صریح ذخیره شد.")
            return True
        worker.stop(reason=reason)
        if thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=max(0.0, float(timeout)))
        stopped = not thread.is_alive()
        if stopped:
            try:
                save_market_monitor_intent(
                    intent_path, str(getattr(self, "current_symbol", "BTC_USDT")).upper(),
                    mode="stopped",
                )
            except Exception:
                pass
        paper_thread = getattr(self, "auto_trader_thread", None)
        if stopped and (paper_thread is None or not paper_thread.is_alive()):
            self._stop_background_market_service()
        self.update_auto_status(
            "پایش فقط داده متوقف شد؛ قفل ایمنی معاملات تغییری نکرد."
            if stopped else
            "درخواست توقف پایش فقط داده ارسال شد؛ خروج رشته هنوز کامل نشده است."
        )
        return stopped

    def _persist_paper_engine_state(self, engine):
        """Durably persist the latest paper-only snapshot under one writer lock."""
        # Snapshot creation must happen inside the same lock as the file write.
        # Otherwise an older snapshot could overwrite a newer concurrent update.
        from paper_engine_state_store import atomic_write_json
        with self._paper_state_lock:
            state_path = os.path.join(self.user_data_dir, "paper-engine-state.json")
            atomic_write_json(state_path, engine.export_state())

    def _schedule_rearmed_paper_runner(self):
        """Start paper mode after explicit operator confirmation."""
        Clock.schedule_once(lambda _dt: self.start_auto_paper_trader(), 0.5)

    def request_rearm_paper_runner(self):
        """Offer confirmed recovery for eligible emergency halts; preserve all risk stops."""
        guard = getattr(self, "runtime_guard", None)
        session = getattr(self, "coordinator_session", None)
        worker = getattr(self, "auto_trader_thread", None)
        if worker is not None and worker.is_alive():
            self.update_auto_status("بازآماده‌سازی رد شد؛ ابتدا باید رشته شبیه‌ساز کاملاً متوقف شود.")
            return
        if guard is None or not guard.held or session is None:
            self.update_auto_status("بازآماده‌سازی ممکن نیست؛ قفل اجرا یا نشست ایمنی در دسترس نیست.")
            return
        try:
            state = session.snapshot()
            coordinator_halted = state.get("halted") is True
            if coordinator_halted and state.get("halt_reason") != "operator emergency stop":
                self.update_auto_status("بازآماده‌سازی رد شد؛ توقف هماهنگ‌کننده از نوع توقف دستیِ قابل‌بازیابی نیست.")
                return
            if state.get("intents") != {}:
                self.update_auto_status("بازآماده‌سازی رد شد؛ درخواست آماده‌سازی معلق وجود دارد.")
                return
            # A worker-side failure can persist EMERGENCY_STOP in the paper
            # engine without setting the coordinator halt. Permit recovery only
            # after explicit confirmation, with no position and above MAX_LOSS.
            paper_state_path = os.path.join(self.user_data_dir, "paper-engine-state.json")
            paper_engine = None
            if os.path.isfile(paper_state_path):
                with open(paper_state_path, "r", encoding="utf-8") as state_file:
                    paper_engine = PaperTradingEngine.restore_state(json.load(state_file))
                if paper_engine.position is not None:
                    self.update_auto_status(
                        "بازآماده‌سازی رد شد؛ ابتدا باید موقعیت آزمایشی باز بسته شود."
                    )
                    return
                if paper_engine.halted:
                    if paper_engine.halt_reason == "DAILY_MAX_LOSS":
                        if not paper_engine.daily_reset_available():
                            self.update_auto_status(
                                "قفل زیان روزانه هنوز فعال است؛ بازآماده‌سازی فقط پس از شروع روز UTC بعدی ممکن است."
                            )
                            return
                    elif paper_engine.halt_reason not in ("EMERGENCY_STOP", "DATA_GAP"):
                        self.update_auto_status(
                            "بازآماده‌سازی رد شد؛ توقف قدیمی یا قفل ایمنی غیرقابل‌بازیابی است."
                        )
                        return
            paper_halted = paper_engine is not None and paper_engine.halted
            if not coordinator_halted and not paper_halted:
                self.update_auto_status("هیچ توقف قابل‌بازیابی فعالی وجود ندارد.")
                return
        except Exception as exc:
            # Keep the fail-closed behavior, but expose the concrete validation
            # reason so an operator can distinguish coordinator vs paper-state
            # corruption without weakening or bypassing either safety gate.
            detail = "{}: {}".format(type(exc).__name__, str(exc)[:180])
            self.update_auto_status(
                "خواندن وضعیت ایمنی ناموفق بود؛ قفل حفظ شد: " + detail
            )
            return

        body = BoxLayout(orientation="vertical", padding=dp(12), spacing=dp(10))
        if paper_engine is not None and paper_engine.halt_reason == "DAILY_MAX_LOSS":
            explanation = (
                "روز UTC جدید شروع شده و قفل زیان روزانه اکنون قابل بازبینی است.\n"
                "بازآماده‌سازی پس از بازنشانی روز UTC و بررسی سقف ثابت ۳ USDT انجام می‌شود.\n"
                "این مرحله موتور را روشن نمی‌کند؛ شروع فقط با دکمه جداگانه انجام می‌شود.\n"
                "سرمایه مجازی و تاریخچه حفظ می‌شوند؛ هیچ سفارش واقعی ارسال نمی‌شود."
            )
        else:
            explanation = (
                "این کار فقط توقف اضطراریِ قابل‌بازیابی موتور آزمایشی را پس از بررسی دوباره ایمنی بازآماده می‌کند.\n"
                "موقعیت باز، درخواست معلق یا توقف مبهم قابل بازنشانی نیست.\n"
                "سرمایه مجازی و تاریخچه حفظ می‌شوند؛ هیچ سفارش واقعی ارسال یا فعال نمی‌شود.\n"
                "پس از تأیید، موتور خاموش می‌ماند؛ برای اجرا باید جداگانه دکمه شروع را بزنید."
            )
        label = Label(
            text=assistant_rtl_text(explanation), font_name=FONT_NAME,
            base_direction="ltr", text_language="ar", halign="center",
            valign="middle", size_hint=(1, 1),
        )
        body.add_widget(label)
        buttons = BoxLayout(orientation="horizontal", spacing=dp(8),
                            size_hint_y=None, height=dp(46))
        confirm = Button(markup=True, text=fa("تأیید بازنشانی قفل"),
                         font_name=FONT_NAME)
        cancel = Button(markup=True, text=fa("انصراف"), font_name=FONT_NAME)
        buttons.add_widget(confirm)
        buttons.add_widget(cancel)
        body.add_widget(buttons)
        popup = Popup(title=fa_plain("تأیید بازنشانی قفل توقف"),
                      title_font=FONT_NAME, content=body,
                      size_hint=(0.94, 0.55), auto_dismiss=False)
        cancel.bind(on_press=popup.dismiss)

        def confirm_rearm(_button):
            current_worker = getattr(self, "auto_trader_thread", None)
            if current_worker is not None and current_worker.is_alive():
                self.update_auto_status("بازآماده‌سازی رد شد؛ رشته شبیه‌ساز هنوز فعال است.")
                popup.dismiss()
                return
            rearmed = False
            paper_rearmed = False
            try:
                # Re-read both durable states at confirmation time; the popup
                # may have remained open while another lifecycle event changed them.
                if not getattr(guard, "held", False):
                    raise RuntimeError("exclusive app runtime lock is not held")
                current_state = session.snapshot()
                if current_state.get("intents") != {}:
                    raise RuntimeError("pending prepared intents must be resolved before re-arming")
                if current_state.get("halted"):
                    if current_state.get("halt_reason") != "operator emergency stop":
                        raise RuntimeError("coordinator halt is not operator-rearmable")
                    session.rearm_after_operator_stop()
                    rearmed = True
                elif current_state.get("halt_reason") is not None:
                    raise RuntimeError("coordinator recovery metadata is inconsistent")
                # Reload the paper engine rather than trusting the snapshot
                # captured when the confirmation dialog was first opened.
                paper_state_path = os.path.join(self.user_data_dir, "paper-engine-state.json")
                paper_engine = None
                if os.path.isfile(paper_state_path):
                    with open(paper_state_path, "r", encoding="utf-8") as state_file:
                        paper_engine = PaperTradingEngine.restore_state(json.load(state_file))
                if paper_engine is not None and paper_engine.halted:
                    if paper_engine.position is not None:
                        raise RuntimeError("open paper position must be closed before re-arming")
                    if paper_engine.halt_reason == "EMERGENCY_STOP":
                        # Persist the cleared operator stop before scheduling the
                        # runner; start_auto_paper_trader reloads this file and
                        # would otherwise restore the old EMERGENCY_STOP forever.
                        paper_engine.rearm_after_operator_stop()
                        self._persist_paper_engine_state(paper_engine)
                        self.auto_engine = paper_engine
                        paper_rearmed = True
                    elif paper_engine.halt_reason == "DAILY_MAX_LOSS":
                        paper_engine.rearm_after_daily_reset()
                        self._persist_paper_engine_state(paper_engine)
                        self.auto_engine = paper_engine
                        paper_rearmed = True
                    elif paper_engine.halt_reason == "DATA_GAP":
                        # Keep halted until fresh contiguous one-minute history is rebuilt.
                        self.auto_engine = paper_engine
                        paper_rearmed = True
                    else:
                        raise RuntimeError("paper engine halt is not operator-rearmable")
                if not rearmed and not paper_rearmed:
                    raise RuntimeError("no eligible persisted halt remains to re-arm")
                ensure_paper_runner_ready(guard, session)
                self.update_auto_status(
                    "توقف قابل‌بازیابی با تأیید شما برداشته شد؛ موتور همچنان خاموش است. "
                    "برای اجرا باید جداگانه دکمه شروع را بزنید. "
                    "سرمایه و تاریخچه حفظ شده‌اند و هیچ سفارش واقعی ارسال نمی‌شود."
                )
            except Exception as exc:
                # If any post-rearm readiness check fails, restore the
                # persistent emergency stop before reporting failure. Never
                # leave a cleared halt behind after an unsuccessful re-arm.
                rollback_error = None
                if paper_rearmed:
                    try:
                        paper_engine.emergency_close()
                        self._persist_paper_engine_state(paper_engine)
                    except Exception as paper_rollback_exc:
                        rollback_error = paper_rollback_exc
                if rearmed:
                    try:
                        session.emergency_stop("operator emergency stop")
                    except Exception as rollback_exc:
                        rollback_error = rollback_exc
                detail = type(exc).__name__ + ": " + str(exc)[:120]
                if rollback_error is not None:
                    detail += " | rollback failed: " + type(rollback_error).__name__
                self.update_auto_status(
                    "بازآماده‌سازی انجام نشد؛ تلاش برای حفظ قفل ایمنی انجام شد: " + detail
                )
            popup.dismiss()

        confirm.bind(on_press=confirm_rearm)
        popup.open()

    def start_auto_paper_trader(self, entries_paused=False):
        """Start or resume the paper consumer on the shared read-only market stream."""
        # Do not reset live telemetry when the operator taps Start again
        # while the existing worker is still running.
        if self.auto_trader_thread is not None and self.auto_trader_thread.is_alive():
            stop_event = getattr(self, "auto_stop_event", None)
            if stop_event is None or stop_event.is_set():
                self.update_auto_status(
                    "رشتهٔ قبلی موتور هنوز در حال توقف است؛ شروع دوباره تا خروج کامل آن انجام نمی‌شود."
                )
                return
            health = getattr(self, "auto_health", {})
            worker_phase = health.get("worker_phase") if isinstance(health, dict) else None
            if worker_phase in ("stopping", "stopped", "halted_by_safety", "worker_crashed"):
                self.update_auto_status(
                    "رشتهٔ قبلی در وضعیت پایان یا توقف ایمنی است؛ ابتدا باید کاملاً خارج شود."
                )
                return
            engine = getattr(self, "auto_engine", None)
            if engine is None:
                self.update_auto_status("شبیه‌ساز فعال است اما وضعیت موتور در دسترس نیست؛ تغییری اعمال نشد.")
                return
            if getattr(engine, "halted", False) is True:
                reason = str(getattr(engine, "halt_reason", "") or "قفل ایمنی")
                if reason == "DATA_GAP":
                    message = (
                        "موتور هنوز در قفل شکاف داده است؛ دریافت داده ادامه دارد، "
                        "اما ورود جدید تا تکمیل تاریخچهٔ پیوسته ممنوع است."
                    )
                else:
                    message = (
                        "موتور به‌دلیل قفل ایمنی متوقف است: {}. "
                        "برای شروع دوباره، بازآماده‌سازی مجاز باید جداگانه تأیید شود."
                    ).format(reason)
                self.update_auto_status(message)
                return
            try:
                engine.set_entries_paused(bool(entries_paused))
                self._persist_paper_engine_state(engine)
                save_market_monitor_intent(
                    os.path.join(self.user_data_dir, "market-monitor-intent.json"),
                    str(getattr(self, "current_symbol", "BTC_USDT")).upper(),
                    mode="paper_monitor" if entries_paused else "paper",
                )
            except Exception as exc:
                self.update_auto_status(
                    "تغییر مجوز ورودهای آزمایشی انجام نشد: " + type(exc).__name__
                )
                return
            self.read_only_shared_stream_mode = bool(entries_paused)
            if entries_paused:
                self.update_auto_status(
                    "پایش خودکار فقط‌داده ادامه دارد؛ ورود جدید قفل است و "
                    "مدیریت موقعیت احتمالی فعال می‌ماند. برای اجازهٔ معامله، "
                    "دکمهٔ «شروع آزمایش» را دستی بزنید."
                )
            else:
                self.update_auto_status(
                    "ورودهای آزمایشی با فرمان دستی فعال شدند؛ اتصال موجود حفظ شد "
                    "و اتصال تکراری ساخته نشد."
                )
            return

        self.auto_health_lock = threading.RLock()
        self.auto_health = {
            "worker_phase": "starting", "websocket_connected": False,
            "tls_trust_source": "not_initialized",
            "tls_android_system_ca_count": 0,
            "tls_openssl_default_ca_count": 0,
            "tls_certificate_verification": "required",
            "tls_hostname_verification": True,
            "tls_ca_bundle_sha256": "",
            "tls_ca_cert_count": 0,
            "tls_ca_crl_count": 0,
            "tls_openssl_version": "",
            "tls_verify_code": None,
            "tls_verify_message": "",
            "connected_at": None, "retry_attempt": 0, "reconnect_count": 0,
            "received_messages": 0, "valid_market_trades": 0,
            "control_messages": 0,
            "selected_symbol_trade_count": 0,
            "last_any_market_trade_at": None,
            "last_selected_symbol_trade_at": None,
            "candle_count": 0, "builder_ready": False,
            "reconnect_partial_buckets_discarded": 0,
            "reconnect_history_clear_count": 0,
            "reconnect_last_reset_reason": "startup",
            "reconnect_last_gap_missing_minutes": None,
            "reconnect_last_history_clear_reason": "",
            "duplicate_sequence_rejections": 0,
            "older_sequence_rejections": 0,
            "out_of_order_rejections": 0,
            "analysis_required_candles": 23, "candle_interval_seconds": 60,
            "last_scan_at": None, "last_stream_error": "",
            "subscribed_symbols": [], "secondary_symbol_trade_counts": {},
            "candidate_count": 0, "candidate_symbols": [], "per_symbol_health": {},
        }
        guard = getattr(self, "runtime_guard", None)
        coordinator_session = getattr(self, "coordinator_session", None)
        try:
            ensure_paper_runner_ready(guard, coordinator_session)
        except Exception as exc:
            self._update_engine_health(
                worker_phase="blocked_by_safety",
                last_stream_error="{}: {}".format(type(exc).__name__, str(exc)[:120]),
            )
            self.update_auto_status(
                "شروع شبیه‌ساز مسدود شد؛ کنترل ایمنی وضعیت پایدار تأیید نشد: "
                + type(exc).__name__ + ": " + str(exc)[:120]
            )
            return
        # Keep a healthy read-only socket alive until the paper engine has
        # completed its own verified WebSocket handshake. If the engine cannot
        # connect, the working monitor remains available instead of going dark.
        symbol = str(self.current_symbol).upper()
        if not re.fullmatch(r"[A-Z0-9]+_USDT", symbol):
            self.update_auto_status("نماد انتخاب‌شده معتبر نیست؛ شروع انجام نشد.")
            return
        try:
            previous_builder = getattr(self, "auto_candle_builder", None)
            if previous_builder is not None and previous_builder.symbol == symbol:
                # The read-only worker owns this exact builder and WebSocket.
                # Starting the paper consumer is not a socket reconnect: resetting
                # here falsely discards continuity every time the engine attaches.
                # Real reconnects are handled only by the worker's on_open callback.
                builder = previous_builder
            else:
                builder = TradeCandleBuilder(symbol, max_candles=2000)
            candle_cache_path = None
            candle_archive_path = None
            self.auto_candle_archive_path = None
            restored_candle_count = 0
            candle_cache_note = (
                "تاریخچهٔ کندل فقط از سرور دریافت می‌شود؛ "
                "هیچ کش یا آرشیو محلی وارد تحلیل نخواهد شد."
            )
            self._update_engine_health(
                analysis_required_candles=int(builder.status().get("analysis_required_candles", 23)),
                candle_interval_seconds=max(1, int(builder.interval_ms // 1000)),
                candle_count=int(builder.status().get("contiguous_closed_candles", 0)),
                retained_closed_candle_count=int(builder.status().get("closed_candles", 0)),
                builder_ready=bool(builder.is_ready),
                durable_candle_count=0,
            )
            self.auto_candle_cache_path = None
            self.auto_candle_cache_last_open_time = (
                builder.closed[-1][0] if restored_candle_count else None
            )
            state_path = os.path.join(self.user_data_dir, "paper-engine-state.json")
            if os.path.isfile(state_path):
                with open(state_path, "r", encoding="utf-8") as state_file:
                    engine = PaperTradingEngine.restore_state(json.load(state_file))
                # v1.139 could persist an internal shared-stream failure as
                # EMERGENCY_STOP. Reclassify only its exact diagnostic signature,
                # only in paused monitor recovery, and only with no open position.
                # This keeps the halt in place as DATA_GAP until 23 fresh contiguous
                # candles and the daily-risk gate both pass; it never clears a
                # genuine operator emergency stop.
                # Apply this narrowly-scoped migration in BOTH saved paper modes.
                # A normal paper-mode restore must not bypass the paused recovery
                # gate merely because it was originally launched with entries enabled.
                internal_stream_recovered = (
                    engine.reclassify_internal_shared_stream_exit_as_data_gap()
                )
                if internal_stream_recovered:
                    # Keep the engine halted as DATA_GAP and force entries off.
                    # The 23-fresh-candle and daily-risk gates remain authoritative.
                    entries_paused = True
                    self._persist_paper_engine_state(engine)
                if engine.halted and engine.halt_reason != "DATA_GAP":
                    raise RuntimeError(
                        "موتور قبلاً متوقف شده است؛ علت: {}؛ جزئیات: {}. "
                        "راه‌اندازی خودکار پس از توقف اضطراری یا سقف زیان مجاز نیست؛ "
                        "وضعیت باید آگاهانه بررسی شود."
                        .format(engine.halt_reason, engine.halt_detail or "جزئیات ثبت نشده")
                    )
                if engine.halted and engine.halt_reason == "DATA_GAP" and engine.position is not None:
                    raise RuntimeError("DATA_GAP recovery requires a flattened paper position")
            else:
                engine = PaperTradingEngine(
                    capital=self.capital_usdt, risk_percent=0.5, max_leverage=3,
                    max_trade_loss_usdt=1.0, daily_loss_limit_usdt=3.0,
                )
            # A process/activity recovery may run the paper worker in paused
            # monitor mode so an already-open position remains protected. The
            # normal UI button passes entries_paused=False and explicitly allows
            # new paper entries.
            engine.set_entries_paused(bool(entries_paused))
            self._persist_paper_engine_state(engine)
        except Exception as exc:
            self._update_engine_health(
                worker_phase="blocked_by_persisted_state",
                last_stream_error="{}: {}".format(type(exc).__name__, str(exc)[:160]),
            )
            self.update_auto_status("راه‌اندازی موتور مسدود شد؛ وضعیت ذخیره‌شده معتبر یا قابل‌بازیابی نیست: "
                                    + type(exc).__name__ + ": " + str(exc)[:160])
            return
        self.auto_stop_event.clear()
        # Tabdeal broadcast is subscribed to exactly the selected symbol.
        # No other market is assumed to arrive on this socket.
        self.auto_engine = engine
        self.auto_candle_builder = builder
        # The stream worker creates its MultiSymbolPaperCoordinator asynchronously.
        # Clear any coordinator left by a previous run; the UI start callback must
        # never reference the worker's local variable before that worker is ready.
        self.auto_multi_symbol_coordinator = None
        # Ensure the read-only collector exists before the engine thread starts.
        # Its WebSocket is the sole market transport for both monitoring and paper logic.
        monitor_thread = getattr(self, "read_only_market_data_thread", None)
        if monitor_thread is None or not monitor_thread.is_alive():
            self.start_read_only_market_data()
            monitor_thread = getattr(self, "read_only_market_data_thread", None)
        monitor_worker = getattr(self, "read_only_market_data_worker", None)
        if (
            monitor_thread is None or not monitor_thread.is_alive()
            or monitor_worker is None
            or getattr(monitor_worker, "stop_event", None) is None
            or monitor_worker.stop_event.is_set()
        ):
            self.auto_stop_event.set()
            self._update_engine_health(
                worker_phase="blocked_shared_stream_unavailable",
                websocket_connected=False,
                last_stream_error="could_not_start_read_only_shared_websocket",
            )
            self.update_auto_status(
                "پایش فقط داده و وب‌سوکت مشترک راه‌اندازی نشد؛ موتور بدون اتصال مستقل شروع نمی‌شود."
            )
            return
        # Keep the engine's durable builder as the active analysis builder;
        # the read-only worker retains its own persistence builder internally.
        self.auto_candle_builder = builder
        self.auto_trader_thread = threading.Thread(
            target=self._paper_stream_worker_guarded,
            args=(symbol, builder, engine),
            daemon=True,
        )
        # Persist whether this is an explicitly enabled paper runner or a
        # paused recovery worker. Activity/process recreation may restore the
        # latter for position protection, but entries stay disabled until a
        # fresh manual Start action.
        self.market_monitor_intent_path = os.path.join(
            self.user_data_dir, "market-monitor-intent.json"
        )
        try:
            save_market_monitor_intent(
                self.market_monitor_intent_path, symbol,
                mode="paper_monitor" if entries_paused else "paper",
            )
        except Exception as intent_error:
            # Keep the current foreground session usable, but make the lost
            # lifecycle persistence visible rather than silently claiming recovery.
            self.update_auto_status(
                "ذخیرهٔ درخواست ادامهٔ پایش ناموفق بود: "
                + type(intent_error).__name__
            )
        self.read_only_shared_stream_mode = bool(entries_paused)
        self.auto_trader_thread.start()
        # Start the foreground service while the Activity is visibly active;
        # Android 12+ restricts starting foreground services from background.
        keepalive_started = self._start_background_market_service()
        startup_builder_status = builder.status()
        contiguous_count = min(
            int(startup_builder_status.get("contiguous_closed_candles", 0)), 23
        )
        # The worker may not have finished constructing its coordinator yet.
        # Startup status is informational only: never let a missing asynchronous
        # object raise on Kivy's UI thread and close the whole application.
        active_coordinator = getattr(self, "auto_multi_symbol_coordinator", None)
        selected_history = {}
        if active_coordinator is not None:
            try:
                selected_history = active_coordinator.status().get(symbol, {})
            except Exception:
                selected_history = {}
        if selected_history.get("market_history_ready") is True:
            warmup_text = (
                "تاریخچهٔ پیوستهٔ یک‌دقیقه‌ای آماده است؛ ورود فقط با سیگنال کندل بستهٔ ۱m بررسی می‌شود."
            )
        else:
            warmup_text = (
                "گرم‌سازی یک‌دقیقه‌ای: {}/۲۳ کندل بسته و پیوسته؛ "
                "تا تکمیل تاریخچه، ورود آزمایشی قفل است."
            ).format(contiguous_count)
        if entries_paused:
            status_text = (
                "پایش خودکار فقط‌داده فعال است؛ موتور برای مدیریت موقعیت احتمالی زنده است، "
                "اما ورودهای جدید قفل‌اند. برای فعال‌کردن معامله، دکمه شروع را دستی بزنید.\n"
                + warmup_text + "\n" + candle_cache_note
                + " هیچ سفارش واقعی ارسال نمی‌شود."
            )
        else:
            status_text = (
                "در حال دریافت کندل از سرور برای " + symbol + ".\n"
                "حالت: فقط آزمایشی؛ سرمایه مجازی: {:.2f} USDT؛ سقف زیان هر معامله: ۱ USDT؛ "
            "سقف زیان روزانه: ۳ USDT با بازنشانی هر روز UTC.\n"
            + warmup_text + "\n" + candle_cache_note
            + " هیچ سفارش واقعی ارسال نمی‌شود."
        ).format(self.capital_usdt)
        if not keepalive_started:
            status_text += (
                "\nسرویس نگهدارندهٔ پس‌زمینه فعال نشد: "
                + str(getattr(self, "_background_service_error", "unknown"))
            )
        self.update_auto_status(status_text)

    def _stop_auto_worker(self, timeout=3.0):
        """Signal the paper worker and confirm it has exited before touching shared state."""
        self.auto_stop_event.set()
        ws = getattr(self, "auto_ws", None)
        if ws is not None:
            # The paper engine uses websocket.WebSocket directly (not
            # WebSocketApp). During TLS connect(), its raw socket may exist
            # before connected=True, so close() alone can leave the handshake
            # blocked. Shut down the transport first, then request WS teardown.
            try:
                _safe_close_websocket(ws)
            except Exception:
                pass
        worker = getattr(self, "auto_trader_thread", None)
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=max(0.0, float(timeout)))
        return worker is None or not worker.is_alive()

    def stop_auto_paper_trader(self):
        """Halt the paper engine immediately; worker joining is best-effort cleanup."""
        # A manual stop means both the paper engine and market collector stay
        # stopped. Persist this before shutdown so a process interruption cannot
        # silently re-arm read-only monitoring on the next launch.
        intent_path = os.path.join(self.user_data_dir, "market-monitor-intent.json")
        try:
            save_market_monitor_intent(
                intent_path, str(getattr(self, "current_symbol", "BTC_USDT")).upper(),
                mode="stopped",
            )
        except Exception:
            pass
        # First prevent new stream work and close the socket. Do not make the
        # simulated-position close conditional on the worker's join timeout:
        # emergency_close() serializes with process_scan() using the engine lock.
        worker_stopped = self._stop_auto_worker(timeout=0.0)
        # Persist the emergency halt in the cross-process coordinator first.
        # A paper-engine snapshot alone is insufficient: startup checks this
        # durable coordinator state before allowing the runner to start.
        coordinator_session = getattr(self, "coordinator_session", None)
        close_error = None
        if coordinator_session is None:
            close_error = "persistent coordinator session is unavailable"
        else:
            try:
                coordinator_session.emergency_stop("operator emergency stop")
            except Exception as exc:
                close_error = "coordinator halt: {}: {}".format(
                    type(exc).__name__, str(exc)[:100]
                )

        engine = getattr(self, "auto_engine", None)
        close_result = None
        if engine is not None:
            try:
                close_result = engine.emergency_close()
                self._persist_paper_engine_state(engine)
            except Exception as exc:
                engine_error = "paper state: {}: {}".format(
                    type(exc).__name__, str(exc)[:100]
                )
                close_error = (close_error + "; " + engine_error
                               if close_error else engine_error)

        # Give the worker a bounded opportunity to exit after the engine is
        # halted. A slow worker must never prevent closing/persisting the paper
        # position, and a halted engine rejects any later scan attempts.
        worker = getattr(self, "auto_trader_thread", None)
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=3.0)
        worker_stopped = worker is None or not worker.is_alive()

        # Emergency stop owns the whole market-monitor lifecycle. Once the
        # paper engine has been emergency-closed and its worker shutdown has
        # been attempted, stop any separately running read-only collector too.
        # Clear the shared-mode marker first: a halted paper worker no longer
        # needs a second collector to protect a position, and the collector's
        # stop guard must not mistake this for a live shared position stream.
        self.read_only_shared_stream_mode = False
        monitor_stopped = True
        try:
            monitor_stopped = self.stop_read_only_market_data(
                timeout=3.0, reason="paper_engine_stopped"
            )
        except Exception as exc:
            monitor_stopped = False
            monitor_stop_error = "{}: {}".format(type(exc).__name__, str(exc)[:100])
        if close_error:
            message = (
                "توقف اضطراری ثبت شد، اما ذخیره/بستن موقعیت مجازی خطا داد: {}. "
                "موتور ورود جدید را مسدود کرده است؛ وضعیت را بررسی کنید."
            ).format(close_error)
        elif close_result and close_result.get("event") == "CLOSED":
            trade = close_result["trade"]
            message = (
                "توقف اضطراری فعال شد؛ موقعیت مجازی در آخرین قیمت ثبت‌شده بسته و ذخیره شد. "
                "سود/زیان خالص: {:.4f} تتر. هیچ سفارش واقعی ارسال نشده است."
            ).format(trade["net_pnl"])
        else:
            message = (
                "توقف اضطراری فعال شد؛ موتور آزمایشی متوقف و وضعیت ذخیره شد. "
                "موقعیت مجازی بازی وجود نداشت. هیچ سفارش واقعی ارسال نشده است."
            )
        if not worker_stopped:
            message += " خروج رشته پس‌زمینه هنوز کامل نشده؛ موتور قفل و متوقف باقی می‌ماند."
        if not monitor_stopped:
            message += " توقف رشتهٔ پایش داده کامل نشد؛ وضعیت آن باید بررسی شود."
            if "monitor_stop_error" in locals():
                message += " " + monitor_stop_error
        self._stop_background_market_service()
        self.update_auto_status(message)
        # No automatic handoff: read-only collection can be started only by
        # pressing its own explicit Start button. The persisted intent remains
        # stopped until the operator chooses a mode manually.

    def _update_engine_health(self, **values):
        """Publish worker telemetry; thread liveness alone is not engine health."""
        lock = getattr(self, "auto_health_lock", None)
        health = getattr(self, "auto_health", None)
        if lock is None or not isinstance(health, dict):
            return
        with lock:
            health.update(values)

    def _paper_stream_worker_guarded(self, symbol, builder, engine):
        """Capture unexpected worker-thread failures instead of silently dying."""
        try:
            result = self._paper_stream_worker(symbol, builder, engine)
            # Several intentional early returns exist in the worker (manual
            # stop, stale position protection, unavailable stream dependency).
            # Publish the terminal phase here so those paths cannot leave a
            # dead thread displayed as RUNNING or an unexplained STOPPED.
            halted = bool(getattr(engine, "halted", False))
            halt_reason = str(getattr(engine, "halt_reason", "") or "")
            halt_detail = str(getattr(engine, "halt_detail", "") or "")[:160]
            phase = "halted_by_safety" if halted else "stopped"
            stop_reason = (
                halt_reason + (": " + halt_detail if halt_detail else "")
                if halted else "worker_returned"
            )
            self._update_engine_health(
                worker_phase=phase,
                websocket_connected=False,
                worker_stop_reason=stop_reason,
            )
            if halted:
                if halt_reason != "DATA_GAP":
                    try:
                        clear_market_monitor_intent(os.path.join(
                            self.user_data_dir, "market-monitor-intent.json"
                        ))
                    except OSError:
                        pass
                message = (
                    "موتور به‌دلیل قفل ایمنی متوقف شد: {}. {} "
                    "قفل ایمنی حفظ شده است."
                ).format(halt_reason or "علت ثبت‌نشده", halt_detail)
            else:
                message = (
                    "رشتهٔ موتور پایان یافت؛ علت: {}. "
                    "برای شروع دوباره، وضعیت و قفل‌های ایمنی بررسی شوند."
                ).format(stop_reason)
            Clock.schedule_once(
                lambda dt, value=message: self.update_auto_status(value), 0
            )
            return result
        except BaseException as exc:
            detail = traceback.format_exc()
            short_error = "{}: {}".format(type(exc).__name__, str(exc)[:180])
            try:
                os.makedirs(self.user_data_dir, exist_ok=True)
                crash_path = os.path.join(self.user_data_dir, "worker-crash.log")
                with open(crash_path, "a", encoding="utf-8") as crash_file:
                    crash_file.write("\\n--- worker crash ---\\n")
                    crash_file.write(detail)
                    crash_file.write("\\n")
            except Exception:
                pass
            self.auto_stop_event.set()
            self._update_engine_health(
                worker_phase="worker_crashed",
                websocket_connected=False,
                last_stream_error=short_error,
            )
            Clock.schedule_once(
                lambda dt, value=short_error: self.update_auto_status(
                    "خطای پیش‌بینی‌نشده در رشتهٔ موتور ثبت شد؛ موتور برای ایمنی متوقف شد: "
                    + value + " | گزارش: worker-crash.log"
                ), 0
            )
            return None

    def _server_only_paper_stream_worker(self, symbol, builder, engine):
        """Analyze and simulate exclusively from validated Cloudflare candle snapshots."""
        worker = getattr(self, "read_only_market_data_worker", None)
        worker_thread = getattr(self, "read_only_market_data_thread", None)
        if (
            not isinstance(worker, ServerCandleFeed)
            or worker_thread is None or not worker_thread.is_alive()
            or worker.stop_event.is_set()
        ):
            self._update_engine_health(
                worker_phase="blocked_server_feed_unavailable",
                server_only=True,
                last_stream_error="server_candle_feed_not_running",
            )
            Clock.schedule_once(
                lambda dt: self.update_auto_status(
                    "منبع کندل سرور در دسترس نیست؛ موتور بدون دادهٔ محلی یا اتصال مستقیم شروع نمی‌شود."
                ), 0
            )
            return

        symbol = str(symbol).strip().upper()
        if isinstance(engine.position, dict) and str(engine.position.get("symbol", "")).upper() != symbol:
            self._update_engine_health(
                worker_phase="blocked_server_symbol_mismatch",
                server_only=True,
                last_stream_error="open_paper_position_symbol_not_served_by_server",
            )
            Clock.schedule_once(
                lambda dt: self.update_auto_status(
                    "نماد موقعیت مجازی باز با نماد سرور یکسان نیست؛ برای جلوگیری از رهاشدن موقعیت، موتور شروع نشد."
                ), 0
            )
            return
        position_entry_closed_open = None
        last_scanned_closed_open = None
        last_technical = None
        last_empty_scan = 0.0
        persisted_state_age = getattr(engine, "persisted_state_age_seconds", None)
        startup_recovery_requires_flatten = bool(
            engine.position is not None
            and position_recovery_requires_flatten(
                persisted_position=True,
                persisted_state_age_seconds=persisted_state_age,
                risk_gap_detected=False,
            )
        )
        data_gap_pending = startup_recovery_requires_flatten
        last_status_publish = 0.0
        self._update_engine_health(
            persisted_position_checkpoint_age_seconds=(
                round(persisted_state_age, 3)
                if isinstance(persisted_state_age, (int, float))
                and math.isfinite(persisted_state_age) else None
            ),
            persisted_position_recovery_requires_flatten=startup_recovery_requires_flatten,
            worker_phase="server_only_connecting",
            server_only=True,
            local_candle_fallback=False,
            android_websocket_disabled=True,
        )

        while not self.auto_stop_event.is_set():
            with worker._lock:
                state = dict(worker._health)
                builder_status = builder.status()
                candles = builder.candles_for_analysis()
                last_closed_open = (
                    int(builder.closed[-1][0]) if builder.closed else None
                )
            now_ms = int(time.time() * 1000)
            success_ms = state.get("last_success_ms")
            fresh = (
                state.get("ready") is True
                and state.get("upstream_connected") is True
                and isinstance(success_ms, int)
                and 0 <= now_ms - success_ms <= 10_000
            )
            if not fresh:
                data_gap_pending = True
                self._update_engine_health(
                    worker_phase="waiting_for_server_candles",
                    server_only=True,
                    websocket_connected=False,
                    builder_ready=False,
                    candle_count=int(state.get("contiguous_closed_candles", 0) or 0),
                    last_stream_error=str(state.get("last_error") or "server_snapshot_not_fresh")[:180],
                )
                if time.monotonic() - last_status_publish >= 10.0:
                    last_status_publish = time.monotonic()
                    detail = str(state.get("last_error") or "در انتظار تاریخچهٔ معتبر سرور")
                    Clock.schedule_once(
                        lambda dt, value=detail: self.update_auto_status(
                            "تحلیل متوقف است؛ فقط سرور مجاز است و دادهٔ جایگزین محلی استفاده نمی‌شود. " + value
                        ), 0
                    )
                if self.auto_stop_event.wait(0.5):
                    return
                continue

            price = state.get("last_price")
            forming = state.get("forming_candle")
            if not isinstance(forming, dict):
                data_gap_pending = True
                if self.auto_stop_event.wait(0.5):
                    return
                continue
            try:
                price = float(price)
                forming_open = int(forming.get("open_time_ms"))
                last_closed_open = int(builder.closed[-1][0])
                if not math.isfinite(price) or price <= 0:
                    raise ValueError("invalid server live mark")
                if builder_status.get("ready") is not True or last_closed_open is None:
                    raise ValueError("server candle builder is not ready")
                if forming_open != last_closed_open + builder.interval_ms:
                    raise ValueError("server forming candle is not adjacent to history")
            except Exception as exc:
                data_gap_pending = True
                self._update_engine_health(
                    worker_phase="server_snapshot_rejected",
                    server_only=True,
                    builder_ready=False,
                    last_stream_error="{}: {}".format(type(exc).__name__, str(exc)[:120]),
                )
                if self.auto_stop_event.wait(0.5):
                    return
                continue

            if data_gap_pending:
                if engine.position is not None:
                    try:
                        engine.halt_for_data_gap(symbol, price)
                        self._persist_paper_engine_state(engine)
                    except Exception as exc:
                        engine.emergency_close(
                            "server reconnect reconciliation failed: {}".format(type(exc).__name__),
                            exit_source="SERVER_DATA_GAP_RECONCILIATION_FAILURE",
                        )
                        self._persist_paper_engine_state(engine)
                        self._update_engine_health(
                            worker_phase="halted_after_server_gap",
                            last_stream_error="{}: {}".format(type(exc).__name__, str(exc)[:120]),
                        )
                        return
                data_gap_pending = False
                position_entry_closed_open = None
                # Do not open a new paper position from the same candle that
                # followed a data outage; wait for the next completed server bar.
                last_scanned_closed_open = last_closed_open

            if engine.halted:
                if engine.halt_reason == "DATA_GAP" and engine.position is None:
                    try:
                        engine.rearm_after_data_gap()
                        self._persist_paper_engine_state(engine)
                    except Exception as exc:
                        self._update_engine_health(
                            worker_phase="server_ready_waiting_for_risk_rearm",
                            last_stream_error="{}: {}".format(type(exc).__name__, str(exc)[:120]),
                        )
                        if self.auto_stop_event.wait(1.0):
                            return
                        continue
                else:
                    self._update_engine_health(
                        worker_phase="halted_by_safety",
                        server_only=True,
                        last_stream_error=str(engine.halt_reason or "paper_engine_halted"),
                    )
                    return

            try:
                # The Worker is polled every few seconds for the live mark.
                # Tick protection runs on each fresh mark, while entry analysis
                # is evaluated only once for each newly closed one-minute bar.
                tick_result = None
                if engine.position is not None:
                    if position_entry_closed_open is None:
                        # A position restored from disk has unknown intrabar
                        # history. Start with price-only protection until the
                        # next full server candle closes.
                        position_entry_closed_open = last_closed_open
                    tick_result = engine.process_tick(symbol, price)
                    if tick_result is not None:
                        self._persist_paper_engine_state(engine)
                        if tick_result.get("event") in ("CLOSED", "STOPPED"):
                            position_entry_closed_open = None

                should_scan = last_scanned_closed_open != last_closed_open
                result = {
                    "events": [],
                    "equity": engine.equity,
                    "closed_trades": len(engine.closed_trades),
                    "halted": engine.halted,
                }
                technical = last_technical
                event_text = ""
                if should_scan and not self.auto_stop_event.is_set() and not engine.halted:
                    technical = analyze_live_one_minute(candles)
                    if not isinstance(technical, dict):
                        raise ValueError("server candle analysis did not return a snapshot")
                    technical["symbol"] = symbol
                    technical = prepare_live_market_snapshot(technical, price)
                    technical["candle_open_time"] = last_closed_open

                    # A completed bar is eligible for OHLC stop/target checks
                    # only if the position existed before that bar began.
                    if (
                        engine.position is not None
                        and position_entry_closed_open is not None
                        and last_closed_open > position_entry_closed_open
                    ):
                        closed_bar = builder.closed[-1]
                        technical["candle_open"] = float(closed_bar[1])
                        technical["candle_high"] = float(closed_bar[2])
                        technical["candle_low"] = float(closed_bar[3])

                    if self.auto_stop_event.is_set():
                        return
                    result = engine.process_scan([technical])
                    self._persist_paper_engine_state(engine)
                    last_scanned_closed_open = last_closed_open
                    last_technical = technical
                    events = result.get("events", [])
                    if events:
                        event = events[-1]
                        if event.get("event") == "OPENED":
                            position_entry_closed_open = last_closed_open
                            pos = event["position"]
                            event_text = (
                                "معاملهٔ مجازی باز شد: {} {}؛ حد ضرر: {:.8g}؛ هدف: {:.8g}؛ اهرم: {}x."
                            ).format(
                                pos["symbol"],
                                "خرید" if pos["side"] == "BULLISH" else "فروش",
                                pos["stop"], pos["target"], pos["leverage"],
                            )
                        elif event.get("event") == "CLOSED":
                            position_entry_closed_open = None
                            trade = event["trade"]
                            event_text = "معاملهٔ مجازی بسته شد: علت={}؛ سود/زیان خالص={:.4f} USDT.".format(
                                trade["reason"], trade["net_pnl"]
                            )

                if tick_result is not None and not event_text:
                    if tick_result.get("event") == "CLOSED" and tick_result.get("trade"):
                        trade = tick_result["trade"]
                        event_text = "معاملهٔ مجازی بسته شد: علت={}؛ سود/زیان خالص={:.4f} USDT.".format(
                            trade["reason"], trade["net_pnl"]
                        )
                    elif tick_result.get("halted"):
                        event_text = "قفل ایمنی موتور آزمایشی فعال شد: {}.".format(
                            tick_result.get("halt_reason") or "unknown"
                        )

                if engine.position is None:
                    position_entry_closed_open = None

                builder_status = builder_status or {}
                self._update_engine_health(
                    worker_phase="server_only_scanning",
                    server_only=True,
                    local_candle_fallback=False,
                    android_websocket_disabled=True,
                    websocket_connected=False,
                    upstream_connected=True,
                    builder_ready=bool(builder_status.get("ready")),
                    candle_count=int(builder_status.get("contiguous_closed_candles", 0)),
                    retained_closed_candle_count=int(builder_status.get("closed_candles", 0)),
                    last_scan_at=time.monotonic() if should_scan else None,
                    candidate_count=1 if should_scan else 0,
                    candidate_symbols=[symbol],
                    last_server_trade_time_ms=state.get("last_trade_time_ms"),
                    server_last_price=price,
                )
                signal = (
                    technical.get("signal", "NEUTRAL")
                    if isinstance(technical, dict) else "در انتظار کندل بسته"
                )
                status_text = (
                    "موتور آزمایشی فعال است؛ منبع داده: فقط سرور Cloudflare.\n"
                    "نماد: {} | سیگنال: {} | قیمت سرور: {:.8g}\n"
                    "کندل‌های بسته و پیوسته: {} | اتصال سرور: برقرار\n"
                    "سرمایه مجازی: {:.4f} USDT | معاملات بسته: {}\n"
                    "{} هیچ سفارش واقعی ارسال نمی‌شود."
                ).format(
                    symbol, signal, price,
                    builder_status.get("contiguous_closed_candles", 0),
                    result.get("equity", engine.equity),
                    result.get("closed_trades", len(engine.closed_trades)),
                    event_text,
                )
                if event_text or should_scan or time.monotonic() - last_status_publish >= 10.0:
                    last_status_publish = time.monotonic()
                    Clock.schedule_once(
                        lambda dt, value=status_text: self.update_auto_status(value), 0
                    )
                if (tick_result and tick_result.get("halted")) or (
                    result.get("halted") and engine.halt_reason != "DATA_GAP"
                ):
                    self._update_engine_health(
                        worker_phase="halted_by_safety",
                        last_stream_error=str(engine.halt_reason or "paper_engine_halted"),
                    )
                    return
            except Exception as exc:
                        engine.emergency_close(
                            "server reconnect reconciliation failed: {}".format(type(exc).__name__),
                            exit_source="SERVER_DATA_GAP_RECONCILIATION_FAILURE",
                        )
                        self._persist_paper_engine_state(engine)
                        self._update_engine_health(
                            worker_phase="halted_after_server_gap",
                            last_stream_error="{}: {}".format(type(exc).__name__, str(exc)[:120]),
                        )
                        return
                data_gap_pending = False
                position_bucket_seen = None

            if engine.halted:
                if engine.halt_reason == "DATA_GAP" and engine.position is None:
                    try:
                        engine.rearm_after_data_gap()
                        self._persist_paper_engine_state(engine)
                    except Exception as exc:
                        self._update_engine_health(
                            worker_phase="server_ready_waiting_for_risk_rearm",
                            last_stream_error="{}: {}".format(type(exc).__name__, str(exc)[:120]),
                        )
                        if self.auto_stop_event.wait(1.0):
                            return
                        continue
                else:
                    self._update_engine_health(
                        worker_phase="halted_by_safety",
                        server_only=True,
                        last_stream_error=str(engine.halt_reason or "paper_engine_halted"),
                    )
                    return

            try:
                technical = analyze_live_one_minute(candles)
                if not isinstance(technical, dict):
                    raise ValueError("server candle analysis did not return a snapshot")
                technical["symbol"] = symbol
                technical = prepare_live_market_snapshot(technical, price)
                technical["candle_open_time"] = last_closed_open

                # Position protection uses only the server's forming OHLCV.
                # On the first bucket observed after an entry/restart, use the
                # live mark alone; the bucket may contain pre-entry movement.
                if engine.position is not None:
                    if position_bucket_seen is None:
                        position_bucket_seen = forming_open
                    elif forming_open != position_bucket_seen:
                        position_bucket_seen = forming_open
                        technical["candle_open"] = float(forming.get("open"))
                        technical["candle_high"] = float(forming.get("high"))
                        technical["candle_low"] = float(forming.get("low"))

                if self.auto_stop_event.is_set():
                    return
                result = engine.process_scan([technical])
                self._persist_paper_engine_state(engine)
                events = result.get("events", [])
                event_text = ""
                if events:
                    event = events[-1]
                    if event.get("event") == "OPENED":
                        position_bucket_seen = forming_open
                        pos = event["position"]
                        event_text = (
                            "معاملهٔ مجازی باز شد: {} {}؛ حد ضرر: {:.8g}؛ هدف: {:.8g}؛ اهرم: {}x."
                        ).format(
                            pos["symbol"],
                            "خرید" if pos["side"] == "BULLISH" else "فروش",
                            pos["stop"], pos["target"], pos["leverage"],
                        )
                    elif event.get("event") == "CLOSED":
                        position_bucket_seen = None
                        trade = event["trade"]
                        event_text = "معاملهٔ مجازی بسته شد: علت={}؛ سود/زیان خالص={:.4f} USDT.".format(
                            trade["reason"], trade["net_pnl"]
                        )
                if engine.position is None:
                    position_bucket_seen = None

                self._update_engine_health(
                    worker_phase="server_only_scanning",
                    server_only=True,
                    local_candle_fallback=False,
                    android_websocket_disabled=True,
                    websocket_connected=False,
                    upstream_connected=True,
                    builder_ready=bool(builder_status.get("ready")),
                    candle_count=int(builder_status.get("contiguous_closed_candles", 0)),
                    retained_closed_candle_count=int(builder_status.get("closed_candles", 0)),
                    last_scan_at=time.monotonic(),
                    candidate_count=1,
                    candidate_symbols=[symbol],
                    last_server_trade_time_ms=state.get("last_trade_time_ms"),
                    server_last_price=price,
                )
                status_text = (
                    "موتور آزمایشی فعال است؛ منبع داده: فقط سرور Cloudflare.\n"
                    "نماد: {} | سیگنال: {} | قیمت سرور: {:.8g}\n"
                    "کندل‌های بسته و پیوسته: {} | اتصال سرور: برقرار\n"
                    "سرمایه مجازی: {:.4f} USDT | معاملات بسته: {}\n"
                    "{} هیچ سفارش واقعی ارسال نمی‌شود."
                ).format(
                    symbol, technical.get("signal", "NEUTRAL"), price,
                    builder_status.get("contiguous_closed_candles", 0),
                    result.get("equity", engine.equity),
                    result.get("closed_trades", len(engine.closed_trades)),
                    event_text,
                )
                Clock.schedule_once(
                    lambda dt, value=status_text: self.update_auto_status(value), 0
                )
                if result.get("halted") and engine.halt_reason != "DATA_GAP":
                    self._update_engine_health(
                        worker_phase="halted_by_safety",
                        last_stream_error=str(engine.halt_reason or "paper_engine_halted"),
                    )
                    return
            except Exception as exc:
                try:
                    engine.emergency_close(
                        "server-only scan failure: {}".format(type(exc).__name__),
                        exit_source="SERVER_ONLY_SCAN_FAILURE",
                    )
                    self._persist_paper_engine_state(engine)
                except Exception:
                    pass
                self._update_engine_health(
                    worker_phase="halted_after_server_scan_error",
                    server_only=True,
                    last_stream_error="{}: {}".format(type(exc).__name__, str(exc)[:140]),
                )
                Clock.schedule_once(
                    lambda dt, value=type(exc).__name__: self.update_auto_status(
                        "خطای تحلیل دادهٔ سرور؛ موتور برای ایمنی متوقف شد: " + value
                    ), 0
                )
                return

            if self.auto_stop_event.wait(0.5):
                return

        self._update_engine_health(
            worker_phase="stopped",
            server_only=True,
            websocket_connected=False,
        )

    def _paper_stream_worker(self, symbol, builder, engine):
        """Server-only mode: no Android WebSocket or local candle fallback."""
        return self._server_only_paper_stream_worker(symbol, builder, engine)
        try:
            import websocket
        except Exception:
            Clock.schedule_once(
                lambda dt: self.update_auto_status("کتابخانه جریان معاملات در این نسخه در دسترس نیست."),
                0,
            )
            return

        # A persisted position may have crossed protective levels while the
        # process was stopped. Only its own market can reconcile that gap.
        recovered_position_raw = (
            engine.position.get("symbol")
            if isinstance(engine.position, dict) else None
        )
        # Persisted symbols can come from older app versions or externalized
        # state. Normalize case/whitespace before comparing against exchangeInfo
        # and the worker's uppercase subscription set.
        recovered_open_symbol = (
            str(recovered_position_raw).strip().upper()
            if recovered_position_raw is not None else None
        )
        symbol = str(symbol).strip().upper()
        # Reconcile a process-restored position against the age of its last
        # durable checkpoint. A recent checkpoint can continue through the first
        # verified live tick; missing/old timestamps fail closed. A confirmed
        # candle gap independently forces flattening in the tick reconciliation.
        persisted_state_age = getattr(engine, "persisted_state_age_seconds", None)
        startup_recovery_requires_flatten = bool(
            recovered_open_symbol
            and position_recovery_requires_flatten(
                persisted_position=True,
                persisted_state_age_seconds=persisted_state_age,
                risk_gap_detected=False,
            )
        )
        startup_recovered_open_symbol = recovered_open_symbol
        reconnect_force_close_symbol = None
        self._update_engine_health(
            persisted_position_checkpoint_age_seconds=(
                round(persisted_state_age, 3)
                if isinstance(persisted_state_age, (int, float))
                and math.isfinite(persisted_state_age) else None
            ),
            persisted_position_recovery_requires_flatten=startup_recovery_requires_flatten,
        )
        # The exchange broadcast accepts up to five individually verified
        # plain-text subscriptions on the same socket.
        verified_symbols = set(getattr(self, "verified_market_symbols", set()) or ())
        if not verified_symbols:
            try:
                response = requests.get(
                    FUTURES_API + "/exchangeInfo",
                    timeout=(4, 8),
                    headers={"Accept": "application/json"},
                )
                response.raise_for_status()
                info = response.json()
                rows = info.get("symbols") if isinstance(info, dict) else None
                if rows is None and isinstance(info, dict):
                    data = info.get("data")
                    rows = data if isinstance(data, list) else None
                    if rows is None and isinstance(data, dict):
                        rows = data.get("symbols")
                if isinstance(rows, list):
                    verified_symbols = set(list_market_symbols(rows))
            except Exception as exc:
                self._update_engine_health(
                    last_stream_error="subscription_symbol_discovery: {}: {}".format(
                        type(exc).__name__, str(exc)[:120]
                    )
                )
        subscription_symbols = select_broadcast_symbols(symbol, verified_symbols)
        active_verified = {
            value.strip().upper() for value in verified_symbols
            if isinstance(value, str) and value.strip()
        }
        recovered_position_verified = (
            recovered_open_symbol in active_verified
            if isinstance(recovered_open_symbol, str) else recovered_open_symbol is None
        )
        # Keep a restored position market subscribed alongside the UI-selected
        # market; otherwise its protective stop/target could be left unmanaged.
        if recovered_open_symbol and recovered_open_symbol != symbol:
            if recovered_position_verified:
                subscription_symbols = include_required_symbol(
                    subscription_symbols, recovered_open_symbol
                )
        selection_reason = (
            "no_open_position" if recovered_open_symbol is None
            else (
                "required_position_symbol_subscribed"
                if recovered_open_symbol in subscription_symbols
                else (
                    "required_position_symbol_not_verified"
                    if not recovered_position_verified
                    else "required_position_symbol_missing_after_selection"
                )
            )
        )
        self._update_engine_health(
            recovered_position_symbol=(
                recovered_open_symbol if isinstance(recovered_open_symbol, str) else ""
            ),
            recovered_position_symbol_verified=bool(recovered_position_verified),
            subscription_selection_reason=selection_reason,
            candidate_symbols=list(subscription_symbols),
        )
        if recovered_open_symbol is not None and recovered_open_symbol not in subscription_symbols:
            self.auto_stop_event.set()
            self._update_engine_health(
                worker_phase="blocked_unsubscribed_open_position",
                subscribed_symbols=list(subscription_symbols),
                last_stream_error=(
                    "recovered_position_symbol_not_subscribed:{}; reason={}; verified={}".format(
                        recovered_open_symbol, selection_reason, recovered_position_verified
                    )
                ),
            )
            Clock.schedule_once(
                lambda dt, value=recovered_open_symbol: self.update_auto_status(
                    "موقعیت آزمایشی بازیابی‌شده برای نماد {} باز است، اما این نماد در پنج اشتراک فعال نیست؛ "
                    "برای جلوگیری از رهاشدن موقعیت، شبیه‌ساز شروع نشد.".format(value)
                ), 0
            )
            return

        # The read-only worker is the sole owner of the broadcast WebSocket.
        # The paper engine is a consumer of its frames, never a second socket.
        shared_market_worker = getattr(self, "read_only_market_data_worker", None)
        shared_market_thread = getattr(self, "read_only_market_data_thread", None)
        if (
            shared_market_worker is None or shared_market_thread is None
            or not shared_market_thread.is_alive()
            or getattr(shared_market_worker, "stop_event", None) is None
            or shared_market_worker.stop_event.is_set()
        ):
            self.auto_stop_event.set()
            self._update_engine_health(
                worker_phase="blocked_shared_stream_unavailable",
                websocket_connected=False,
                last_stream_error="read_only_shared_websocket_not_running",
            )
            Clock.schedule_once(
                lambda dt: self.update_auto_status(
                    "اتصال مشترک پایش داده در دسترس نیست؛ موتور اتصال جداگانه نمی‌سازد "
                    "و تا راه‌اندازی پایش، شروع نمی‌شود."
                ), 0
            )
            return
        try:
            active_subscriptions = shared_market_worker.set_subscription_symbols(
                subscription_symbols
            )
            self.read_only_shared_stream_mode = True
            self._update_engine_health(
                subscribed_symbols=list(active_subscriptions),
                shared_websocket_owner="read_only_market_data_worker",
                shared_websocket=True,
            )
        except Exception as shared_setup_exc:
            self.auto_stop_event.set()
            self._update_engine_health(
                worker_phase="blocked_shared_stream_setup",
                last_stream_error="{}: {}".format(
                    type(shared_setup_exc).__name__, str(shared_setup_exc)[:140]
                ),
            )
            Clock.schedule_once(
                lambda dt, value=type(shared_setup_exc).__name__: self.update_auto_status(
                    "اشتراک نمادها روی وب‌سوکت مشترک تنظیم نشد؛ موتور برای جلوگیری از اتصال دوم شروع نشد: "
                    + value
                ), 0
            )
            return
        try:
            # Secondary markets use an isolated persistent candle cache.
            # The selected market keeps its durable SQLite archive path above.
            from multi_symbol_candle_cache import MultiSymbolCandleCache
            secondary_candle_cache = MultiSymbolCandleCache(
                os.path.join(self.user_data_dir, "multi-symbol-candle-cache"),
                set(subscription_symbols) - {symbol},
            )
            coordinator = MultiSymbolPaperCoordinator(
                subscription_symbols, analyze_klines, prepare_live_market_snapshot,
                builder_factory=lambda market: (
                    builder if market == symbol
                    else secondary_candle_cache.builder_for(market)
                ),
                max_snapshot_age=30.0,
                # Paper entries use closed 1-minute candles only. Higher
                # timeframes remain display/context data, never entry gates.
                analyze_with_context=lambda candles, now_ms: analyze_live_one_minute(candles),
            )
        except Exception as coordinator_exc:
            self.auto_stop_event.set()
            self._update_engine_health(
                worker_phase="blocked_multi_symbol_setup",
                last_stream_error="{}: {}".format(type(coordinator_exc).__name__, str(coordinator_exc)[:140]),
            )
            Clock.schedule_once(
                lambda dt, value=type(coordinator_exc).__name__: self.update_auto_status(
                    "راه‌اندازی هماهنگ‌کنندهٔ نمادها ناموفق بود؛ موتور برای ایمنی شروع نشد: " + value
                ), 0
            )
            return
        self.auto_multi_symbol_coordinator = coordinator
        self._update_engine_health(
            subscribed_symbols=list(subscription_symbols),
            per_symbol_health=coordinator.status(),
        )
        def finalize_market_candles(watermark_ms, event_symbol):
            """Finalize only the market whose own fresh trade advanced this watermark."""
            finalized = coordinator.finalize_due(
                watermark_ms, grace_ms=30_000, symbol=event_symbol
            )
            selected_result = finalized.get(symbol, {})
            if selected_result.get("finalized") and builder.closed:
                try:
                    cache_rows = validate_closed_candles(
                        list(builder.closed), int(time.time() * 1000),
                        interval_ms=builder.interval_ms,
                        limit=builder.closed.maxlen,
                    )
                    if cache_rows:
                        durable_count = record_closed_candles(
                            self.auto_candle_archive_path, symbol, cache_rows,
                            interval_ms=builder.interval_ms,
                        )
                        save_candle_cache(
                            self.auto_candle_cache_path, symbol, cache_rows
                        )
                        self.auto_candle_cache_last_open_time = cache_rows[-1][0]
                        self._update_engine_health(durable_candle_count=durable_count)
                except Exception as cache_exc:
                    Clock.schedule_once(
                        lambda dt, name=type(cache_exc).__name__: self.update_auto_status(
                            "کندل بسته شد، اما ذخیره کش ناموفق بود: " + name
                        ), 0
                    )
            return finalized

        last_processed_bucket = None
        scan_state_lock = threading.Lock()
        scan_state = {"technical": None, "received_at": 0.0}
        last_progress_count = -1
        last_status_update = 0.0
        received_messages = 0
        valid_messages = 0
        control_messages = 0
        connected_once = False
        retry_attempt = 0
        total_reconnects = 0
        market_connection_state = {"opened_at": None, "bypass_proxy": False}
        while not self.auto_stop_event.is_set():
            retry_attempt += 1
            self._update_engine_health(worker_phase="connecting",
                                       websocket_connected=False,
                                       retry_attempt=retry_attempt)
            attempt_delay = reconnect_backoff_seconds(retry_attempt)
            Clock.schedule_once(
                lambda dt, number=retry_attempt: self.update_auto_status(
                    "در حال تلاش برای اتصال به جریان معاملات؛ تلاش شماره {}. "
                    "مهلت هر تلاش ۱۲ ثانیه است؛ در صورت شکست، اتصال دوباره انجام می‌شود."
                    .format(number)
                ), 0
            )
            # Keep the first transport/callback error so on_close cannot hide
            # the actionable cause behind a generic "no close reason" message.
            socket_diagnostics = {"opened": False, "error": None}
            def on_open(ws):
                nonlocal connected_once, last_processed_bucket, total_reconnects
                nonlocal reconnect_force_close_symbol
                socket_diagnostics["opened"] = True
                market_connection_state["opened_at"] = time.monotonic()
                if connected_once:
                    total_reconnects += 1
                    # Distinguish a brief in-process reconnect from an unknown
                    # or a reconnect longer than the five-minute safety window. The latter flattens;
                    # the former may continue through normal tick-level protection.
                    if isinstance(engine.position, dict):
                        position_symbol = engine.position.get("symbol")
                        position_age = coordinator.status(
                            now=time.monotonic()
                        ).get(position_symbol, {}).get("last_trade_age_seconds")
                        reconnect_force_close_symbol = (
                            position_symbol
                            if position_recovery_requires_flatten(
                                persisted_position=False,
                                reconnect_age_seconds=position_age,
                                risk_gap_detected=False,
                            )
                            else None
                        )
                    else:
                        reconnect_force_close_symbol = None
                    # The selected-symbol builder is shared with the worker,
                    # which resets it in its own on_open callback. Reset only the
                    # secondary coordinator-owned builders here to avoid a
                    # duplicate reset of the selected builder.
                    coordinator.reset_after_reconnect(builder_owned_symbols={symbol})
                    last_processed_bucket = None
                connected_once = True
                self._update_engine_health(
                    worker_phase="connected_waiting_for_trade",
                    websocket_connected=True, connected_at=time.monotonic(),
                    # Preserve the last transport/close diagnostic across a
                    # successful reconnect; clearing it here hid the cause.
                    reconnect_count=total_reconnects,
                )
                # Match the previously observed working public-feed protocol:
                # send the market symbol as plain text after the socket opens.
                # This is a read-only market subscription, never an order action.
                # The shared read-only worker already sent every subscription
                # on this exact socket. Sending again here would duplicate feeds.
                if not shared_stream_active:
                    try:
                        subscribe_broadcast_symbols(ws, subscription_symbols)
                    except Exception as subscribe_exc:
                        detail = "{}: {}".format(
                            type(subscribe_exc).__name__, str(subscribe_exc)[:180]
                        )
                        socket_diagnostics["error"] = detail
                        self._update_engine_health(
                            worker_phase="reconnecting", websocket_connected=False,
                            last_stream_error="subscription_send_failed: " + detail,
                        )
                        raise
                worker_tls = shared_market_worker.status() if shared_stream_active else {}
                if shared_stream_active:
                    self._update_engine_health(
                        tls_trust_source=worker_tls.get("tls_trust_source"),
                        tls_android_system_ca_count=worker_tls.get("tls_android_system_ca_count"),
                        tls_certificate_verification=worker_tls.get("tls_certificate_verification"),
                        tls_hostname_verification=worker_tls.get("tls_hostname_verification"),
                        transport_route=worker_tls.get("transport_route"),
                        shared_websocket_owner="read_only_market_data_worker",
                        shared_websocket=True,
                    )
                Clock.schedule_once(
                    lambda dt: self.update_auto_status(
                        "وب‌سوکت مشترک پایش و موتور متصل شد: " + symbol + ". "
                        "در حال بررسی پیوستگی داده‌ها؛ در صورت نبود شکاف، "
                        "کندل‌های معتبر قبلی حفظ می‌شوند."
                    ), 0
                )

            def on_message(ws, message):
                nonlocal last_processed_bucket, last_progress_count
                nonlocal last_status_update, received_messages, valid_messages, control_messages, retry_attempt
                nonlocal startup_recovered_open_symbol, reconnect_force_close_symbol
                received_messages += 1
                self._update_engine_health(received_messages=received_messages)
                # This socket is a market-wide broadcast. Parse each event's
                # own symbol first: activity in any market proves the socket is
                # alive, even when the selected low-volume symbol has no trade.
                parsed = parse_trade_message(message)
                if self.auto_stop_event.is_set():
                    return
                if not parsed.get("ok") and parsed.get("reason") == "non_trade_event":
                    control_messages += 1
                    self._update_engine_health(control_messages=control_messages)
                    now = time.monotonic()
                    if now - last_status_update >= 10:
                        last_status_update = now
                        status = (
                            "اتصال برقرار است؛ پیام‌های کنترلی/غیرمعاملاتی نادیده گرفته شدند. "
                            "دریافتی: {} | پیام کنترلی: {} | معامله معتبر: {}. "
                            "این پیام‌ها وارد کندل‌سازی نمی‌شوند."
                        ).format(received_messages, control_messages, valid_messages)
                        Clock.schedule_once(
                            lambda dt, value=status: self.update_auto_status(value), 0
                        )
                    return
                if not parsed.get("ok"):
                    now = time.monotonic()
                    if now - last_status_update >= 10:
                        last_status_update = now
                        top_level_keys = parsed.get("top_level_keys", [])
                        key_summary = ",".join(str(key) for key in top_level_keys)[:100]
                        status = (
                            "یک پیام بازار قابل‌استفاده نبود و فقط همان پیام نادیده گرفته شد؛ "
                            "پردازش پیام‌های بعدی ادامه دارد. دریافتی: {} | معتبر: {} | "
                            "علت: {} | کلیدهای پیام: {}"
                        ).format(received_messages, valid_messages,
                                 str(parsed.get("reason", "unknown"))[:48],
                                 key_summary or "نامشخص")
                        Clock.schedule_once(
                            lambda dt, value=status: self.update_auto_status(value), 0
                        )
                    return
                # A structurally valid but old replay is not live market data.
                # Do not refresh the watchdog, tick-level exits, or scan freshness
                # from events more than 30 seconds behind the device clock.
                if not is_trade_timestamp_fresh(parsed.get("timestamp_ms")):
                    now = time.monotonic()
                    if now - last_status_update >= 10:
                        last_status_update = now
                        status = (
                            "پیام بازار دریافت شد، اما زمان آن بیش از ۳۰ ثانیه کهنه است؛ "
                            "برای جلوگیری از قیمت‌گذاری اشتباه نادیده گرفته شد."
                        )
                        Clock.schedule_once(
                            lambda dt, value=status: self.update_auto_status(value), 0
                        )
                    return
                valid_messages += 1
                self._update_engine_health(
                    valid_market_trades=valid_messages,
                    last_any_market_trade_at=time.monotonic(),
                )
                # Only a fresh, fully validated broadcast trade refreshes liveness.
                # Only the selected symbol may enter its candle builder.
                # Accept only the exact symbols subscribed on this socket.
                # Each market has its own candle builder and technical snapshot.
                event_symbol = parsed.get("symbol")
                if event_symbol not in subscription_symbols:
                    return
                event_timestamp_ms = parsed.get("timestamp_ms")
                # Ingest this symbol's event before advancing its candle watermark.
                # add_trade() must see delayed same-bucket prints while the candle is
                # still forming; finalizing first can turn a valid candle-only update
                # into late_after_finalization and break the contiguous warm-up.
                if event_symbol != symbol:
                    counts = dict(
                        getattr(self, "auto_health", {}).get(
                            "secondary_symbol_trade_counts", {}
                        )
                    )
                    counts[event_symbol] = int(counts.get(event_symbol, 0)) + 1
                    self._update_engine_health(secondary_symbol_trade_counts=counts)
                    secondary_update = coordinator.on_trade(
                        parsed, received_at=time.monotonic()
                    )
                    if secondary_update.get("accepted") and isinstance(event_timestamp_ms, int) and not isinstance(event_timestamp_ms, bool):
                        finalize_market_candles(event_timestamp_ms, event_symbol)
                    if not secondary_update.get("accepted") or secondary_update.get("candle_only"):
                        # A delayed same-minute print may refine OHLCV, but it
                        # is not a live mark and must not enter tick reconciliation.
                        return
                    is_startup_recovered_position = (
                        startup_recovered_open_symbol == event_symbol
                    )
                    startup_recovery = bool(
                        is_startup_recovered_position
                        and startup_recovery_requires_flatten
                    )
                    if is_startup_recovered_position:
                        startup_recovered_open_symbol = None
                    reconnect_force_close = reconnect_force_close_symbol == event_symbol
                    if reconnect_force_close:
                        reconnect_force_close_symbol = None
                    try:
                        tick_event = coordinator.reconcile_tick(
                            engine, parsed,
                            gap_detected=bool(secondary_update.get("gap_detected")),
                            risk_gap_detected=effective_position_risk_gap(
                                secondary_update,
                                persisted_position_recovery=startup_recovery,
                                reconnect_force_close=reconnect_force_close,
                            ),
                        )
                        if tick_event:
                            self._persist_paper_engine_state(engine)
                            trade = tick_event.get("trade")
                            if trade:
                                message_text = (
                                    "خروج حفاظتی موقعیت آزمایشی {}: علت={}؛ سود/زیان خالص={:.4f} USDT."
                                ).format(event_symbol, trade.get("reason", "UNKNOWN"),
                                         trade.get("net_pnl", 0.0))
                            else:
                                message_text = "موتور آزمایشی به دلیل رویداد حفاظتی متوقف شد."
                            if tick_event.get("halted"):
                                halt_reason = tick_event.get("halt_reason", "SAFETY")
                                if paper_halt_requires_worker_stop(
                                    halted=True, halt_reason=halt_reason
                                ):
                                    message_text += " موتور متوقف است: {}.".format(halt_reason)
                                    self.auto_stop_event.set()
                                else:
                                    # DATA_GAP has already flattened the paper position.
                                    # Keep the read-only stream alive so a fresh, contiguous
                                    # 23-candle window can be collected before safe re-arm.
                                    message_text += (
                                        " موقعیت بسته شد؛ دریافت داده ادامه دارد تا "
                                        "۲۳ کندل پیوستهٔ تازه ساخته شود. تا آن زمان ورود قفل است."
                                    )
                                    self._update_engine_health(
                                        worker_phase="data_gap_rebuilding_history",
                                        builder_ready=False,
                                    )
                            Clock.schedule_once(
                                lambda dt, value=message_text: self.update_auto_status(value), 0
                            )
                            if self.auto_stop_event.is_set():
                                _safe_close_websocket(ws)
                                return
                    except Exception as secondary_exc:
                        try:
                            engine.emergency_close(
                                "secondary tick reconciliation failure: {}".format(type(secondary_exc).__name__),
                                exit_source="SECONDARY_TICK_RECONCILIATION_FAILURE",
                            )
                            self._persist_paper_engine_state(engine)
                        except Exception:
                            pass
                        self.auto_stop_event.set()
                        try:
                            _safe_close_websocket(ws)
                        except Exception:
                            pass
                        Clock.schedule_once(
                            lambda dt, value=type(secondary_exc).__name__: self.update_auto_status(
                                "خطای مدیریت ریسک نماد دوم؛ موتور برای ایمنی متوقف شد: " + value
                            ), 0
                        )
                        return
                    self._update_engine_health(
                        per_symbol_health=coordinator.status(),
                        candidate_symbols=[
                            item["symbol"] for item in coordinator.candidate_snapshots()
                        ],
                    )
                    return
                update = coordinator.on_trade(parsed, received_at=time.monotonic())
                if update.get("accepted") and isinstance(event_timestamp_ms, int) and not isinstance(event_timestamp_ms, bool):
                    finalize_market_candles(event_timestamp_ms, event_symbol)
                if update.get("candle_only"):
                    # Delayed same-minute prints refine OHLCV only. Do not
                    # refresh selected-market liveness or the live price chart.
                    return
                # Rejected events (duplicate/old sequence or candle order) must
                # not refresh selected-market liveness or repaint the live mark.
                # A valid live trade remains usable even while candle warm-up runs.
                if update.get("accepted"):
                    live_price = float(parsed["price"])
                    Clock.schedule_once(
                        lambda _dt, value=live_price: self.update_live_price_chart(value), 0
                    )
                    selected_trade_count = int(
                        getattr(self, "auto_health", {}).get("selected_symbol_trade_count", 0)
                    ) + 1
                    self._update_engine_health(
                        selected_symbol_trade_count=selected_trade_count,
                        last_selected_symbol_trade_at=time.monotonic(),
                    )
                candle_health = builder.status()
                rejection_counts = candle_health.get("rejection_reasons", {})
                self._update_engine_health(
                    reconnect_partial_buckets_discarded=int(candle_health.get("partial_buckets_discarded", 0)),
                    reconnect_history_clear_count=int(candle_health.get("history_clear_count", 0)),
                    reconnect_last_reset_reason=str(candle_health.get("last_reset_reason", ""))[:80],
                    reconnect_last_gap_missing_minutes=candle_health.get("last_gap_missing_minutes"),
                    reconnect_last_history_clear_reason=str(candle_health.get("last_history_clear_reason", ""))[:100],
                    duplicate_sequence_rejections=int(rejection_counts.get("duplicate_sequence", 0)),
                    older_sequence_rejections=int(rejection_counts.get("older_sequence", 0)),
                    out_of_order_rejections=int(rejection_counts.get("out_of_order", 0)),
                )
                # A restored cache may support indicators while the first live
                # bucket is forming because that incomplete row is excluded.
                # At its close the builder discards it and signals a gap, so the
                # old cache is archived rather than joined across a missing minute.
                if update.get("gap_detected"):
                    # Keep the invalidated candles for diagnosis. They are
                    # moved out of the active cache so a later launch cannot
                    # mistake a known-discontinuous history for live continuity.
                    try:
                        archive_candle_cache(
                            getattr(self, "auto_candle_cache_path", ""),
                            "confirmed_gap", int(time.time() * 1000),
                        )
                    except (OSError, TypeError, ValueError):
                        # A failed archive must not affect market processing;
                        # the continuity gate still blocks use of stale rows.
                        pass
                    self.auto_candle_cache_last_open_time = None
                    # The analysis window may restart at zero after a confirmed
                    # gap, but the SQLite archive is intentionally cumulative.
                    # Publish both counts separately so the UI never implies
                    # that historical candles were deleted.
                    durable_total = count_closed_candles(
                        self.auto_candle_archive_path, symbol, builder.interval_ms
                    )
                    self._update_engine_health(
                        candle_count=0,
                        durable_candle_count=durable_total,
                        builder_ready=False,
                    )
                elif update.get("accepted") and builder.closed:
                    cached_open_time = builder.closed[-1][0]
                    if cached_open_time != getattr(self, "auto_candle_cache_last_open_time", None):
                        try:
                            cache_rows = validate_closed_candles(
                                list(builder.closed), int(time.time() * 1000),
                                interval_ms=builder.interval_ms,
                                limit=builder.closed.maxlen,
                            )
                            if len(cache_rows) >= 1:
                                durable_count = record_closed_candles(
                                    self.auto_candle_archive_path, symbol, cache_rows,
                                    interval_ms=builder.interval_ms,
                                )
                                save_candle_cache(
                                    self.auto_candle_cache_path, symbol, cache_rows
                                )
                                self.auto_candle_cache_last_open_time = cache_rows[-1][0]
                                self._update_engine_health(durable_candle_count=durable_count)
                        except Exception as cache_exc:
                            # Cache is an optimization only; a cache-write error
                            # must not corrupt paper-engine state or enable stale data.
                            now = time.monotonic()
                            if now - last_status_update >= 10:
                                last_status_update = now
                                Clock.schedule_once(
                                    lambda dt, name=type(cache_exc).__name__, detail=str(cache_exc)[:120]: self.update_auto_status(
                                        "ذخیره تاریخچه کندل ناموفق بود؛ تحلیل فقط با داده زنده معتبر ادامه می‌یابد: "
                                        + name + (": " + detail if detail else "")
                                    ), 0
                                )
                self._update_engine_health(
                    candle_count=int(builder.status().get("contiguous_closed_candles", 0)),
                    retained_closed_candle_count=int(builder.status().get("closed_candles", 0)),
                    builder_ready=bool(builder.is_ready),
                )
                if not update.get("accepted"):
                    now = time.monotonic()
                    if now - last_status_update >= 10:
                        last_status_update = now
                        status = (
                            "پیام معتبر دریافت شد، اما برای کندل‌سازی رد شد. "
                            "معتبر: {} | کندل بسته: {}/23 | علت: {}"
                        ).format(valid_messages, builder.status()["closed_candles"],
                                 str(update.get("reason", "unknown"))[:48])
                        Clock.schedule_once(
                            lambda dt, value=status: self.update_auto_status(value), 0
                        )
                    return
                candle_status = builder.status()
                if builder.is_ready:
                    selected_phase = "analysis_ready_waiting_for_scan"
                elif builder.monitor_ready:
                    selected_phase = "preliminary_monitoring"
                else:
                    selected_phase = "collecting_selected_symbol_candles"
                self._update_engine_health(
                    worker_phase=selected_phase,
                    # Report readiness separately from retained archive/cache size.
                    candle_count=int(candle_status.get("contiguous_closed_candles", 0)),
                    retained_closed_candle_count=int(candle_status.get("closed_candles", 0)),
                    builder_ready=bool(builder.is_ready),
                )
                # Surface periodic stream and warm-up diagnostics while preserving
                # the v1.22 persistence, tick-level protection and signal gates.
                if not update.get("ready"):
                    now = time.monotonic()
                    if now - last_status_update >= 10:
                        last_status_update = now
                        stream_status = builder.status()
                        durable_total = count_closed_candles(
                            self.auto_candle_archive_path, symbol, builder.interval_ms
                        )
                        status_text = (
                            "جریان معاملات فعال است. کندل‌های ذخیره‌شده در آرشیو: {} | "
                            "کندل‌های پیوستهٔ معتبر برای تحلیل: {}/23 | "
                            "پیام دریافتی: {} | معتبر: {} | ردشده: {} | شکاف: {} | "
                            "علت ردها: {} | اتصال‌مجدد: {} | حذف کندل ناقص: {} | "
                            "پاک‌سازی تاریخچهٔ تحلیلی: {} | آخرین علت بازنشانی: {}. "
                            "آرشیو با شکاف داده پاک نمی‌شود؛ تحلیل فقط از تاریخچهٔ پیوسته استفاده می‌کند."
                        ).format(durable_total, stream_status["contiguous_closed_candles"],
                                 received_messages, valid_messages,
                                 stream_status["rejected_trades"], stream_status["gaps"],
                                 ",".join("{}={}".format(k, v) for k, v in
                                          sorted(stream_status["rejection_reasons"].items()))
                                 or "ندارد", stream_status["reconnect_count"],
                                 stream_status["partial_buckets_discarded"],
                                 stream_status["history_clear_count"],
                                 stream_status["last_reset_reason"])
                        preliminary = builder.preliminary_trend()
                        if preliminary is not None:
                            trend_names = {"UP": "صعودی", "DOWN": "نزولی", "FLAT": "خنثی"}
                            status_text += (
                                " روند مقدماتی ۵ کندل: {} ({:+.3f}٪). "
                                "این فقط پایش است و سیگنال یا اجازه معامله نیست."
                            ).format(trend_names[preliminary["trend"]],
                                     preliminary["change_pct"])
                        Clock.schedule_once(
                            lambda dt, value=status_text: self.update_auto_status(value), 0
                        )
                    closed_count = int(update.get("closed_candles", 0))
                    if closed_count != last_progress_count and (
                            closed_count == 0 or closed_count % 5 == 0):
                        last_progress_count = closed_count
                        progress = (
                            "در حال آماده‌سازی موتور | {} | کندل بسته معتبر: {}/۲۳ | "
                            "{} | تحلیل و ورود آزمایشی فقط پس از ۲۳ کندل معتبر فعال می‌شود."
                        ).format(symbol, min(closed_count, 23),
                                 "پایش اولیه فعال است" if builder.monitor_ready else "در انتظار ۵ کندل اولیه")
                        Clock.schedule_once(
                            lambda dt, value=progress: self.update_auto_status(value), 0
                        )
                # A validated, fresh trade after a candle gap must still be
                # checked against an existing position's stop/target. The gap
                # blocks indicator analysis and new entries, not risk exits.
                if update.get("gap_detected"):
                    last_processed_bucket = None
                    status = builder.status()
                    gap_message = (
                        "شکاف زمانی در داده بازار شناسایی شد؛ ورود تا تشکیل تاریخچهٔ پیوسته مسدود است. "
                        "کندل معتبر: {}/۲۳ | تعداد شکاف‌ها: {} | دقایق ازدست‌رفته: {} | "
                        "علت پاک‌سازی: {} | داده ردشده: {}"
                    ).format(status["closed_candles"], status["gaps"],
                             status.get("last_gap_missing_minutes")
                             if status.get("last_gap_missing_minutes") is not None else "ثبت‌نشده",
                             status.get("last_history_clear_reason") or "ثبت‌نشده",
                             status["rejected_trades"])
                    Clock.schedule_once(
                        lambda dt, value=gap_message: self.update_auto_status(value), 0
                    )
                # Every accepted, fresh trade may manage an open paper position,
                # including the first tick that reveals a candle-history gap.
                try:
                    is_startup_recovered_position = (
                        startup_recovered_open_symbol == symbol
                    )
                    startup_recovery = bool(
                        is_startup_recovered_position
                        and startup_recovery_requires_flatten
                    )
                    if is_startup_recovered_position:
                        startup_recovered_open_symbol = None
                    reconnect_force_close = reconnect_force_close_symbol == symbol
                    if reconnect_force_close:
                        reconnect_force_close_symbol = None
                    tick_event = coordinator.reconcile_tick(
                        engine, parsed,
                        gap_detected=bool(update.get("gap_detected")),
                        risk_gap_detected=effective_position_risk_gap(
                            update,
                            persisted_position_recovery=startup_recovery,
                            reconnect_force_close=reconnect_force_close,
                        ),
                    )
                    # process_tick mutates last_price, excursion extrema and the
                    # trailing stop even when it returns no exit event. Checkpoint
                    # an open position at least once per second so a sudden process
                    # death cannot leave the durable stop materially behind memory.
                    # Any close/halt event is persisted immediately, without throttle.
                    tick_checkpoint_now = time.monotonic()
                    tick_checkpoint_due = (
                        engine.position is not None
                        and tick_checkpoint_now - float(getattr(
                            self, "_last_paper_position_checkpoint", 0.0
                        )) >= 1.0
                    )
                    if tick_event or tick_checkpoint_due:
                        self._persist_paper_engine_state(engine)
                        if engine.position is not None:
                            self._last_paper_position_checkpoint = tick_checkpoint_now
                    if tick_event:
                        last_processed_bucket = parsed["timestamp_ms"] - parsed["timestamp_ms"] % 60_000
                        trade = tick_event["trade"]
                        tick_message = "خروج حفاظتی معامله آزمایشی: {}؛ سود/زیان خالص={:.4f} USDT.".format(trade["reason"], trade["net_pnl"])
                        if tick_event["halted"]:
                            halt_reason = tick_event.get("halt_reason", "SAFETY")
                            if paper_halt_requires_worker_stop(
                                halted=True, halt_reason=halt_reason
                            ):
                                tick_message += " موتور به‌دلیل توقف ایمنی متوقف شد: {}.".format(halt_reason)
                                self.auto_stop_event.set()
                            else:
                                # Keep this WebSocket session alive during DATA_GAP
                                # recovery; periodic_paper_scan re-arms only after
                                # the selected builder passes its 23-candle gate.
                                tick_message += (
                                    " موقعیت بسته شد؛ جریان داده برای بازسازی "
                                    "۲۳ کندل پیوسته ادامه دارد و ورود فعلاً قفل است."
                                )
                                self._update_engine_health(
                                    worker_phase="data_gap_rebuilding_history",
                                    builder_ready=False,
                                    candle_count=int(builder.status().get("contiguous_closed_candles", 0)),
                                    retained_closed_candle_count=int(builder.status().get("closed_candles", 0)),
                                )
                        Clock.schedule_once(lambda dt, value=tick_message: self.update_auto_status(value), 0)
                        if self.auto_stop_event.is_set():
                            _safe_close_websocket(ws)
                            return
                except Exception as persist_exc:
                    try:
                        engine.emergency_close(
                            "tick persistence failure: {}".format(type(persist_exc).__name__),
                            exit_source="TICK_PERSISTENCE_FAILURE",
                        )
                        self._persist_paper_engine_state(engine)
                    except Exception:
                        pass
                    self.auto_stop_event.set()
                    try:
                        _safe_close_websocket(ws)
                    except Exception:
                        pass
                    Clock.schedule_once(lambda dt, value=type(persist_exc).__name__: self.update_auto_status(
                        "خطای مدیریت موقعیت؛ موتور برای ایمنی متوقف شد: " + value), 0)
                    return
                # A gap invalidates indicators; after protective position handling,
                # stop here so no new entry can use discontinuous candle history.
                if update.get("gap_detected"):
                    return
                # The coordinator owns one independent builder and snapshot per
                # subscribed symbol. The UI's selected-symbol indicators remain
                # tied to the selected market only.
                technical = coordinator.states[symbol].get("latest_technical")
                if technical:
                    Clock.schedule_once(
                        lambda dt, value=dict(technical): self.update_technical_labels(value), 0
                    )
                elif coordinator.states[symbol].get("last_analysis_error"):
                    diagnostic = str(coordinator.states[symbol]["last_analysis_error"])[:180]
                    Clock.schedule_once(
                        lambda dt, value=diagnostic: self.update_auto_status(
                            "تحلیل نماد انتخاب‌شده ناموفق بود؛ ورود آن نماد مسدود است: " + value
                        ), 0
                    )
                self._update_engine_health(
                    per_symbol_health=coordinator.status(),
                    candidate_symbols=[
                        item["symbol"] for item in coordinator.candidate_snapshots()
                    ],
                )

            def on_error(ws, error):
                detail = "{}: {}".format(type(error).__name__, str(error)[:180])
                socket_diagnostics["error"] = detail
                # A proxy can present a different, untrusted certificate chain.
                # Retry the same endpoint directly, without weakening TLS checks.
                cert_failure = (
                    isinstance(error, ssl.SSLCertVerificationError)
                    or "CERTIFICATE_VERIFY_FAILED" in str(error)
                )
                if cert_failure:
                    market_connection_state["bypass_proxy"] = True
                    verify_code = getattr(error, "verify_code", None)
                    verify_message = getattr(error, "verify_message", "")
                    self._update_engine_health(
                        tls_last_failure="certificate_verification",
                        tls_verify_code=(
                            int(verify_code)
                            if isinstance(verify_code, int) and not isinstance(verify_code, bool)
                            else None
                        ),
                        tls_verify_message=str(verify_message or str(error))[:180],
                    )
                self._update_engine_health(
                    worker_phase="reconnecting",
                    websocket_connected=False,
                    last_stream_error=detail,
                    transport_route=(
                        "direct_no_proxy_retry"
                        if market_connection_state.get("bypass_proxy")
                        else "default_proxy_policy"
                    ),
                )
                Clock.schedule_once(
                    lambda dt, value=detail: self.update_auto_status(
                        "خطای جریان معاملات؛ تلاش برای اتصال مجدد. علت: " + value
                    ), 0
                )

            def on_close(ws, close_status_code, close_message):
                phase = "after_open" if socket_diagnostics["opened"] else "before_open"
                detail = "websocket_closed: phase={}; code={}; message={}".format(
                    phase, close_status_code,
                    str(close_message or "no close reason")[:100]
                )
                previous_error = socket_diagnostics.get("error")
                if previous_error:
                    detail += "; transport_error=" + str(previous_error)[:180]
                elif not socket_diagnostics["opened"]:
                    detail += "; transport_error=not_reported_by_websocket_client"
                self._update_engine_health(
                    worker_phase="reconnecting",
                    websocket_connected=False,
                    last_stream_error=detail,
                )
                if not self.auto_stop_event.is_set():
                    status_detail = "کد={}; پیام={}".format(
                        close_status_code, str(close_message or "بدون توضیح")[:100]
                    )
                    Clock.schedule_once(
                        lambda dt, value=detail: self.update_auto_status(
                            "جریان معاملات بسته شد؛ اتصال مجدد انجام می‌شود. " + value
                        ), 0
                    )

            scan_stop = threading.Event()

            def periodic_paper_scan():
                """Run scans independently of websocket callbacks, using only fresh snapshots."""
                last_scan = 0.0
                last_stale_notice = 0.0
                while not scan_stop.is_set():
                    if self.auto_stop_event.is_set():
                        return
                    # Wait the remaining part of the five-second interval rather
                    # than polling once per second (which made scans drift to 5–6s).
                    if last_scan > 0.0:
                        remaining = PAPER_SCAN_INTERVAL_SECONDS - (
                            time.monotonic() - last_scan
                        )
                        if remaining > 0.0 and scan_stop.wait(remaining):
                            return
                    now = time.monotonic()
                    # This is a completed periodic evaluation even when the
                    # 23-candle gate correctly yields no entry candidates.
                    # Refresh the diagnostic heartbeat here so an intentional
                    # warm-up is never misreported as a dead/stale scan thread.
                    last_scan = now
                    market_status = coordinator.status(now=now)
                    self._update_engine_health(
                        last_scan_at=last_scan,
                        per_symbol_health=market_status,
                    )
                    # The socket watchdog observes the whole broadcast, so a
                    # busy secondary market must not hide a prolonged silence on
                    # the market backing the open paper position. Use the same
                    # five-minute fail-closed window as reconnect reconciliation.
                    position = engine.position
                    if isinstance(position, dict):
                        position_symbol = position.get("symbol")
                        position_market = market_status.get(position_symbol, {})
                        position_age = position_market.get("last_trade_age_seconds")
                        if position_age is None:
                            opened_at = market_connection_state.get("opened_at")
                            position_stale = (
                                opened_at is not None and now - opened_at > MAX_CONTINUOUS_RECONNECT_SECONDS
                            )
                        else:
                            position_stale = (
                                not isinstance(position_age, (int, float))
                                or position_age < 0 or position_age > MAX_CONTINUOUS_RECONNECT_SECONDS
                            )
                        if position_stale:
                            current_position = engine.position
                            if (not isinstance(current_position, dict)
                                    or current_position.get("symbol") != position_symbol):
                                # A fresh tick may have closed the position while
                                # this scan thread was checking its market age.
                                position_stale = False
                        if position_stale:
                            try:
                                current_position = engine.position
                                stale_result = None
                                if (isinstance(current_position, dict)
                                        and current_position.get("symbol") == position_symbol
                                        and not engine.halted):
                                    # After the five-minute market-silence safety
                                    # window, conservatively assume the protective
                                    # stop was hit; do not award a hypothetical target
                                    # or keep an unmanaged paper position open.
                                    # Preserve the exact watchdog evidence on the closed
                                    # trade. This is diagnostic only: the fail-closed DATA_GAP
                                    # flattening and stop policy remain unchanged.
                                    current_position["exit_source"] = "POSITION_MARKET_STALE_WATCHDOG"
                                    current_position["last_trade_age_seconds_at_exit"] = (
                                        float(position_age)
                                        if isinstance(position_age, (int, float))
                                        and not isinstance(position_age, bool)
                                        and math.isfinite(float(position_age))
                                        and float(position_age) >= 0
                                        else (
                                            float(now - market_connection_state["opened_at"])
                                            if market_connection_state.get("opened_at") is not None
                                            and math.isfinite(float(now - market_connection_state["opened_at"]))
                                            and now >= market_connection_state["opened_at"]
                                            else None
                                        )
                                    )
                                    stale_result = engine.halt_for_data_gap(
                                        position_symbol, current_position.get("stop")
                                    )
                                    if stale_result is None and not engine.halted:
                                        engine.emergency_close(
                                            "position market stale; protective gap close failed",
                                            exit_source="POSITION_STALE_CLOSE_FAILURE",
                                        )
                                self._persist_paper_engine_state(engine)
                            except Exception as stale_exc:
                                try:
                                    engine.emergency_close(
                                        "position market stale: {}".format(
                                            type(stale_exc).__name__
                                        ),
                                        exit_source="POSITION_STALE_WATCHDOG_FAILURE",
                                    )
                                    self._persist_paper_engine_state(engine)
                                except Exception:
                                    pass
                            self.auto_stop_event.set()
                            Clock.schedule_once(
                                lambda dt, market=position_symbol: self.update_auto_status(
                                    "دادهٔ نماد دارای موقعیت باز {} بیش از ۵ دقیقه تازه نشد؛ "
                                    "برای ایمنی، نتیجه با فرض برخورد به حد ضرر محافظه‌کارانه ثبت شد "
                                    "و شبیه‌ساز متوقف شد.".format(market)
                                ), 0
                            )
                            # The shared worker owns the only market socket. A paper-engine
                            # safety halt must stop this consumer, not the independent
                            # read-only collector; keep it alive for diagnostics and fresh
                            # candle warm-up. Manual stop uses mode="stopped" elsewhere.
                            try:
                                save_market_monitor_intent(
                                    os.path.join(self.user_data_dir, "market-monitor-intent.json"),
                                    symbol, mode="paper_monitor",
                                )
                            except Exception as intent_error:
                                self._update_engine_health(
                                    monitor_intent_persist_error="{}: {}".format(
                                        type(intent_error).__name__, str(intent_error)[:120]
                                    )
                                )
                            return

                    # Recover DATA_GAP only after the selected market has
                    # rebuilt the required contiguous one-minute history window.
                    if engine.halted and engine.halt_reason == "DATA_GAP":
                        selected_history = coordinator.status(now=now).get(symbol, {})
                        if not paper_data_gap_history_ready(
                                halted=engine.halted,
                                halt_reason=engine.halt_reason,
                                has_position=engine.position is not None,
                                market_history_ready=(
                                    selected_history.get("market_history_ready") is True
                                ),
                        ):
                            if scan_stop.wait(0.25):
                                return
                            continue
                        risk_block = engine.data_gap_rearm_block_reason()
                        if risk_block is not None:
                            # Keep the collector alive while a daily/cumulative
                            # risk lock is active. Do not turn a recoverable
                            # history wait into a worker shutdown exception.
                            self._update_engine_health(
                                worker_phase="data_gap_recovery_waiting_for_risk_reset",
                                builder_ready=True,
                                candle_count=int(builder.status().get("contiguous_closed_candles", 0)),
                                retained_closed_candle_count=int(builder.status().get("closed_candles", 0)),
                            )
                            if scan_stop.wait(1.0):
                                return
                            continue
                        engine.rearm_after_data_gap()
                        self._persist_paper_engine_state(engine)
                        self._update_engine_health(
                            worker_phase="data_gap_recovered_waiting_for_scan",
                            builder_ready=True,
                            candle_count=int(builder.status().get("contiguous_closed_candles", 0)),
                            retained_closed_candle_count=int(builder.status().get("closed_candles", 0)),
                        )
                        Clock.schedule_once(
                            lambda dt: self.update_auto_status(
                                "تاریخچهٔ پیوسته و تازه آماده شد؛ توقف ناشی از شکاف داده رفع شد. "
                                "موتور فقط در حالت آزمایشی ادامه می‌دهد."
                            ), 0
                        )
                    candidates = coordinator.candidate_snapshots(now=now)
                    if not candidates:
                        # With no open position, an empty scan is a safe way to
                        # roll the UTC daily-risk baseline during candle warm-up.
                        # Never refresh from a stale mark while a position is open.
                        if engine.position is None and not engine.halted:
                            engine.process_scan([])
                            self._persist_paper_engine_state(engine)
                        # The market data and 23-candle gate may still be warming;
                        # publish this completed evaluation for accurate diagnostics.
                        last_scan = now
                        builder_status = builder.status()
                        builder_is_ready = bool(builder_status.get("ready", False))
                        self._update_engine_health(
                            worker_phase=(
                                "analysis_ready_no_candidates" if builder_is_ready
                                else "collecting_one_minute_history"
                            ),
                            last_scan_at=last_scan,
                            builder_ready=builder_is_ready,
                            candle_count=int(builder_status.get("contiguous_closed_candles", 0)),
                            retained_closed_candle_count=int(builder_status.get("closed_candles", 0)),
                            candidate_count=0,
                            candidate_symbols=[],
                            per_symbol_health=market_status,
                        )
                        if scan_stop.wait(0.25):
                            return
                        continue
                    preferred_symbol = (
                        engine.position.get("symbol") if isinstance(engine.position, dict) else symbol
                    )
                    technical = next(
                        (item for item in candidates if item.get("symbol") == preferred_symbol),
                        next((item for item in candidates if item.get("symbol") == symbol), candidates[0]),
                    )
                    age_value = market_status.get(technical["symbol"], {}).get("last_trade_age_seconds")
                    age = float(age_value) if isinstance(age_value, (int, float)) else 0.0
                    # Never open or manage a new position from an old market snapshot.
                    if age > 30.0:
                        if now - last_stale_notice >= 15.0:
                            last_stale_notice = now
                            Clock.schedule_once(
                                lambda dt, seconds=age: self.update_auto_status(
                                    "بررسی سیگنال به‌دلیل کهنگی داده متوقف شد؛ آخرین قیمت {} ثانیه قبل دریافت شده است. "
                                    "تا داده تازه برسد معامله‌ای باز نمی‌شود.".format(int(seconds))
                                ), 0
                            )
                        if scan_stop.wait(0.25):
                            return
                        continue
                    try:
                        if self.auto_stop_event.is_set():
                            return
                        result = engine.process_scan(candidates)
                        self._persist_paper_engine_state(engine)
                        last_scan = time.monotonic()
                        self._update_engine_health(
                            worker_phase="scanning", last_scan_at=last_scan,
                            candle_count=int(builder.status().get("contiguous_closed_candles", 0)),
                            retained_closed_candle_count=int(builder.status().get("closed_candles", 0)),
                            builder_ready=bool(builder.is_ready),
                            candidate_count=len(candidates),
                            candidate_symbols=[item["symbol"] for item in candidates],
                            per_symbol_health=market_status,
                        )
                        events = result.get("events", [])
                        event_text = ""
                        if events:
                            event = events[-1]
                            if event.get("event") == "OPENED":
                                pos = event["position"]
                                event_text = (
                                    "معامله مجازی باز شد: {} {}؛ حد ضرر: {:.8g}؛ آستانه فعال‌سازی تریلینگ: {:.8g}؛ اهرم: {}x."
                                ).format(pos["symbol"], "خرید" if pos["side"] == "BULLISH" else "فروش",
                                         pos["stop"], pos["target"], pos["leverage"])
                            elif event.get("event") == "CLOSED":
                                trade = event["trade"]
                                event_text = "معامله مجازی بسته شد: علت={}؛ سود/زیان خالص={:.4f} USDT.".format(
                                    trade["reason"], trade["net_pnl"]
                                )
                        if result.get("halted"):
                            scan_halt_reason = result.get("halt_reason") or engine.halt_reason
                            if paper_halt_requires_worker_stop(
                                halted=True, halt_reason=scan_halt_reason
                            ):
                                event_text += " توقف ایمنی فعال شد؛ موتور متوقف است و پایش مستقل داده ادامه دارد: {}.".format(
                                    scan_halt_reason or "نامشخص"
                                )
                                self.auto_stop_event.set()
                                # Keep the read-only market collector alive after
                                # a terminal paper-engine halt. The main consumer
                                # loop exits, while its cleanup sees paper_monitor
                                # intent and deliberately does not stop the socket.
                                try:
                                    save_market_monitor_intent(
                                        os.path.join(self.user_data_dir, "market-monitor-intent.json"),
                                        symbol, mode="paper_monitor",
                                    )
                                except Exception as intent_error:
                                    self._update_engine_health(
                                        monitor_intent_persist_error="{}: {}".format(
                                            type(intent_error).__name__, str(intent_error)[:120]
                                        )
                                    )
                            else:
                                # DATA_GAP is recoverable only after a fresh 23-candle
                                # window. Keep the stream alive; never treat this halt
                                # as a terminal stop just because process_scan reports it.
                                event_text += (
                                    " توقف موقت DATA_GAP؛ دریافت داده ادامه دارد تا "
                                    "تاریخچهٔ پیوسته و کنترل ریسک دوباره تأیید شوند."
                                )
                                self._update_engine_health(
                                    worker_phase="data_gap_rebuilding_history",
                                    builder_ready=bool(builder.is_ready),
                                    candle_count=int(builder.status().get("contiguous_closed_candles", 0)),
                                    retained_closed_candle_count=int(builder.status().get("closed_candles", 0)),
                                )
                        engine_state_text = (
                            "موتور آزمایشی متوقف است؛ علت: {} | جزئیات: {}"
                            if engine.halted else "موتور آزمایشی فعال است"
                        )
                        if engine.halted:
                            engine_state_text = engine_state_text.format(
                                engine.halt_reason or "نامشخص", engine.halt_detail or "بدون جزئیات"
                            )
                        message_text = (
                            engine_state_text + " | {}\nسیگنال آخر: {} | قیمت: {:.8g}\n"
                            "آخرین داده: {:.0f} ثانیه قبل | سرمایه مجازی: {:.4f} USDT | معاملات بسته: {}\n"
                            "وضعیت ورود: {}\nسقف زیان هر معامله ۱ USDT؛ اهرم حداکثر ۳ برابر.\n{}"
                        ).format(technical["symbol"], technical["signal"], technical["price"], age,
                                 result["equity"], result["closed_trades"],
                                 diagnose_signal(technical), event_text)
                        Clock.schedule_once(
                            lambda dt, value=message_text: self.update_auto_status(value), 0
                        )
                    except Exception as scan_exc:
                        # A failed DATA_GAP re-arm may have deliberately promoted
                        # the halt to MAX_LOSS or DAILY_MAX_LOSS. Preserve that
                        # durable risk reason; do not overwrite it with EMERGENCY_STOP.
                        preserve_lock = paper_halt_should_preserve_existing_lock(
                            halted=engine.halted,
                            halt_reason=engine.halt_reason,
                            has_position=engine.position is not None,
                        )
                        preserved_reason = engine.halt_reason if preserve_lock else None
                        try:
                            if preserve_lock:
                                self._persist_paper_engine_state(engine)
                            else:
                                engine.emergency_close(
                                    "periodic scan failure: {}".format(type(scan_exc).__name__),
                                    exit_source="PERIODIC_SCAN_FAILURE",
                                )
                                self._persist_paper_engine_state(engine)
                        except Exception:
                            pass
                        self.auto_stop_event.set()
                        # A paper-engine failure must not tear down the independent
                        # read-only market collector. Persist monitor-only intent before
                        # this consumer exits; the shared worker remains the sole socket
                        # owner and continues collecting real market data.
                        try:
                            save_market_monitor_intent(
                                os.path.join(self.user_data_dir, "market-monitor-intent.json"),
                                symbol, mode="paper_monitor",
                            )
                        except Exception as intent_error:
                            self._update_engine_health(
                                monitor_intent_persist_error="{}: {}".format(
                                    type(intent_error).__name__, str(intent_error)[:120]
                                )
                            )
                        if preserved_reason == "MAX_LOSS":
                            stop_message = "قفل ایمنی قدیمی یا وضعیت نامعتبر فعال است؛ قفل حفظ شد و موتور متوقف ماند."
                        elif preserved_reason == "DAILY_MAX_LOSS":
                            stop_message = "قفل سقف زیان روزانه فعال است؛ قفل حفظ شد و موتور متوقف ماند."
                        elif preserved_reason == "EMERGENCY_STOP":
                            stop_message = "توقف اضطراری قبلی حفظ شد؛ موتور متوقف ماند."
                        else:
                            stop_message = (
                                "خطای بررسی دوره‌ای؛ موتور برای ایمنی متوقف شد: "
                                + type(scan_exc).__name__
                            )
                        Clock.schedule_once(
                            lambda dt, value=stop_message: self.update_auto_status(value), 0
                        )
                        return

            # Attach the paper engine to the already-running read-only worker. If its collector
            # continued through an app/activity background interval, its builder
            # is newer than the cache restored when this paper consumer started.
            # Adopt that exact builder before transferring candle ownership; do
            # not interpret the consumer's detached interval as missing market data.
            app = shared_market_worker
            self.auto_ws = app
            worker_builder = getattr(shared_market_worker, "builder", None)
            if getattr(worker_builder, "symbol", None) != symbol:
                raise RuntimeError(
                    "shared worker candle builder is unavailable for selected symbol"
                )
            builder = worker_builder
            coordinator.adopt_builder(symbol, builder)
            self.auto_candle_builder = builder
            self.auto_candle_cache_last_open_time = (
                builder.closed[-1][0] if builder.closed else None
            )
            adopted_status = builder.status()
            self._update_engine_health(
                candle_builder_handoff="shared_worker_builder_adopted",
                candle_count=int(adopted_status.get("contiguous_closed_candles", 0)),
                retained_closed_candle_count=int(adopted_status.get("closed_candles", 0)),
                builder_ready=bool(adopted_status.get("ready", False)),
            )
            # Both consumers may build their own in-memory diagnostics from
            # the same raw frame, but only the engine writes the shared durable
            # candle archive/cache. Defer ownership until every engine setup
            # step has succeeded, so failed startup leaves monitor persistence intact.
            shared_market_worker.set_external_candle_consumer(True)
            shared_stream_active = True
            shared_event_queue = queue.Queue(maxsize=8192)
            shared_queue_overflow = threading.Event()

            def forward_shared_event(event, ws, message):
                try:
                    shared_event_queue.put_nowait((event, ws, message))
                except queue.Full:
                    # Never silently drop ticks that may protect an open position.
                    # The consumer performs the safety close before setting stop.
                    shared_queue_overflow.set()

            shared_market_worker.add_event_listener(forward_shared_event)
            scan_thread = threading.Thread(
                target=periodic_paper_scan, daemon=True
            )
            scan_thread.start()
            handled_open_sockets = set()
            last_shared_worker_health_sync = 0.0
            try:
                # The worker may have connected before this listener was attached.
                # Replay its current open state once; later reconnects arrive as events.
                initial_status = shared_market_worker.status()
                initial_ws = getattr(shared_market_worker, "_ws", None)
                if initial_status.get("websocket_connected") and initial_ws is not None:
                    shared_event_queue.put(("open", initial_ws, None))
                while not self.auto_stop_event.is_set():
                    if shared_queue_overflow.is_set():
                        try:
                            if engine.position is not None:
                                engine.emergency_close(
                                    "shared market stream queue overflow; tick continuity lost",
                                    exit_source="SHARED_STREAM_QUEUE_OVERFLOW",
                                )
                            else:
                                engine.halt_for_data_gap(
                                    symbol, getattr(engine, "position", {}).get("stop")
                                    if isinstance(engine.position, dict) else None
                                )
                            self._persist_paper_engine_state(engine)
                        except Exception:
                            try:
                                engine.emergency_close(
                                    "shared market stream queue overflow safety fallback",
                                    exit_source="SHARED_STREAM_QUEUE_OVERFLOW_FALLBACK",
                                )
                                self._persist_paper_engine_state(engine)
                            except Exception:
                                pass
                        self.auto_stop_event.set()
                        # The engine consumer has lost continuity, not the
                        # read-only collector. Keep collecting for diagnostics and
                        # fresh candle warm-up after the paper engine is safely halted.
                        try:
                            save_market_monitor_intent(
                                os.path.join(self.user_data_dir, "market-monitor-intent.json"),
                                symbol, mode="paper_monitor",
                            )
                        except Exception as intent_error:
                            self._update_engine_health(
                                monitor_intent_persist_error="{}: {}".format(
                                    type(intent_error).__name__, str(intent_error)[:120]
                                )
                            )
                        self._update_engine_health(
                            worker_phase="halted_shared_queue_overflow",
                            websocket_connected=False,
                            last_stream_error="shared_market_event_queue_full",
                        )
                        break
                    try:
                        event, event_ws, event_message = shared_event_queue.get(timeout=1.0)
                    except queue.Empty:
                        worker_status = shared_market_worker.status()
                        tls_updates = {
                            # Keep the diagnostic center in sync with the worker's
                            # actual socket telemetry. Previously only a small TLS
                            # subset crossed this boundary, so message/ping/pong
                            # timestamps appeared permanently empty even while the
                            # socket was receiving thousands of trades.
                            "tls_trust_source": worker_status.get("tls_trust_source"),
                            "tls_android_system_ca_count": worker_status.get("tls_android_system_ca_count"),
                            "tls_openssl_default_ca_count": worker_status.get("tls_openssl_default_ca_count"),
                            "tls_certificate_verification": worker_status.get("tls_certificate_verification"),
                            "tls_hostname_verification": worker_status.get("tls_hostname_verification"),
                            "tls_ca_bundle_sha256": worker_status.get("tls_ca_bundle_sha256"),
                            "tls_ca_cert_count": worker_status.get("tls_ca_cert_count"),
                            "tls_ca_crl_count": worker_status.get("tls_ca_crl_count"),
                            "tls_openssl_version": worker_status.get("tls_openssl_version"),
                            "tls_last_failure": worker_status.get("tls_last_failure"),
                            "tls_verify_code": worker_status.get("tls_verify_code"),
                            "tls_verify_message": worker_status.get("tls_verify_message"),
                            "transport_route": worker_status.get("transport_route"),
                            "websocket_connected": bool(worker_status.get("websocket_connected")),
                            "received_messages": worker_status.get("received_messages", 0),
                            "message_callback_count": worker_status.get("message_callback_count", 0),
                            "last_frame_length": worker_status.get("last_frame_length", 0),
                            "last_frame_preview": worker_status.get("last_frame_preview", ""),
                            "last_frame_parse_result": worker_status.get("last_frame_parse_result", ""),
                            "last_subscription_sent_at_ms": worker_status.get("last_subscription_sent_at_ms"),
                            "last_subscription_symbols_sent": worker_status.get("last_subscription_symbols_sent", []),
                            "last_message_received_at_ms": worker_status.get("last_message_received_at_ms"),
                            "websocket_ping_received": worker_status.get("websocket_ping_received", 0),
                            "websocket_pong_received": worker_status.get("websocket_pong_received", 0),
                            "websocket_ping_interval_seconds": worker_status.get("websocket_ping_interval_seconds", 30),
                            "websocket_ping_timeout_seconds": worker_status.get("websocket_ping_timeout_seconds", 20),
                            "last_ping_received_at_ms": worker_status.get("last_ping_received_at_ms"),
                            "last_pong_received_at_ms": worker_status.get("last_pong_received_at_ms"),
                            "valid_market_trades": worker_status.get("valid_market_trades", 0),
                            "valid_broadcast_trades": worker_status.get("valid_broadcast_trades", 0),
                            "last_valid_broadcast_trade_at_ms": worker_status.get("last_valid_broadcast_trade_at_ms"),
                            "last_valid_trade_at_ms": worker_status.get("last_valid_trade_at_ms"),
                            "last_trade_silence_seconds": worker_status.get("last_trade_silence_seconds"),
                            "last_socket_error": worker_status.get("last_socket_error", ""),
                            "last_close_code": worker_status.get("last_close_code"),
                            "last_close_reason": worker_status.get("last_close_reason", ""),
                            "last_disconnect_at_ms": worker_status.get("last_disconnect_at_ms"),
                            "last_connected_at_ms": worker_status.get("last_connected_at_ms"),
                            "last_reconnect_delay_seconds": worker_status.get("last_reconnect_delay_seconds"),
                            "connection_attempts": worker_status.get("connection_attempts", 0),
                            "successful_connections": worker_status.get("successful_connections", 0),
                        }
                        worker_error = (
                            worker_status.get("last_error")
                            or worker_status.get("last_socket_error")
                        )
                        tls_updates["last_stream_error"] = (
                            str(worker_error)[:180] if worker_error else ""
                        )
                        self._update_engine_health(**tls_updates)
                        if (
                            not shared_market_thread.is_alive()
                            or shared_market_worker.stop_event.is_set()
                            or worker_status.get("worker_phase") in (
                                "stopped", "unavailable", "stop_timeout"
                            )
                        ):
                            try:
                                if isinstance(engine.position, dict):
                                    engine.emergency_close(
                                        "shared market WebSocket worker exited; position data unavailable",
                                        exit_source="SHARED_MARKET_WORKER_EXIT",
                                    )
                                else:
                                    engine.halt_for_data_gap(symbol, None)
                                self._persist_paper_engine_state(engine)
                            except Exception:
                                try:
                                    engine.emergency_close(
                                        "shared market WebSocket worker exited; safety fallback",
                                        exit_source="SHARED_MARKET_WORKER_EXIT_FALLBACK",
                                    )
                                    self._persist_paper_engine_state(engine)
                                except Exception:
                                    pass
                            self.auto_stop_event.set()
                            # The shared socket failed, but the independent
                            # read-only monitor intent must survive this paper
                            # consumer's exit. Otherwise the finally block sees
                            # the old "paper" intent and stops the collector too,
                            # preventing candle recovery after a transient worker
                            # exit or process/activity restoration.
                            try:
                                save_market_monitor_intent(
                                    os.path.join(self.user_data_dir, "market-monitor-intent.json"),
                                    symbol, mode="paper_monitor",
                                )
                            except Exception as intent_error:
                                self._update_engine_health(
                                    monitor_intent_persist_error="{}: {}".format(
                                        type(intent_error).__name__, str(intent_error)[:120]
                                    )
                                )
                            self._update_engine_health(
                                worker_phase="shared_stream_unavailable",
                                websocket_connected=False,
                                last_stream_error=(
                                    worker_status.get("last_error")
                                    or worker_status.get("worker_exit_reason")
                                    or "shared_market_worker_exited"
                                ),
                            )
                            break
                        continue
                    # A frame may have been dropped while this item was being dequeued.
                    # Discard this item and let the next loop perform the fail-closed action.
                    if shared_queue_overflow.is_set():
                        continue
                    if event == "open":
                        socket_key = id(event_ws)
                        if socket_key not in handled_open_sockets:
                            handled_open_sockets.add(socket_key)
                            on_open(event_ws)
                    elif event == "message":
                        on_message(event_ws, event_message)
                        # A busy shared stream may never leave the queue empty.
                        # Refresh the worker's raw-frame telemetry on a bounded
                        # cadence here as well, otherwise diagnostics remain at
                        # zero even while the consumer is processing live trades.
                        if time.monotonic() - last_shared_worker_health_sync >= 1.0:
                            last_shared_worker_health_sync = time.monotonic()
                            worker_status = shared_market_worker.status()
                            self._update_engine_health(
                                worker_received_messages=worker_status.get("received_messages", 0),
                                message_callback_count=worker_status.get("message_callback_count", 0),
                                last_frame_length=worker_status.get("last_frame_length", 0),
                                last_frame_preview=worker_status.get("last_frame_preview", ""),
                                last_frame_parse_result=worker_status.get("last_frame_parse_result", ""),
                                last_message_received_at_ms=worker_status.get("last_message_received_at_ms"),
                                last_subscription_sent_at_ms=worker_status.get("last_subscription_sent_at_ms"),
                                last_subscription_symbols_sent=worker_status.get("last_subscription_symbols_sent", []),
                                websocket_ping_received=worker_status.get("websocket_ping_received", 0),
                                websocket_pong_received=worker_status.get("websocket_pong_received", 0),
                                last_ping_received_at_ms=worker_status.get("last_ping_received_at_ms"),
                                last_pong_received_at_ms=worker_status.get("last_pong_received_at_ms"),
                                valid_broadcast_trades=worker_status.get("valid_broadcast_trades", 0),
                                last_valid_broadcast_trade_at_ms=worker_status.get("last_valid_broadcast_trade_at_ms"),
                                successful_connections=worker_status.get("successful_connections", 0),
                                connection_attempts=worker_status.get("connection_attempts", 0),
                                last_connected_at_ms=worker_status.get("last_connected_at_ms"),
                                last_close_code=worker_status.get("last_close_code"),
                                last_close_reason=worker_status.get("last_close_reason", ""),
                                last_socket_error=worker_status.get("last_socket_error", ""),
                            )
                    elif event == "close":
                        close_info = event_message if isinstance(event_message, dict) else {}
                        on_close(
                            event_ws,
                            close_info.get("code"),
                            close_info.get("reason", ""),
                        )
                        break
            except Exception as shared_loop_exc:
                detail = "{}: {}".format(
                    type(shared_loop_exc).__name__, str(shared_loop_exc)[:160]
                )
                self._update_engine_health(
                    worker_phase="reconnecting",
                    websocket_connected=False,
                    last_stream_error="shared_stream_consumer: " + detail,
                )
                Clock.schedule_once(
                    lambda dt, value=detail: self.update_auto_status(
                        "خطای دریافت موتور از وب‌سوکت مشترک؛ اتصال پایش حفظ می‌شود: " + value
                    ), 0
                )
            finally:
                shared_market_worker.remove_event_listener(forward_shared_event)
                # The paper consumer no longer owns candle ingestion once its
                # listener is detached. Restore the worker's independent
                # read-only builder/persistence path so monitoring continues.
                shared_market_worker.set_external_candle_consumer(False)
                scan_stop.set()
                scan_thread.join(timeout=2.0)
                if self.auto_stop_event.is_set():
                    # A manual stop persists mode=stopped and owns collector shutdown.
                    # Safety halts persist mode=paper_monitor, so this consumer may
                    # exit while the independent read-only collector remains alive.
                    intent = load_market_monitor_intent(
                        os.path.join(self.user_data_dir, "market-monitor-intent.json")
                    )
                    if not intent or intent.get("mode") != "paper_monitor":
                        shared_market_worker.stop(reason="paper_engine_stopped")
                self.auto_ws = None
                self._update_engine_health(
                    websocket_connected=bool(
                        shared_market_worker.status().get("websocket_connected", False)
                    ) and not self.auto_stop_event.is_set(),
                    worker_phase=(
                        "stopping" if self.auto_stop_event.is_set()
                        else "reconnecting"
                    ),
                )
            # Reset backoff only after a genuinely stable session. Resetting it
            # on every single trade caused short-lived sockets to retry forever
            # at the minimum delay, amplifying transient Android DNS failures.
            opened_at = market_connection_state.get("opened_at")
            if opened_at is not None and time.monotonic() - opened_at >= 60.0:
                retry_attempt = 0
            if not self.auto_stop_event.is_set():
                Clock.schedule_once(
                    lambda dt: self.update_auto_status(
                        "اتصال قطع شد؛ تلاش مجدد پس از مکث کوتاه. پس از اتصال، " 
                        "پیوستگی کندل‌ها بررسی می‌شود؛ فقط در صورت وجود شکاف واقعی " 
                        "گرم‌سازی کامل از نو انجام خواهد شد."
                    ), 0
                )
                if not shared_stream_active:
                    self.auto_stop_event.wait(attempt_delay)

        # Preserve the reason for a safety halt instead of collapsing every
        # termination into an unexplained generic STOPPED state.
        halted = bool(getattr(engine, "halted", False))
        halt_reason = str(getattr(engine, "halt_reason", "") or "")
        halt_detail = str(getattr(engine, "halt_detail", "") or "")[:160]
        final_phase = "halted_by_safety" if halted else "stopped"
        self._update_engine_health(
            worker_phase=final_phase,
            websocket_connected=False,
            worker_stop_reason=(halt_reason + (": " + halt_detail if halt_detail else "")) if halted else "",
        )
        if halted:
            final_status = (
                "موتور به‌دلیل قفل ایمنی متوقف شد: {}. {} "
                "قفل ایمنی حفظ شده و هیچ سفارش واقعی ارسال نشده است."
            ).format(halt_reason or "علت ثبت‌نشده", halt_detail)
        else:
            final_status = (
                "رشتهٔ موتور متوقف شد؛ علت توقف در گزارش سلامت ثبت شده است. "
                "هیچ سفارش واقعی ارسال نشده است."
            )
        Clock.schedule_once(
            lambda dt, value=final_status: self.update_auto_status(value), 0
        )

    def update_live_price_chart(self, price):
        """Update the rolling chart on Kivy's UI thread from validated live trades."""
        chart = getattr(self, "live_price_chart", None)
        if chart is not None:
            chart.add_price(price)
        label = getattr(self, "live_price_label", None)
        if label is not None:
            try:
                label.text = "قیمت زنده: {:.8g} USDT".format(float(price))
            except (TypeError, ValueError, OverflowError):
                pass

    def update_technical_labels(self, technical):
        """Publish the 1m trigger and 5m/15m directional context."""
        self.latest_technical_analysis = dict(technical)
        signal = technical.get("signal", "NEUTRAL")
        labels = {"BULLISH": "صعودی", "BEARISH": "نزولی", "NEUTRAL": "خنثی"}
        timeframe = technical.get("timeframe_analysis")
        signals = timeframe.get("signals", {}) if isinstance(timeframe, dict) else {}
        five_signal = signals.get("5", "NEUTRAL") if isinstance(signals, dict) else "NEUTRAL"
        fifteen_signal = signals.get("15", "NEUTRAL") if isinstance(signals, dict) else "NEUTRAL"
        if getattr(self, "analysis_signal", None) is not None:
            self.analysis_signal.text = fa(
                "ورود: " + labels.get(signal, "خنثی")
                + " | ساختار ۵m: " + labels.get(five_signal, "خنثی")
                + " | ساختار ۱۵m: " + labels.get(fifteen_signal, "خنثی")
            )
        if getattr(self, "analysis_metrics", None) is not None:
            ranges = timeframe.get("risk_range_by_timeframe", {}) if isinstance(timeframe, dict) else {}
            five_range = ranges.get("5", 0.0) if isinstance(ranges, dict) else 0.0
            self.analysis_metrics.text = (
                "SMA10: {:.6g} | SMA20: {:.6g} | RSI14: {:.2f} | ATR1m: {:.6g} | Range5m: {:.6g}"
            ).format(technical["sma10"], technical["sma20"],
                     technical["rsi14"], technical["atr14"], float(five_range or 0.0))

    def open_paper_trade_history(self):
        """Display persisted paper trades read-only; never changes trading state."""
        body = BoxLayout(orientation="vertical", padding=dp(12), spacing=dp(8))
        scroll = ScrollView(do_scroll_x=False, bar_width=dp(4))
        rows = BoxLayout(orientation="vertical", spacing=dp(8), size_hint_y=None)
        rows.bind(minimum_height=rows.setter("height"))

        def add_row(message, height=dp(94), color=(0.88, 0.93, 0.98, 1)):
            label = Label(
                text=assistant_rtl_text(message), font_name=FONT_NAME,
                font_size=sp(12), markup=False, base_direction="ltr",
                text_language="ar", size_hint_y=None, height=height,
                halign="center", valign="middle",
                text_size=(Window.width - dp(64), None), color=color,
            )
            label.bind(texture_size=lambda widget, size: setattr(
                widget, "height", max(height, size[1] + dp(16))
            ))
            rows.add_widget(label)

        def number(value, default="—"):
            try:
                parsed = float(value)
                if not math.isfinite(parsed):
                    return default
                return "{:.8g}".format(parsed)
            except (TypeError, ValueError, OverflowError):
                return default

        state_path = os.path.join(self.user_data_dir, "paper-engine-state.json")
        try:
            with open(state_path, "r", encoding="utf-8") as state_file:
                state = json.load(state_file)
            if not isinstance(state, dict):
                raise ValueError("invalid paper state shape")
            trades = state.get("closed_trades", [])
            if not isinstance(trades, list):
                raise ValueError("invalid closed-trades history")
        except FileNotFoundError:
            trades = []
            state = {}
            add_row("هنوز فایل تاریخچه معاملات آزمایشی ایجاد نشده است.", dp(72),
                    (1, 0.72, 0.35, 1))
        except Exception as exc:
            trades = []
            state = {}
            add_row("خواندن تاریخچه ممکن نشد؛ اطلاعات دست‌نخورده باقی مانده است. علت: {}".format(
                type(exc).__name__
            ), dp(90), (1, 0.55, 0.42, 1))

        if isinstance(state, dict) and "closed_trades" in state:
            add_row("تعداد معاملات بسته‌شده ذخیره‌شده: {}".format(len(trades)), dp(44),
                    (0.35, 0.82, 1, 1))
            summary = summarize_closed_trades(trades, limit=10)
            factor = ("بدون زیان" if summary["profit_factor"] is None
                      else number(summary["profit_factor"]))
            add_row(
                "خلاصه ۱۰ معامله آخر (رکوردهای معتبر)\n"
                "برد: {} | باخت: {} | سربه‌سر: {} | نرخ برد: {}٪\n"
                "خالص: {} USDT | میانگین معامله: {} USDT\n"
                "میانگین برد: {} | میانگین باخت: {} | ضریب سود: {}\n"
                "کارمزد ورود و خروج: {} USDT".format(
                    summary["wins"], summary["losses"], summary["breakeven"],
                    number(summary["win_rate_percent"]), number(summary["net_pnl"]),
                    number(summary["average_net_pnl"]), number(summary["average_win"]),
                    number(summary["average_loss"]), factor,
                    number(summary["fees_total"])
                ), dp(132), (0.35, 0.82, 1, 1)
            )
            sources = summary.get("exit_sources", {})
            if sources:
                source_labels = {
                    "LIVE_TICK_PROTECTION": "حفاظت قیمت لحظه‌ای",
                    "LIVE_TICK_LOSS_CAP": "سقف زیان معامله",
                    "DATA_GAP_FAIL_CLOSED": "شکاف داده",
                    "POSITION_MARKET_STALE_WATCHDOG": "کهنگی جریان بازار",
                    "DAILY_RISK_LOCK": "محدودیت زیان روزانه",
                    "OPERATOR_EMERGENCY_STOP": "توقف اضطراری",
                    "LEGACY_UNCLASSIFIED": "رکورد قدیمی/نامشخص",
                    "SHARED_STREAM_QUEUE_OVERFLOW": "پرشدن صف دادهٔ بازار",
                    "SHARED_STREAM_QUEUE_OVERFLOW_FALLBACK": "خطای پشتیبان صف داده",
                    "SHARED_MARKET_WORKER_EXIT": "توقف جریان مشترک بازار",
                    "SHARED_MARKET_WORKER_EXIT_FALLBACK": "خطای پشتیبان جریان بازار",
                    "SECONDARY_TICK_RECONCILIATION_FAILURE": "خطای تطبیق قیمت",
                    "TICK_PERSISTENCE_FAILURE": "خطای ذخیرهٔ قیمت",
                    "PERIODIC_SCAN_FAILURE": "خطای پایش دوره‌ای",
                    "POSITION_STALE_CLOSE_FAILURE": "خطای بستن موقعیت کهنه",
                    "POSITION_STALE_WATCHDOG_FAILURE": "خطای ناظر کهنگی قیمت",
                }
                source_summary = " | ".join(
                    "{}: {}".format(source_labels.get(key, key), count)
                    for key, count in sorted(sources.items())
                )
                add_row("منبع خروج معاملات اخیر: " + source_summary,
                        dp(58), (0.72, 0.80, 0.90, 1))
            holding = summary["holding_time"]
            if holding["count"]:
                add_row(
                    "زمان نگهداری ({} رکورد دارای زمان): میانگین {} ثانیه | "
                    "میانه {} | کمینه {} | بیشینه {}".format(
                        holding["count"], number(holding["average_seconds"]),
                        number(holding["median_seconds"]), number(holding["min_seconds"]),
                        number(holding["max_seconds"])
                    ), dp(72), (0.72, 0.80, 0.90, 1)
                )
            else:
                add_row("زمان نگهداری معاملات اخیر: داده زمانی معتبر موجود نیست.",
                        dp(52), (0.72, 0.80, 0.90, 1))
            holding_reason_text = " | ".join(
                "{}: {} رکورد، میانگین {} ثانیه".format(
                    reason, stats["count"], number(stats["average_seconds"])
                )
                for reason, stats in summary["holding_time_by_reason"].items()
            ) or "زمان معتبر برای گروه‌بندی موجود نیست"
            add_row("زمان نگهداری بر اساس علت خروج: " + holding_reason_text,
                    dp(78), (0.72, 0.80, 0.90, 1))
            reason_text = " | ".join(
                "{}: {}".format(reason, count)
                for reason, count in sorted(summary["reasons"].items())
            ) or "ثبت نشده"
            add_row("علت خروج در ۱۰ معامله آخر: " + reason_text, dp(58),
                    (0.72, 0.80, 0.90, 1))
            side_stats = summary["sides"]
            add_row(
                "خرید: {} معامله | برد: {} | خالص: {} USDT\n"
                "فروش: {} معامله | برد: {} | خالص: {} USDT".format(
                    side_stats["BULLISH"]["count"], side_stats["BULLISH"]["wins"],
                    number(side_stats["BULLISH"]["net_pnl"]),
                    side_stats["BEARISH"]["count"], side_stats["BEARISH"]["wins"],
                    number(side_stats["BEARISH"]["net_pnl"])
                ), dp(78), (0.72, 0.80, 0.90, 1)
            )
            if not trades:
                add_row("هنوز معامله بسته‌شده‌ای ثبت نشده است.", dp(60))
            for index, trade in enumerate(reversed(trades[-100:]), 1):
                if not isinstance(trade, dict):
                    add_row("رکورد شماره {} نامعتبر است و نمایش داده نشد.".format(index),
                            dp(60), (1, 0.55, 0.42, 1))
                    continue
                side = "خرید" if trade.get("side") == "BULLISH" else (
                    "فروش" if trade.get("side") == "BEARISH" else "نامشخص"
                )
                pnl = number(trade.get("net_pnl"))
                pnl_color = (0.30, 0.88, 0.58, 1)
                try:
                    if float(trade.get("net_pnl")) < 0:
                        pnl_color = (1, 0.48, 0.42, 1)
                except (TypeError, ValueError, OverflowError):
                    pass
                duration_value = trade.get("duration_seconds")
                try:
                    duration_number = float(duration_value)
                    duration_text = (
                        "{:.1f} ثانیه".format(duration_number)
                        if math.isfinite(duration_number) and duration_number >= 0
                        else "نامشخص"
                    )
                except (TypeError, ValueError, OverflowError):
                    duration_text = "نامشخص (رکورد قدیمی)"
                details = (
                    "معامله بسته‌شده {} | {} {}\n"
                    "ورود: {} | خروج اجراشده: {} | مقدار: {}\n"
                    "زمان ورود UTC: {} | زمان خروج UTC: {}\n"
                    "قیمت برخورد: {} | حد ضرر: {} | آستانه تریلینگ: {}\n"
                    "مدت نگهداری: {} | اهرم: {}x\n"
                    "بهترین حرکت موافق: {} ({}٪) | بیشترین حرکت مخالف: {} ({}٪)\n"
                    "فاصله اولیه حد ضرر: {}٪\n"
                    "ناخالص: {} | کارمزد ورود/خروج: {}/{}\n"
                    "سود/زیان خالص: {} USDT | علت خروج: {}\n"
                    "منبع خروج: {} | عمر آخرین معامله بازار هنگام خروج: {} ثانیه"
                ).format(
                    index, trade.get("symbol", "—"), side,
                    number(trade.get("entry")), number(trade.get("exit")),
                    number(trade.get("quantity")),
                    trade.get("entry_time_utc") or "نامشخص (رکورد قدیمی)",
                    trade.get("closed_at_utc") or "نامشخص (رکورد قدیمی)",
                    number(trade.get("exit_trigger_price")),
                    number(trade.get("stop")), number(trade.get("target")),
                    duration_text, number(trade.get("leverage")),
                    number(trade.get("max_favorable_price")),
                    number(trade.get("mfe_percent")),
                    number(trade.get("max_adverse_price")),
                    number(trade.get("mae_percent")),
                    number(trade.get("initial_stop_distance_percent")),
                    number(trade.get("gross_pnl")), number(trade.get("fees_entry")),
                    number(trade.get("fees_exit")), pnl, trade.get("reason", "—"),
                    trade.get("exit_source", "نامشخص/رکورد قدیمی"),
                    number(trade.get("last_trade_age_seconds_at_exit"))
                )
                add_row(details, dp(154), pnl_color)
            position = state.get("position")
            if isinstance(position, dict):
                side = "خرید" if position.get("side") == "BULLISH" else "فروش"
                add_row(
                    "موقعیت آزمایشی باز (جزو معاملات بسته‌شده نیست)\n"
                    "{} {} | ورود: {} | قیمت آخر: {}\n"
                    "حد ضرر: {} | آستانه تریلینگ: {} | اهرم: {}x".format(
                        position.get("symbol", "—"), side,
                        number(position.get("entry")), number(position.get("last_price")),
                        number(position.get("stop")), number(position.get("target")),
                        number(position.get("leverage"))
                    ),
                    dp(100), (1, 0.78, 0.35, 1)
                )
            add_row(
                "توجه: هدف اولیه با لمس‌شدن، حدضرر متحرک را فعال می‌کند و الزاماً خروج فوری نیست؛ "
                "سوابق جدید زمان ورود و خروج را ثبت می‌کنند و رکوردهای قدیمی ممکن است زمان نداشته باشند. "
                "این صفحه فقط‌خواندنی است.",
                dp(76), (0.72, 0.80, 0.90, 1)
            )

        scroll.add_widget(rows)
        body.add_widget(scroll)
        close_button = Button(
            markup=True, text=fa("بستن"), font_name=FONT_NAME,
            size_hint_y=None, height=dp(44)
        )
        body.add_widget(close_button)
        popup = Popup(
            title=fa_plain("تاریخچه معاملات آزمایشی"),
            title_font=FONT_NAME, content=body,
            size_hint=(0.96, 0.84), auto_dismiss=False
        )
        close_button.bind(on_press=popup.dismiss)
        popup.open()

    def update_auto_status(self, message):
        # Keep the actual worker phase for diagnostics. A live Python thread
        # alone does not prove that the exchange stream is connected or healthy.
        self.auto_worker_status = str(message)
        self.auto_worker_status_time = time.strftime("%Y-%m-%d %H:%M:%S")
        label = getattr(self, "auto_status_label", None)
        if label is not None:
            label.text = assistant_rtl_text(message)
            label.font_name = font_for_text(message)
            label.base_direction = "ltr"
            label.text_language = "ar"

    def _flush_candle_archive(self):
        """Idempotently flush every already-closed in-memory candle to SQLite."""
        builder = getattr(self, "auto_candle_builder", None)
        archive_path = getattr(self, "auto_candle_archive_path", None)
        if builder is None or not archive_path:
            return 0
        read_only_worker = getattr(self, "read_only_market_data_worker", None)
        read_only_thread = getattr(self, "read_only_market_data_thread", None)
        if (
            read_only_worker is not None
            and read_only_thread is not None
            and read_only_thread.is_alive()
            and getattr(read_only_worker, "builder", None) is builder
        ):
            return read_only_worker.flush_closed_candles()
        rows = list(getattr(builder, "closed", ()) or ())
        if not rows:
            return count_closed_candles(
                archive_path, builder.symbol, builder.interval_ms
            )
        count = record_closed_candles(
            archive_path, builder.symbol, rows,
            interval_ms=builder.interval_ms,
        )
        # JSON remains a disposable compatibility cache; SQLite is committed
        # first so a cache-write failure cannot lose the durable candle history.
        cache_path = getattr(self, "auto_candle_cache_path", None)
        if cache_path:
            try:
                save_candle_cache(cache_path, builder.symbol, rows)
            except Exception:
                pass
        self._update_engine_health(durable_candle_count=count)
        return count

    def _market_keep_service_intent(self):
        """Build the native same-process Android keepalive service intent."""
        from jnius import autoclass
        activity = autoclass("org.kivy.android.PythonActivity").mActivity
        service_class = autoclass("org.tabdeal.futuresanalyzer.MarketKeepService")
        intent_class = autoclass("android.content.Intent")
        return activity, intent_class(activity, service_class)

    def _market_service_config(self):
        """Persist only the server-feed lifecycle paths for the standby process."""
        base = self.user_data_dir
        symbol = str(getattr(self, "current_symbol", "BTC_USDT")).upper()
        config = {
            "symbol": symbol,
            "heartbeat_path": os.path.join(base, "market-app-heartbeat"),
            "lock_path": os.path.join(base, "market-stream.lock"),
            "stop_path": os.path.join(base, "market-service-stop"),
        }
        config_path = os.path.join(base, "market-service-config.json")
        temp_path = config_path + ".tmp"
        os.makedirs(base, exist_ok=True)
        with open(temp_path, "w", encoding="utf-8") as stream:
            json.dump(config, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, config_path)
        return config

    def _write_market_service_start_status(self, state, detail=""):
        """Persist app-side service startup evidence separately from service-owned status."""
        base = getattr(self, "user_data_dir", None)
        if not isinstance(base, str) or not base:
            return False
        path = os.path.join(base, "market-service-start-status.json")
        temp_path = path + ".tmp"
        payload = {"state": str(state)[:48], "detail": str(detail)[:220],
                   "updated_at_ms": int(time.time() * 1000), "process_id": os.getpid()}
        try:
            os.makedirs(base, exist_ok=True)
            with open(temp_path, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_path, path)
            return True
        except OSError:
            try:
                os.remove(temp_path)
            except OSError:
                pass
            return False

    def _start_market_service_heartbeat(self, heartbeat_path):
        """Heartbeat only while the app's primary market worker is alive."""
        thread = getattr(self, "_market_service_heartbeat_thread", None)
        if thread is not None and thread.is_alive():
            return
        stop_event = threading.Event()
        self._market_service_heartbeat_stop = stop_event

        def heartbeat():
            temp_path = heartbeat_path + ".tmp"
            while not stop_event.is_set():
                # The primary socket owner depends on the active monitor mode.
                # In shared-stream mode the paper worker may own/consume the only
                # live market stream while the read-only thread is absent.
                owners = []
                if getattr(self, "read_only_shared_stream_mode", False):
                    owners.append(getattr(self, "auto_trader_thread", None))
                owners.append(getattr(self, "read_only_market_data_thread", None))
                if not any(owner is not None and owner.is_alive() for owner in owners):
                    try:
                        os.remove(heartbeat_path)
                    except OSError:
                        pass
                    return
                try:
                    directory = os.path.dirname(heartbeat_path)
                    os.makedirs(directory, exist_ok=True)
                    with open(temp_path, "w", encoding="ascii") as stream:
                        stream.write(str(time.time()))
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temp_path, heartbeat_path)
                except OSError:
                    pass
                stop_event.wait(2.0)

        thread = threading.Thread(
            target=heartbeat, name="MarketAppHeartbeat", daemon=True
        )
        self._market_service_heartbeat_thread = thread
        thread.start()

    def _stop_market_service_heartbeat(self, heartbeat_path=None):
        stop_event = getattr(self, "_market_service_heartbeat_stop", None)
        if stop_event is not None:
            stop_event.set()
        thread = getattr(self, "_market_service_heartbeat_thread", None)
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        self._market_service_heartbeat_thread = None
        self._market_service_heartbeat_stop = None
        if heartbeat_path:
            try:
                os.remove(heartbeat_path)
            except OSError:
                pass

    def _stop_background_market_service(self):
        """Stop the independent standby process and release its stream ownership."""
        base = getattr(self, "user_data_dir", None)
        heartbeat_path = os.path.join(base, "market-app-heartbeat") if base else None
        stop_path = os.path.join(base, "market-service-stop") if base else None
        try:
            if stop_path:
                os.makedirs(base, exist_ok=True)
                with open(stop_path, "w", encoding="ascii") as stream:
                    stream.write(str(time.time()))
            self._stop_market_service_heartbeat(heartbeat_path)
            from jnius import autoclass
            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            service_class = autoclass("org.tabdeal.futuresanalyzer.ServiceMarketdata")
            service_class.stop(activity)
            try:
                _, legacy_intent = self._market_keep_service_intent()
                activity.stopService(legacy_intent)
            except Exception:
                pass
            self._background_service_active = False
            self._background_service_error = None
            return True
        except Exception as exc:
            self._background_service_active = False
            self._background_service_error = (
                "{}: {}".format(type(exc).__name__, str(exc)[:120])
            )
            return False

    def _start_background_market_service(self):
        """Start a sticky separate-process standby collector with one shared WS lease."""
        self._write_market_service_start_status("start_requested")
        try:
            config = self._market_service_config()
            try:
                os.remove(config["stop_path"])
            except OSError:
                pass
            # Refresh the heartbeat even when the Android service is already
            # running; this tells a service-side collector to hand ownership
            # back after the UI process and its primary worker have recovered.
            self._start_market_service_heartbeat(config["heartbeat_path"])
            if getattr(self, "_background_service_active", False):
                self._write_market_service_start_status("already_active", "previous_start_succeeded_in_this_process")
                return True
            from jnius import autoclass
            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            service_class = autoclass("org.tabdeal.futuresanalyzer.ServiceMarketdata")
            # Start the same-process native foreground service while the Activity
            # is still visible. This keeps the Kivy process important and holds a
            # CPU wake lock during screen-off/background use. The separate sticky
            # Python service remains the recovery collector if this process dies.
            keep_activity, keep_intent = self._market_keep_service_intent()
            build_version = autoclass("android.os.Build$VERSION")
            if int(build_version.SDK_INT) >= 26:
                keep_activity.startForegroundService(keep_intent)
            else:
                keep_activity.startService(keep_intent)
            try:
                service_class.start(activity, self.user_data_dir)
            except Exception:
                keep_activity.stopService(keep_intent)
                raise
            self._background_service_active = True
            self._background_service_error = None
            self._write_market_service_start_status(
                "start_api_accepted",
                "native_foreground_service_and_python_standby_start_calls_returned",
            )
            return True
        except Exception as exc:
            self._write_market_service_start_status(
                "start_failed", "{}: {}".format(type(exc).__name__, str(exc)[:180])
            )
            self._stop_market_service_heartbeat(
                os.path.join(self.user_data_dir, "market-app-heartbeat")
            )
            self._background_service_active = False
            self._background_service_error = (
                "{}: {}".format(type(exc).__name__, str(exc)[:120])
            )
            return False

    def on_pause(self):
        # Keep the app's worker as the primary stream. The separate sticky
        # service watches the app heartbeat and takes over only after this
        # process disappears; the shared OS file lease prevents duplicate sockets.
        try:
            self._flush_candle_archive()
        except Exception as exc:
            self.update_auto_status(
                "ذخیرهٔ آرشیو کندل هنگام رفتن به پس‌زمینه ناموفق بود: "
                + type(exc).__name__
            )
        engine = getattr(self, "auto_engine", None)
        if engine is not None:
            try:
                self._persist_paper_engine_state(engine)
            except Exception as exc:
                self.update_auto_status(
                    "ذخیرهٔ وضعیت موتور هنگام مکث ناموفق بود: "
                    + type(exc).__name__
                )
        worker = getattr(self, "auto_trader_thread", None)
        data_worker = getattr(self, "read_only_market_data_thread", None)
        if (
            (worker is not None and worker.is_alive())
            or (data_worker is not None and data_worker.is_alive())
        ):
            if not self._start_background_market_service():
                self.update_auto_status(
                    "سرویس نگهدارندهٔ پس‌زمینه شروع نشد؛ رشتهٔ بازار همچنان عادی اجرا می‌شود. علت: "
                    + str(getattr(self, "_background_service_error", "unknown"))
                )
        return True

    def _schedule_automatic_market_check(self, delay=0.8, force=False):
        """Refresh public market connectivity after launch/resume without user taps."""
        if getattr(self, "check_in_progress", False):
            return
        if getattr(self, "_automatic_market_check_pending", False):
            return
        last_check = getattr(self, "last_diagnostic_monotonic", None)
        if not force and last_check is not None and time.monotonic() - last_check < 30.0:
            return
        self._automatic_market_check_pending = True

        def run_check(_dt):
            self._automatic_market_check_pending = False
            if not getattr(self, "check_in_progress", False):
                self._automatic_market_check_active = True
                self.show_status(getattr(self, "check_button", None))

        Clock.schedule_once(run_check, max(0.1, float(delay)))

    def _resume_paper_monitor_if_requested(self):
        """Restore the saved operating mode; paper mode auto-starts, explicit stop wins."""
        self._monitor_resume_pending = False
        intent_path = os.path.join(self.user_data_dir, "market-monitor-intent.json")
        intent = load_market_monitor_intent(intent_path)
        if intent is None and os.path.exists(intent_path):
            self.update_auto_status(
                "فایل وضعیت پایش نامعتبر است؛ برای ایمنی موتور خودکار شروع نشد."
            )
            return False
        if intent and intent.get("mode") == "stopped":
            self.update_auto_status(
                "توقف صریح قبلی حفظ شد؛ پایش و موتور تا فرمان شروع شما خاموش می‌مانند."
            )
            return False
        # A clean install defaults to paper mode because the operator requested
        # automatic engine startup. A persisted read_only choice remains read-only.
        mode = intent.get("mode") if intent else "paper"
        saved_symbol = (
            str(intent.get("symbol", "")).upper()
            if intent else str(getattr(self, "current_symbol", "BTC_USDT")).upper()
        )
        if not re.fullmatch(r"[A-Z0-9]+_USDT", saved_symbol):
            self.update_auto_status(
                "نماد ذخیره‌شده معتبر نیست؛ موتور خودکار برای حفظ ایمنی شروع نشد."
            )
            return False
        self.current_symbol = saved_symbol
        paper_thread = getattr(self, "auto_trader_thread", None)
        data_thread = getattr(self, "read_only_market_data_thread", None)
        paper_alive = paper_thread is not None and paper_thread.is_alive()
        data_alive = data_thread is not None and data_thread.is_alive()
        if paper_alive:
            # Reuse the running consumer and apply the persisted mode to its
            # entry gate. The shared socket remains live for open-position care.
            resume_paused = mode in ("read_only", "paper_monitor")
            resume_runner = getattr(self, "start_auto_paper_trader", None)
            if callable(resume_runner):
                resume_runner(entries_paused=resume_paused)
            else:
                self.update_auto_status(
                    "موتور آزمایشی موجود حفظ شد؛ راه‌اندازی تکراری انجام نشد."
                )
            return True
        if mode == "read_only":
            if not data_alive:
                self.start_read_only_market_data()
            return True
        if mode == "paper_monitor":
            # Restore the paper worker in paused mode: existing-position
            # protection may run, but no new paper entries are enabled.
            self.start_auto_paper_trader(entries_paused=True)
            return True
        if mode == "paper":
            # Start the read-only collector first; the paper engine then consumes
            # that exact socket instead of opening a second TLS/WebSocket session.
            if not data_alive:
                self.start_read_only_market_data()
            if getattr(self, "_paper_auto_start_pending", False):
                return True
            self._paper_auto_start_pending = True

            def start_paper(_dt):
                self._paper_auto_start_pending = False
                current = getattr(self, "auto_trader_thread", None)
                if current is None or not current.is_alive():
                    self.start_auto_paper_trader(entries_paused=False)

            Clock.schedule_once(start_paper, 0.5)
            self.update_auto_status(
                "راه‌اندازی خودکار موتور آزمایشی آغاز شد؛ اتصال پایش فقط‌داده تا "
                "برقراری واقعی WebSocket موتور حفظ می‌شود. هیچ سفارش واقعی ارسال نمی‌شود."
            )
            return True
        self.update_auto_status("حالت ذخیره‌شده ناشناخته است؛ موتور خودکار شروع نشد.")
        return False

    def _schedule_startup_connection_check(self, delay=1.5):
        """Run the read-only connection check; do not start monitoring or trading."""
        if getattr(self, "_startup_check_pending", False):
            return False
        self._startup_check_pending = True

        def check(_dt):
            self._startup_check_pending = False
            if getattr(self, "check_in_progress", False):
                return
            button = getattr(self, "check_button", None)
            if button is not None:
                self.show_status(button)

        Clock.schedule_once(check, max(0.2, float(delay)))
        return True

    def on_resume(self):
        # Resume the previously selected mode. A persisted stopped state always
        # wins; paper mode may restart only as paper, never as a live exchange order.
        resume_orderbook = getattr(self, "_start_order_book_polling_if_verified", None)
        if callable(resume_orderbook):
            resume_orderbook()
        self._resume_paper_monitor_if_requested()
        self._schedule_startup_connection_check(0.5)
        return True

    def _start_order_book_polling_if_verified(self):
        """Resume polling only when the selected symbol was already verified."""
        if getattr(self, "verified_market_symbols", None):
            self._start_order_book_polling()

    def on_start(self):
        """Keep unexpected Python startup failures from terminating the Kivy UI."""
        try:
            return self._on_start_unprotected()
        except BaseException as exc:
            detail = traceback.format_exc()
            self.startup_error = "{}: {}".format(type(exc).__name__, str(exc)[:240])
            try:
                os.makedirs(self.user_data_dir, exist_ok=True)
                with open(os.path.join(self.user_data_dir, "startup-crash.log"),
                          "w", encoding="utf-8") as stream:
                    stream.write(detail)
            except Exception:
                pass
            # The UI must remain usable even when an optional native startup
            # service, runtime lock, or scheduled startup hook fails.
            try:
                self.update_auto_status("Startup error: " + self.startup_error)
            except Exception:
                pass
            try:
                label = getattr(self, "connection", None)
                if label is not None:
                    label.text = "Startup error: " + self.startup_error
            except Exception:
                pass
            return None

    def _worker_shadow_diagnostic_line(self):
        monitor = getattr(self, "worker_shadow_monitor", None)
        if monitor is None:
            return "NOT STARTED"
        state = monitor.snapshot()
        return (
            "status={}; ready={}; candles={}/{}; upstream_connected={}; "
            "ready_sources={}; validated={}; local_compare={} "
            "overlap={}/match={}/mismatch={}; field_mismatch={}; samples={}; conflicts={}; error={}"
        ).format(
            state.get("status"), state.get("ready"),
            state.get("contiguous_closed_candles"),
            state.get("required_closed_candles"),
            state.get("upstream_connected"), state.get("ready_sources"),
            state.get("validated_candle_count"),
            state.get("local_comparison_status"),
            state.get("local_overlap_count"), state.get("local_match_count"),
            state.get("local_mismatch_count"),
            str(state.get("local_mismatch_fields") or {})[:220],
            str(state.get("local_mismatch_examples") or [])[:420],
            state.get("conflict_count"), state.get("error") or "none"
        )

    def _on_start_unprotected(self):
        # Stop a stale keepalive only when this process has no live market worker.
        # If the Activity is recreated while the same-process worker is alive,
        # keep its foreground service and avoid dropping the CPU lock.
        existing_worker = getattr(self, "auto_trader_thread", None)
        data_worker = getattr(self, "read_only_market_data_thread", None)
        if not (
            (existing_worker is not None and existing_worker.is_alive())
            or (data_worker is not None and data_worker.is_alive())
        ):
            self._stop_background_market_service()
        try:
            from jnius import autoclass
            build_version = autoclass("android.os.Build$VERSION")
            if int(build_version.SDK_INT) >= 33:
                from android.permissions import request_permissions
                request_permissions(["android.permission.POST_NOTIFICATIONS"])
        except Exception:
            # Notification permission denial must not crash app startup; Android
            # still exposes foreground-service state through system task controls.
            pass
        # Kivy user_data_dir is the app-private writable storage on Android.
        # If flock or this filesystem is unavailable, keep the paper runner disabled.
        self.runtime_guard = AppRuntimeGuard(self.user_data_dir)
        self.runtime_lock_ready = self.runtime_guard.start()
        self.runtime_lock_error = self.runtime_guard.error
        self.coordinator_session = None
        self.coordinator_session_error = None
        if self.runtime_lock_ready:
            try:
                state_path = os.path.join(self.user_data_dir, "trade-state.json")
                self.coordinator_session = TradeCoordinatorSession(
                    state_path, max_open_positions=1
                )
                ensure_paper_runner_ready(
                    self.runtime_guard, self.coordinator_session
                )
            except Exception as exc:
                # Keep a successfully opened session available when the readiness
                # gate reports a persisted operator stop. The UI can then offer
                # an explicit, guarded re-arm without deleting state.
                self.coordinator_session_error = (
                    "{}: {}".format(type(exc).__name__, str(exc)[:160])
                )

        # The saved paper mode now resumes automatically, but remains paper-only.
        # An explicit stopped intent and all persistent safety locks still win.
        self._safe_start_mode = False
        self._monitor_resume_pending = False
        self._paper_auto_start_pending = False
        try:
            if getattr(self, "connection", None) is not None:
                self.connection.text = fa(
                    "برنامه آماده شد؛ پایش و موتور آزمایشی طبق حالت ذخیره‌شده خودکار راه‌اندازی می‌شوند. "
                    "ارسال سفارش واقعی غیرفعال است."
                )
            if getattr(self, "analysis", None) is not None:
                self.analysis.text = fa(
                    "موتور آزمایشی در حالت خودکار اجرا می‌شود؛ توقف اضطراری و محدودیت‌های ریسک فعال‌اند."
                )
        except Exception:
            pass
        # Read-only shadow connection: compare Worker candles without feeding
        # them into the local candle builder or paper trading engine.
        try:
            if getattr(self, "worker_shadow_monitor", None) is None:
                shadow_path = os.path.join(self.user_data_dir, "worker-shadow-state.json")
                local_archive_path = os.path.join(
                    self.user_data_dir, "closed-candles.sqlite3"
                )
                self.worker_shadow_monitor = WorkerShadowMonitor(
                    shadow_path,
                    local_candles_provider=lambda: load_latest_contiguous_candles(
                        local_archive_path, "BTC_USDT", int(time.time() * 1000),
                        interval_ms=60_000, limit=500
                    ),
                )
            self.worker_shadow_monitor.start()
        except Exception as shadow_exc:
            self.worker_shadow_start_error = "{}: {}".format(
                type(shadow_exc).__name__, str(shadow_exc)[:160]
            )

        # Restore the saved mode. Clean installs default to paper simulation;
        # explicit read-only or stopped choices are preserved.
        self._resume_paper_monitor_if_requested()
        self._schedule_startup_connection_check(1.5)

    def on_stop(self):
        # on_stop can run when the Activity closes even though the user only
        # wants the UI gone. Keep the primary worker and sticky standby service
        # alive; the explicit Stop button remains responsible for halting both.
        poll_stop = getattr(self, "orderbook_poll_stop", None)
        if poll_stop is not None:
            poll_stop.set()
        poll_event = getattr(self, "orderbook_poll_event", None)
        if poll_event is not None:
            try:
                poll_event.cancel()
            except Exception:
                pass
            self.orderbook_poll_event = None
        poll_thread = getattr(self, "orderbook_poll_thread", None)
        if poll_thread is not None and poll_thread.is_alive():
            poll_thread.join(timeout=1.0)

        market_worker = getattr(self, "auto_trader_thread", None)
        stop_event = getattr(self, "auto_stop_event", None)
        paper_monitoring = (
            market_worker is not None
            and market_worker.is_alive()
            and stop_event is not None
            and not stop_event.is_set()
        )
        data_worker = getattr(self, "read_only_market_data_thread", None)
        data_monitoring = data_worker is not None and data_worker.is_alive()
        keep_monitoring = paper_monitoring or data_monitoring
        if keep_monitoring:
            try:
                self._flush_candle_archive()
            except Exception as exc:
                self.update_auto_status(
                    "ذخیرهٔ آرشیو کندل هنگام بستن صفحه ناموفق بود: "
                    + type(exc).__name__
                )
            engine = getattr(self, "auto_engine", None)
            if engine is not None:
                try:
                    self._persist_paper_engine_state(engine)
                except Exception as exc:
                    self.update_auto_status(
                        "ذخیرهٔ وضعیت موتور هنگام بستن صفحه ناموفق بود: "
                        + type(exc).__name__
                    )
            if not self._start_background_market_service():
                self.update_auto_status(
                    "سرویس پس‌زمینه هنگام بستن صفحه شروع نشد: "
                    + str(getattr(self, "_background_service_error", "unknown"))
                )
            return

        self._stop_background_market_service()
        worker_stopped = True
        if hasattr(self, "auto_stop_event"):
            worker_stopped = self._stop_auto_worker(timeout=3.0)
        if worker_stopped:
            try:
                self._flush_candle_archive()
            except Exception as exc:
                self.update_auto_status(
                    "ذخیرهٔ نهایی آرشیو کندل ناموفق بود: "
                    + type(exc).__name__
                )
        guard = getattr(self, "runtime_guard", None)
        persistence_failed = False
        if worker_stopped:
            engine = getattr(self, "auto_engine", None)
            if engine is not None:
                try:
                    self._persist_paper_engine_state(engine)
                except Exception as exc:
                    persistence_failed = True
                    self._paper_emergency_latched = True
                    detail = "{}: {}".format(type(exc).__name__, str(exc)[:160])
                    session = getattr(self, "coordinator_session", None)
                    durable_halt = False
                    if session is not None:
                        try:
                            session.emergency_stop(
                                "paper engine persistence failure during shutdown"
                            )
                            durable_halt = True
                        except Exception as halt_exc:
                            detail += "; durable halt failed: {}: {}".format(
                                type(halt_exc).__name__, str(halt_exc)[:120]
                            )
                    self.update_auto_status(
                        "ذخیره وضعیت موتور آزمایشی هنگام خاموش‌شدن شکست خورد؛ "
                        "شروع مجدد موتور مسدود شد. علت: " + detail
                        + (" توقف پایدار ثبت شد." if durable_halt else
                           " ثبت توقف پایدار تأیید نشد؛ قفل اجرا تا پایان فرایند حفظ می‌شود.")
                    )
                    # If the durable coordinator latch could not be written,
                    # retain the process lock until OS process termination.
                    persistence_failed = not durable_halt
        if guard is not None and worker_stopped and not persistence_failed:
            try:
                guard.stop()
            except Exception:
                # The process exit will release the kernel lock regardless.
                pass
        # If the worker did not exit in time, deliberately keep the app lock
        # held until process termination so a second instance cannot overlap it.


if __name__ == "__main__":
    FuturesAnalyzerApp().run()