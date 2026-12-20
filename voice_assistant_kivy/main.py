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
    TextInput:
        id: command
        hint_text: "متن فرمان را اینجا بنویس"
        font_name: "PersianNoto"
        halign: "right"
        base_direction: "rtl"
        multiline: False
        size_hint_y: None
        height: "52dp"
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
        on_release: app.run_command(root.ids.command.text)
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
        self._pending_speech = None
        self._last_status_raw = ""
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
            self.tts.speak(message, 0, None, "tabdeal-assistant")
        except Exception:
            self._pending_speech = message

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
                        if status == 0:
                            language_result = app.tts.setLanguage(Locale("fa", "IR"))
                            app._tts_ready = language_result >= 0
                            Clock.schedule_once(lambda _dt: app._speak_when_ready(), 0)
                    except Exception:
                        pass

            self._tts_listener = InitListener()
            self.tts = TextToSpeech(PythonActivity.mActivity, self._tts_listener)
            from android import activity
            activity.bind(on_activity_result=self._on_activity_result)
        except Exception as exc:
            self.set_status("امکانات صوتی آماده نشد: " + str(exc)[:100])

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
                    # python-for-android calls callbacks as (permissions, grant_results).
                    grants = permission_results[1] if len(permission_results) > 1 else None
                    if grants is not None:
                        try:
                            mic_granted = int(grants[0]) == 0
                        except Exception:
                            mic_granted = bool(grants[0]) if grants else False
                        if not mic_granted:
                            self.set_status("مجوز میکروفون داده نشد؛ از تنظیمات گوشی اجازه میکروفون را فعال کن.")
                            return

                    PythonActivity = autoclass("org.kivy.android.PythonActivity")
                    VoiceService = autoclass("org.tabdeal.voiceassistant.ServiceVoice")
                    VoiceService.start(PythonActivity.mActivity, "")
                    self.set_status("درخواست شروع شنود ارسال شد؛ حالا یک جمله بگو.")
                except Exception as exc:
                    self.set_status("شروع سرویس گفتار ناموفق بود: " + str(exc)[:160])

            # Microphone is required; notification permission is optional on Android 13+.
            request_permissions([Permission.RECORD_AUDIO, "android.permission.POST_NOTIFICATIONS"], _start)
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
            VoiceService = autoclass("org.tabdeal.voiceassistant.ServiceVoice")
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
                self.root.ids.command.text = phrase
                self.run_command(phrase)
        except Exception as exc:
            self.set_status("خواندن نتیجه گفتار ناموفق بود: " + str(exc)[:100])

    def run_command(self, command):
        text = (command or "").strip()
        normalized = text.lower()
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
        if self.tts is None:
            self.set_status("موتور گفتار هنوز آماده نیست.")
            return
        try:
            self.tts.speak(str(getattr(self, "_last_status_raw", message)), 0, None, "tabdeal-assistant")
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
