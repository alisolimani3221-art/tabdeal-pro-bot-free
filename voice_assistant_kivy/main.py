# -*- coding: utf-8 -*-
from kivy.app import App
from kivy.lang import Builder
from kivy.clock import Clock
from kivy.utils import platform
from kivy.core.text import LabelBase
from kivy.resources import resource_find, resource_add_path
import os
import sys

# Match Futures Analyzer: load the bundled, tested RTL libraries before any system package.
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VENDOR_DIR = os.path.join(BASE_DIR, "vendor")
if os.path.isdir(VENDOR_DIR) and VENDOR_DIR not in sys.path:
    sys.path.insert(0, VENDOR_DIR)

RTL_IMPORT_ERROR = None
try:
    import arabic_reshaper
    from bidi.algorithm import get_display
except Exception as exc:
    arabic_reshaper = None
    get_display = None
    RTL_IMPORT_ERROR = "{}: {}".format(type(exc).__name__, str(exc)[:180])

# Register bundled fonts before parsing KV; otherwise PersianNoto can abort startup.
def _register_app_fonts():
    base = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(base, "assets", "NotoSansArabic-Regular.ttf"),
        os.path.join(base, "NotoSansArabic-Regular.ttf"),
        os.path.join(base, "assets", "NotoNaskhArabic-Regular.ttf"),
        os.path.join(base, "NotoNaskhArabic-Regular.ttf"),
    ]
    for font_path in candidates:
        if os.path.isfile(font_path):
            try:
                resource_add_path(os.path.dirname(font_path))
                LabelBase.register(name="PersianNoto", fn_regular=font_path,
                                   fn_bold=font_path, fn_italic=font_path,
                                   fn_bolditalic=font_path)
                LabelBase.register(name="Roboto", fn_regular=font_path,
                                   fn_bold=font_path, fn_italic=font_path,
                                   fn_bolditalic=font_path)
                return True
            except Exception:
                continue
    return False

_FONT_READY = _register_app_fonts()

def shape_rtl(value):
    """Use the exact proven Futures Analyzer Persian shaping pipeline."""
    value = str(value or "")
    if arabic_reshaper is None or get_display is None:
        return value
    try:
        return get_display(arabic_reshaper.reshape(value), base_dir="R")
    except Exception:
        return value

KV = r"""
BoxLayout:
    orientation: "vertical"
    padding: "18dp"
    spacing: "12dp"
    Label:
        text: app.shape_rtl("دستیار صوتی")
        font_name: "PersianNoto"
        font_size: "26sp"
        size_hint_y: None
        height: "54dp"
    Label:
        id: status
        text: app.shape_rtl("آماده‌ام؛ می‌توانی صحبت کنی یا متن بنویسی.")
        halign: "right"
        valign: "middle"
        text_size: self.width, None
        font_name: "PersianNoto"
        size_hint_y: None
        height: "64dp"
    Button:
        text: app.shape_rtl("نوشتن فرمان فارسی")
        font_name: "PersianNoto"
        size_hint_y: None
        height: "52dp"
        on_release: app.open_native_text_input()
    Button:
        text: app.shape_rtl("شروع صحبت و فعال‌سازی پس‌زمینه")
        font_name: "PersianNoto"
        size_hint_y: None
        height: "54dp"
        on_release: app.start_listening()
    Button:
        text: app.shape_rtl("خروج و توقف کامل دستیار")
        font_name: "PersianNoto"
        size_hint_y: None
        height: "54dp"
        on_release: app.stop_voice_service()
    Button:
        text: app.shape_rtl("اجرای فرمان")
        font_name: "PersianNoto"
        size_hint_y: None
        height: "54dp"
        on_release: app.run_last_command()
    Button:
        text: app.shape_rtl("خواندن پاسخ با صدا")
        font_name: "PersianNoto"
        size_hint_y: None
        height: "54dp"
        on_release: app.speak(root.ids.status.text)
    Widget:
    Label:
        text: app.shape_rtl("نسخه آزمایشی سازگار با بسته‌بندی فیوچرز")
        font_name: "PersianNoto"
        font_size: "12sp"
        size_hint_y: None
        height: "28dp"
"""

