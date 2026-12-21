# -*- coding: utf-8 -*-
from kivy.app import App
from kivy.uix.popup import Popup
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.textinput import TextInput
from kivy.uix.button import Button as KivyButton
from kivy.metrics import dp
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
            # Use the stable legacy HashMap overload; PyJNIus can fail to resolve
            # the newer Bundle/utteranceId overload on some Android builds.
            HashMap = autoclass("java.util.HashMap")
            params = HashMap()
            params.put("utteranceId", "tabdeal-assistant")
            result = self.tts.speak(str(message), 0, params)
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
            activity.bind(on_activity_result=self._on_activity_result,
                           on_new_intent=self._on_new_intent)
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
        """Show a Kivy-native command popup; avoids fragile Android dialog bridges."""
        try:
            content = BoxLayout(orientation="vertical", spacing=dp(12), padding=dp(14))
            edit = TextInput(
                text="",
                hint_text=shape_rtl("فرمان را اینجا بنویس"),
                multiline=False,
                font_name="PersianNoto",
                font_size="18sp",
                halign="right",
                size_hint_y=None,
                height=dp(58),
            )
            content.add_widget(edit)
            actions = BoxLayout(orientation="horizontal", spacing=dp(10), size_hint_y=None, height=dp(50))
            popup = Popup(
                title=shape_rtl("نوشتن فرمان فارسی"),
                content=content,
                size_hint=(0.92, None),
                height=dp(190),
                auto_dismiss=True,
            )
            def submit_command(_instance):
                value = str(edit.text or "").strip().replace("ي", "ی").replace("ك", "ک")
                if not value:
                    self.set_status("ابتدا فرمان را بنویس.")
                    return
                self._last_command = value
                popup.dismiss()
                Clock.schedule_once(lambda _dt: self.run_command(value), 0.1)
            run_button = KivyButton(text=shape_rtl("اجرا"), font_name="PersianNoto")
            cancel_button = KivyButton(text=shape_rtl("انصراف"), font_name="PersianNoto")
            run_button.bind(on_release=submit_command)
            cancel_button.bind(on_release=lambda _instance: popup.dismiss())
            actions.add_widget(cancel_button)
            actions.add_widget(run_button)
            content.add_widget(actions)
            self._command_popup = popup
            popup.open()
            Clock.schedule_once(lambda _dt: setattr(edit, "focus", True), 0.25)
            self.set_status("فرمان را در کادر بازشده بنویس.")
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
        if any(word in normalized for word in ("پاسخ چت جی پی تی رو بخون", "پاسخ چت جی پی تی را بخوان", "جواب چت جی پی تی رو بخون", "جواب چت جی پی تی را بخوان", "پاسخ کپی شده رو بخون", "پاسخ کپی شده را بخوان", "read chatgpt answer")):
            self._launch_read_chatgpt_answer()
        elif any(word in normalized for word in ("گزارش رو به چت جی پی تی بفرست", "گزارش را به چت جی پی تی بفرست", "ارسال گزارش به چت جی پی تی", "گزارش فیوچرز به چت جی پی تی", "گزارش رو بفرست برای چت جی پی تی", "گزارش را بفرست برای چت جی پی تی", "send report to chatgpt")):
            self._launch_futures_share_report()
        elif normalized in ("آزمایش دوباره", "آزمایش مجدد", "دوباره آزمایش کن"):
            self._launch_futures_command("RUN_DIAGNOSTICS_CHECK")
        elif any(word in normalized for word in ("برو مرکز عیب‌یابی", "برو مرکز عیب یابی", "مرکز عیب‌یابی", "مرکز عیب یابی", "گزارش فیوچرز", "گزارش عیب‌یابی", "گزارش عیب یابی")):
            self._launch_futures_diagnostics()
        elif any(word in normalized for word in ("فیوچرز", "futures", "معاملات")):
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

    def _launch_read_chatgpt_answer(self):
        """Bring this app to foreground and read text the user copied from ChatGPT."""
        if platform != "android":
            self.set_status("خواندن پاسخ کپی‌شده فقط در نسخه اندروید فعال است.")
            return
        try:
            from jnius import autoclass
            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            intent = activity.getPackageManager().getLaunchIntentForPackage(
                "org.tabdeal.voiceassistant2"
            )
            if intent is None:
                self.set_status("برنامه دستیار صوتی پیدا نشد.", speak=True)
                return
            Intent = autoclass("android.content.Intent")
            intent.setAction("org.tabdeal.voiceassistant2.READ_CHATGPT_CLIPBOARD")
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP)
            activity.startActivity(intent)
        except Exception as exc:
            self.set_status("دسترسی به پاسخ کپی‌شده ناموفق بود: " + str(exc)[:110], speak=True)

    def _on_new_intent(self, intent):
        # Android delivers SINGLE_TOP launches here when the assistant is already open.
        Clock.schedule_once(lambda _dt, incoming=intent: self._consume_assistant_intent(incoming), 0.2)

    def _consume_assistant_intent(self, incoming_intent=None):
        try:
            from jnius import autoclass
            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            intent = incoming_intent if incoming_intent is not None else activity.getIntent()
            if intent is None or str(intent.getAction() or "") != "org.tabdeal.voiceassistant2.READ_CHATGPT_CLIPBOARD":
                return
            # Consume first so a later resume cannot repeat the same speech.
            intent.setAction("")
            manager = activity.getSystemService("clipboard")
            clip = manager.getPrimaryClip() if manager is not None else None
            if clip is None or int(clip.getItemCount()) < 1:
                self.set_status("متنی در کلیپ‌بورد نیست. پاسخ ChatGPT را کپی کن و دوباره فرمان بده.", speak=True)
                return
            item = clip.getItemAt(0)
            value = str(item.coerceToText(activity) or "").strip()
            if not value:
                self.set_status("متن کپی‌شده خالی است.", speak=True)
                return
            if len(value) > 8000:
                value = value[:8000] + " ادامه پاسخ طولانی است و برای خواندن بریده شد."
            self.set_status(value, speak=True)
        except Exception as exc:
            self.set_status("خواندن کلیپ‌بورد ناموفق بود: " + str(exc)[:110], speak=True)

    def on_start(self):
        Clock.schedule_once(lambda _dt: self._consume_assistant_intent(), 0.35)

    def on_resume(self):
        Clock.schedule_once(lambda _dt: self._consume_assistant_intent(), 0.25)
        return True

    def _launch_futures_command(self, command):
        """Send a constrained command to the installed Futures Analyzer app."""
        if platform != "android":
            self.set_status("این فرمان فقط در نسخه اندروید قابل اجراست.")
            return
        try:
            from jnius import autoclass
            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            pm = activity.getPackageManager()
            intent = pm.getLaunchIntentForPackage("org.tabdeal.futuresanalyzer")
            if intent is None:
                self.set_status("برنامه فیوچرز روی گوشی نصب نیست.")
                return
            Intent = autoclass("android.content.Intent")
            intent.setAction("org.tabdeal.futuresanalyzer.VOICE_COMMAND")
            intent.putExtra("voice_command", str(command))
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP)
            activity.startActivity(intent)
            self.set_status("فرمان آزمایش دوباره به فیوچرز ارسال شد.", speak=True)
        except Exception as exc:
            self.set_status("ارسال فرمان به فیوچرز ناموفق بود: " + str(exc)[:110], speak=True)

    def _launch_futures_share_report(self):
        """Ask Futures Analyzer to sanitize its live report and open Android's share chooser."""
        if platform != "android":
            self.set_status("انتقال گزارش به ChatGPT فقط در نسخه اندروید قابل اجراست.")
            return
        try:
            from jnius import autoclass
            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            intent = activity.getPackageManager().getLaunchIntentForPackage(
                "org.tabdeal.futuresanalyzer"
            )
            if intent is None:
                self.set_status("برنامه فیوچرز روی گوشی نصب نیست.", speak=True)
                return
            Intent = autoclass("android.content.Intent")
            intent.setAction("org.tabdeal.futuresanalyzer.SHARE_DIAGNOSTICS")
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP)
            activity.startActivity(intent)
            self.set_status("گزارش فیوچرز آماده انتقال است؛ ChatGPT را در پنجره اشتراک‌گذاری انتخاب و ارسال را تأیید کن.", speak=True)
        except Exception as exc:
            self.set_status("درخواست انتقال گزارش ناموفق بود: " + str(exc)[:110], speak=True)

    def _launch_futures_diagnostics(self):
        """Open Futures Analyzer and request its read-only diagnostics screen."""
        if platform != "android":
            self.set_status("مرکز عیب‌یابی فقط در نسخه اندروید قابل بازشدن است.")
            return
        try:
            from jnius import autoclass
            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            pm = activity.getPackageManager()
            intent = pm.getLaunchIntentForPackage("org.tabdeal.futuresanalyzer")
            if intent is None:
                self.set_status("برنامه فیوچرز روی گوشی نصب نیست.")
                return
            Intent = autoclass("android.content.Intent")
            intent.setAction("org.tabdeal.futuresanalyzer.OPEN_DIAGNOSTICS")
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP)
            activity.startActivity(intent)
            self.set_status("مرکز عیب‌یابی فیوچرز باز می‌شود؛ برای انتقال گزارش، دکمه ارسال به ChatGPT را بزن و ارسال را در برنامه تأیید کن.", speak=True)
        except Exception as exc:
            self.set_status("بازکردن مرکز عیب‌یابی ناموفق بود: " + str(exc)[:110], speak=True)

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
            HashMap = autoclass("java.util.HashMap")
            params = HashMap()
            params.put("utteranceId", "tabdeal-assistant")
            result = self.tts.speak(raw_message, 0, params)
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