class VoiceAssistantApp(App):
    REQUEST_SPEECH = 7412

    def build(self):
        self.title = "دستیار صوتی"
        self.root = Builder.load_string(KV)
        self.tts = None
        self._tts_listener = None
        self._tts_ready = False
        self._tts_engine_requested = ""
        self._pending_speech = None
        self._last_status_raw = "آماده‌ام؛ می‌توانی صحبت کنی یا متن بنویسی."
        self._native_dialog = None
        self._native_dialog_listeners = []
        self._last_command = ""
        if platform == "android":
            Clock.schedule_once(self._init_android, 1)
        return self.root

    def shape_rtl(self, value):
        return shape_rtl(value)

    def set_status(self, value, speak=False):
        self._last_status_raw = str(value)
        self.root.ids.status.text = shape_rtl(value)
        if speak:
            self._pending_speech = str(value)
            self._speak_when_ready()

    def _speak_when_ready(self):
        if self.tts is None or not getattr(self, "_tts_ready", False):
            return
        message = getattr(self, "_pending_speech", None)
        if not message:
            return
        self._pending_speech = None
        try:
            from jnius import autoclass
            Bundle = autoclass("android.os.Bundle")
            params = Bundle()
            result = self.tts.speak(str(message), 0, params, "tabdeal-assistant")
            if int(result) != 0:
                raise RuntimeError("TextToSpeech.speak returned " + str(result))
        except Exception as exc:
            self._pending_speech = message
            Clock.schedule_once(lambda _dt, msg=str(exc): self.set_status("پخش صدا ناموفق بود: " + msg[:100]), 0)

    def _init_android(self, _dt):
        try:
            from jnius import autoclass, PythonJavaClass, java_method
            TextToSpeech = autoclass("android.speech.tts.TextToSpeech")
            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            Locale = autoclass("java.util.Locale")
            app = self

            class InitListener(PythonJavaClass):
                __javainterfaces__ = ["android/speech/tts/TextToSpeech$OnInitListener"]
                __javacontext__ = "app"

                @java_method("(I)V")
                def onInit(self, status):
                    try:
                        if status != 0:
                            if app._tts_engine_requested == "com.samsung.SMT":
                                try:
                                    app.tts.shutdown()
                                except Exception:
                                    pass
                                app._tts_engine_requested = "system"
                                app.tts = TextToSpeech(PythonActivity.mActivity, app._tts_listener)
                                return
                            app._tts_ready = False
                            Clock.schedule_once(lambda _dt: app.set_status("موتور تبدیل متن به گفتار آماده نشد؛ تنظیمات گفتار اندروید را بررسی کن."), 0)
                            return

                        language_result = app.tts.setLanguage(Locale("fa", "IR"))
                        if language_result < 0:
                            language_result = app.tts.setLanguage(Locale("fa"))
                        if language_result < 0:
                            language_result = app.tts.setLanguage(Locale.getDefault())
                        app._tts_ready = language_result >= 0
                        if app._tts_ready:
                            app.tts.setSpeechRate(0.92)
                            app.tts.setPitch(1.0)
                            Clock.schedule_once(lambda _dt: app._speak_when_ready(), 0)
                        else:
                            Clock.schedule_once(lambda _dt: app.set_status("زبان گفتار روی گوشی پشتیبانی نمی‌شود؛ موتور گفتار را به‌روزرسانی کن."), 0)
                    except Exception as exc:
                        app._tts_ready = False
                        Clock.schedule_once(lambda _dt, msg=str(exc): app.set_status("راه‌اندازی صدای پاسخ ناموفق بود: " + msg[:100]), 0)

            self._tts_listener = InitListener()
            # Use Android's currently selected TTS engine. Forcing a vendor package
            # can leave initialization pending when that engine is missing/disabled.
            self._tts_engine_requested = "system-default"
            self.tts = TextToSpeech(PythonActivity.mActivity, self._tts_listener)
            # Detect engines that never deliver the asynchronous onInit callback.
            Clock.schedule_once(self._tts_init_watchdog, 8.0)
            from android import activity
            activity.bind(on_activity_result=self._on_activity_result)
        except Exception as exc:
            self.set_status("امکانات صوتی آماده نشد: " + str(exc)[:100])

    def _tts_init_watchdog(self, _dt):
        if self._tts_ready:
            return
        try:
            engine = self.tts.getDefaultEngine() if self.tts is not None else "unavailable"
        except Exception:
            engine = "unknown"
        try:
            engines = self.tts.getEngines() if self.tts is not None else []
            engine_names = []
            for item in engines:
                try:
                    engine_names.append(str(item.name))
                except Exception:
                    pass
            available = ", ".join(engine_names[:5]) if engine_names else "نامشخص"
        except Exception:
            available = "نامشخص"
        self._pending_speech = None
        self.set_status("موتور گفتار پاسخ نداد. موتور پیش‌فرض: " + str(engine)[:45] + "؛ موتورهای نصب‌شده: " + available[:70] + "؛ تنظیمات تبدیل متن به گفتار اندروید را بررسی کن.")

    def open_native_text_input(self):
        """Open a native Android text dialog without AlertDialog.Builder."""
        if platform != "android":
            self.set_status("ورود متن فارسی در این نسخه روی اندروید فعال است.")
            return
        try:
            from jnius import autoclass, PythonJavaClass, java_method
            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            Dialog = autoclass("android.app.Dialog")
            EditText = autoclass("android.widget.EditText")
            LinearLayout = autoclass("android.widget.LinearLayout")
            Button = autoclass("android.widget.Button")
            View = autoclass("android.view.View")
            Gravity = autoclass("android.view.Gravity")
            InputType = autoclass("android.text.InputType")
            Window = autoclass("android.view.WindowManager$LayoutParams")
            InputMethodManager = autoclass("android.view.inputmethod.InputMethodManager")
            Locale = autoclass("java.util.Locale")

            activity = PythonActivity.mActivity
            dialog = Dialog(activity)
            dialog.setTitle("فرمان فارسی")

            layout = LinearLayout(activity)
            layout.setOrientation(LinearLayout.VERTICAL)
            layout.setPadding(24, 18, 24, 12)

            edit = EditText(activity)
            edit.setSingleLine(True)
            edit.setTextDirection(View.TEXT_DIRECTION_RTL)
            edit.setLayoutDirection(View.LAYOUT_DIRECTION_RTL)
            edit.setGravity(Gravity.RIGHT | Gravity.CENTER_VERTICAL)
            edit.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES)
            try:
                edit.setTextLocale(Locale("fa", "IR"))
            except Exception:
                pass
            try:
                font_path = os.path.join(BASE_DIR, "assets", "NotoSansArabic-Regular.ttf")
                if os.path.isfile(font_path):
                    Typeface = autoclass("android.graphics.Typeface")
                    edit.setTypeface(Typeface.createFromFile(font_path))
            except Exception:
                pass
            layout.addView(edit, LinearLayout.LayoutParams(-1, -2))

            buttons = LinearLayout(activity)
            buttons.setOrientation(LinearLayout.HORIZONTAL)
            buttons.setGravity(Gravity.RIGHT)

            app = self
            class PositiveListener(PythonJavaClass):
                __javainterfaces__ = ["android/view/View$OnClickListener"]
                __javacontext__ = "app"

                @java_method("(Landroid/view/View;)V")
                def onClick(self, view):
                    try:
                        value = str(edit.getText().toString()).replace("ي", "ی").replace("ك", "ک")
                        app._last_command = value
                        dialog.dismiss()
                        Clock.schedule_once(lambda _dt: app.run_command(value), 0)
                    except Exception as exc:
                        Clock.schedule_once(lambda _dt, msg=str(exc): app.set_status("خواندن متن ناموفق بود: " + msg[:100]), 0)

            class NegativeListener(PythonJavaClass):
                __javainterfaces__ = ["android/view/View$OnClickListener"]
                __javacontext__ = "app"

                @java_method("(Landroid/view/View;)V")
                def onClick(self, view):
                    dialog.dismiss()

            positive = PositiveListener()
            negative = NegativeListener()
            self._native_dialog_listeners = [positive, negative]

            run_button = Button(activity)
            run_button.setText("اجرا")
            run_button.setOnClickListener(positive)
            cancel_button = Button(activity)
            cancel_button.setText("انصراف")
            cancel_button.setOnClickListener(negative)
            buttons.addView(cancel_button, LinearLayout.LayoutParams(-2, -2))
            buttons.addView(run_button, LinearLayout.LayoutParams(-2, -2))
            layout.addView(buttons, LinearLayout.LayoutParams(-1, -2))

            dialog.setContentView(layout)
            self._native_dialog = dialog
            dialog.show()
            edit.requestFocus()
            try:
                dialog.getWindow().setSoftInputMode(
                    Window.SOFT_INPUT_STATE_ALWAYS_VISIBLE | Window.SOFT_INPUT_ADJUST_RESIZE
                )
                imm = activity.getSystemService("input_method")
                Clock.schedule_once(
                    lambda _dt: imm.showSoftInput(edit, InputMethodManager.SHOW_IMPLICIT), 0.25
                )
            except Exception:
                pass
            self.set_status("فرمان را در کادر فارسی اندروید بنویس.")
        except Exception as exc:
            self.set_status("باز کردن کادر فارسی ناموفق بود: " + str(exc)[:140])

    def start_listening(self):
        """Start the persistent microphone service after Android permission callback."""
        if platform != "android":
            self.set_status("سرویس گفتار پس‌زمینه فقط روی اندروید فعال است.")
            return
        try:
            from android.permissions import request_permissions, Permission
            from jnius import autoclass

            def _start(*permission_results):
                try:
                    # Query Android's actual permission state. Callback payloads vary
                    # between python-for-android versions (bool vs integer result codes).
                    try:
                        from android.permissions import check_permission
                        mic_granted = bool(check_permission(Permission.RECORD_AUDIO))
                    except Exception:
                        grants = permission_results[1] if len(permission_results) > 1 else None
                        result = grants[0] if grants else None
                        if isinstance(result, bool):
                            mic_granted = result
                        else:
                            try:
                                mic_granted = int(result) == 0
                            except Exception:
                                mic_granted = str(result).strip().lower() in ("true", "granted", "permission_granted")
                    if not mic_granted:
                        self.set_status("مجوز میکروفون واقعاً فعال نیست؛ از تنظیمات برنامه اجازه میکروفون را بررسی کن.")
                        return

                    PythonActivity = autoclass("org.kivy.android.PythonActivity")
                    VoiceService = autoclass("org.tabdeal.voiceassistant2.ServiceVoice")
                    VoiceService.start(PythonActivity.mActivity, "")
                    self.set_status("درخواست شروع شنود ارسال شد؛ حالا یک جمله بگو.")
                except Exception as exc:
                    self.set_status("شروع سرویس گفتار ناموفق بود: " + str(exc)[:160])

            # Request only the required microphone permission. Notification permission
            # is optional and must not be confused with the microphone grant result.
            request_permissions([Permission.RECORD_AUDIO], _start)
            self.set_status("در حال دریافت مجوز میکروفون…")
        except Exception as exc:
            self.set_status("مجوز یا سرویس میکروفون آماده نیست: " + str(exc)[:160])

    def stop_voice_service(self):
        if platform != "android":
            self.set_status("دستیار متوقف شد.")
            return
        try:
            from jnius import autoclass
            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            VoiceService = autoclass("org.tabdeal.voiceassistant2.ServiceVoice")
            VoiceService.stop(PythonActivity.mActivity)
            self.set_status("دستیار کاملاً متوقف شد.")
        except Exception as exc:
            self.set_status("توقف سرویس ناموفق بود: " + str(exc)[:100])

    def _on_activity_result(self, request_code, result_code, data):
        if request_code != self.REQUEST_SPEECH or data is None:
            return
        try:
            from jnius import autoclass
            Activity = autoclass("android.app.Activity")
            RecognizerIntent = autoclass("android.speech.RecognizerIntent")
            results = data.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)
            if results and results.size() > 0:
                phrase = str(results.get(0))
                self.run_command(phrase)
        except Exception as exc:
            self.set_status("خواندن نتیجه گفتار ناموفق بود: " + str(exc)[:100])

    def run_last_command(self):
        if not self._last_command:
            self.set_status("ابتدا از گزینه نوشتن فرمان فارسی یک فرمان وارد کن.")
            return
        self.run_command(self._last_command)

    def run_command(self, command):
        text = (command or "").strip()
        self._last_command = text
        normalized = text.replace("ي", "ی").replace("ك", "ک").strip().lower()
        if not text:
            self.set_status("اول یک فرمان بنویس یا صحبت کن.")
            return
        if any(word in normalized for word in ("فیوچرز", "futures", "معاملات")):
            self._launch_package("org.tabdeal.futuresanalyzer", "برای باز کردن فیوچرز تلاش می‌کنم.")
        elif any(word in normalized for word in ("چت جی پی تی", "chatgpt", "هوش مصنوعی")):
            self._launch_package("com.openai.chatgpt", "برای باز کردن ChatGPT تلاش می‌کنم.")
        elif any(word in text for word in ("سلام", "درود")):
            self.set_status("سلام! آماده‌ام کمکت کنم.", speak=True)
        elif any(word in text for word in ("ساعت", "زمان")):
            from datetime import datetime
            self.set_status("زمان فعلی دستگاه: " + datetime.now().strftime("%H:%M"), speak=True)
        else:
            self.set_status("فرمان دریافت شد: " + text + "؛ برای اجرای این کار هنوز باید قابلیت مربوطه اضافه شود.", speak=True)

    def _launch_package(self, package_name, message):
        if platform != "android":
            self.set_status(message)
            return
        try:
            from jnius import autoclass
            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            pm = PythonActivity.mActivity.getPackageManager()
            intent = pm.getLaunchIntentForPackage(package_name)
            if intent is None:
                self.set_status("این برنامه روی گوشی پیدا نشد: " + package_name)
                return
            PythonActivity.mActivity.startActivity(intent)
            self.set_status(message)
        except Exception as exc:
            self.set_status("باز کردن برنامه ناموفق بود: " + str(exc)[:100])

    def speak(self, message):
        raw_message = str(getattr(self, "_last_status_raw", "") or message)
        if self.tts is None:
            self._pending_speech = raw_message
            self.set_status("موتور گفتار هنوز آماده نیست؛ پاسخ پس از آماده‌شدن پخش می‌شود.")
            return
        if not self._tts_ready:
            self._pending_speech = raw_message
            self.set_status("موتور گفتار در حال آماده‌شدن است؛ پاسخ در صف پخش قرار گرفت.")
            return
        try:
            from jnius import autoclass
            Bundle = autoclass("android.os.Bundle")
            params = Bundle()
            result = self.tts.speak(raw_message, 0, params, "tabdeal-assistant")
            if int(result) != 0:
                raise RuntimeError("TextToSpeech.speak returned " + str(result))
        except Exception as exc:
            self.set_status("پخش صدا ناموفق بود: " + str(exc)[:100])

    def on_stop(self):
        try:
            if self.tts is not None:
                self.tts.stop()
                self.tts.shutdown()
        except Exception:
            pass

if __name__ == "__main__":
    VoiceAssistantApp().run()
