# -*- coding: utf-8 -*-
"""Persistent Persian voice command foreground service for Android."""
import os
import time
import traceback

try:
    from jnius import autoclass, PythonJavaClass, java_method
except Exception:
    autoclass = None

RUNNING = True
recognizer = None
listener = None
handler = None
restart_runnable = None
restart_pending = False
is_speaking = False
speech_start_runnable = None
speech_check_runnable = None
speech_check_attempts = 0
pending_speech = None
tts = None
_tts_listener = None
_tts_ready = False
_tts_pending = None
service = None

def _log_tts(message):
    try:
        path = os.path.join(os.environ.get("ANDROID_PRIVATE", "/data/local/tmp"), "voice_tts.log")
        with open(path, "a") as f:
            f.write(str(message) + "\n")
    except Exception:
        pass

def _say_now(message):
    """Serialize microphone cancellation and TTS on Android's main looper."""
    global is_speaking, pending_speech, speech_check_attempts
    try:
        if handler is None or speech_start_runnable is None:
            _cancel_recognition()
            HashMap = autoclass("java.util.HashMap")
            params = HashMap()
            params.put("utteranceId", "assistant-response")
            result = tts.speak(str(message), 0, params)
            if int(result) != 0:
                _log_tts("speak failed result=" + str(result))
                is_speaking = False
                _schedule_restart(1200)
            return
        is_speaking = True
        pending_speech = str(message)
        speech_check_attempts = 0
        if speech_check_runnable is not None:
            handler.removeCallbacks(speech_check_runnable)
        handler.removeCallbacks(speech_start_runnable)
        handler.post(speech_start_runnable)
    except Exception:
        is_speaking = False
        _log_tts("speak exception: " + traceback.format_exc())
        _schedule_restart(1500)

def _begin_speech():
    """Run on the main looper: stop recognition first, then start TTS."""
    global pending_speech, speech_check_attempts, is_speaking
    try:
        _cancel_recognition()
        message = pending_speech
        pending_speech = None
        if not message:
            is_speaking = False
            _schedule_restart(500)
            return
        HashMap = autoclass("java.util.HashMap")
        params = HashMap()
        params.put("utteranceId", "assistant-response")
        result = tts.speak(str(message), 0, params)
        _log_tts("speak result=" + str(result))
        if int(result) != 0:
            is_speaking = False
            _schedule_restart(1200)
            return
        speech_check_attempts = 0
        if speech_check_runnable is not None:
            handler.postDelayed(speech_check_runnable, 650)
    except Exception:
        is_speaking = False
        _log_tts("begin speech exception: " + traceback.format_exc())
        _schedule_restart(1500)

def _check_speech_playback():
    """Poll TextToSpeech.isSpeaking; avoids implementing an abstract Java class."""
    global speech_check_attempts, is_speaking
    try:
        speech_check_attempts += 1
        speaking = bool(tts is not None and tts.isSpeaking())
        if speaking and speech_check_attempts < 100:
            handler.postDelayed(speech_check_runnable, 250)
            return
        # Allow a short startup grace period before treating an idle engine as done.
        if not speaking and speech_check_attempts < 3:
            handler.postDelayed(speech_check_runnable, 300)
            return
        if speaking:
            _log_tts("TTS playback poll timeout")
        _speech_finished()
    except Exception:
        _log_tts("playback poll exception: " + traceback.format_exc())
        _speech_finished()

def _cancel_recognition():
    try:
        if recognizer is not None:
            recognizer.cancel()
    except Exception:
        pass

def _speech_finished():
    global is_speaking, pending_speech
    is_speaking = False
    pending_speech = None
    _log_tts("speech playback finished")
    _schedule_restart(450)

def _speak(text):
    global tts, _tts_listener, _tts_ready, _tts_pending, is_speaking
    message = str(text)
    try:
        if tts is None:
            is_speaking = True
            _tts_pending = message
            TextToSpeech = autoclass("android.speech.tts.TextToSpeech")
            Locale = autoclass("java.util.Locale")

            class Init(PythonJavaClass):
                __javainterfaces__ = ["android/speech/tts/TextToSpeech$OnInitListener"]
                __javacontext__ = "app"

                @java_method("(I)V")
                def onInit(self, status):
                    global _tts_ready, _tts_pending, is_speaking
                    try:
                        _log_tts("onInit status=" + str(status))
                        if status != 0:
                            is_speaking = False
                            _tts_pending = None
                            _schedule_restart(1200)
                            return
                        # Try the regional Persian voice, then generic Persian.
                        result = tts.setLanguage(Locale("fa", "IR"))
                        _log_tts("fa-IR language result=" + str(result))
                        if result < 0:
                            result = tts.setLanguage(Locale("fa"))
                            _log_tts("fa language result=" + str(result))
                        # Both missing data (-1) and unsupported language (-2) fail.
                        if result < 0:
                            result = tts.setLanguage(Locale.getDefault())
                            _log_tts("default language result=" + str(result))
                        _tts_ready = result >= 0
                        if not _tts_ready:
                            is_speaking = False
                            _tts_pending = None
                            _schedule_restart(1200)
                            return
                        tts.setSpeechRate(0.92)
                        tts.setPitch(1.0)
                        if _tts_ready and _tts_pending:
                            pending = _tts_pending
                            _tts_pending = None
                            _say_now(pending)
                    except Exception:
                        is_speaking = False
                        _tts_pending = None
                        _log_tts("init exception: " + traceback.format_exc())
                        _schedule_restart(1200)

            _tts_listener = Init()
            # Respect Android's selected speech engine rather than forcing a
            # vendor package that may be absent or disabled on this device.
            tts = TextToSpeech(service, _tts_listener)
            _log_tts("Android selected TTS engine instance created")
        elif _tts_ready:
            _say_now(message)
        else:
            _tts_pending = message
            _log_tts("speech queued until TTS init")
    except Exception:
        is_speaking = False
        _tts_pending = None
        _log_tts("speak setup exception: " + traceback.format_exc())
        _schedule_restart(1200)

def _launch_assistant_clipboard():
    """Open the assistant activity to read user-copied ChatGPT text in foreground."""
    try:
        Intent = autoclass("android.content.Intent")
        intent = service.getPackageManager().getLaunchIntentForPackage("org.tabdeal.voiceassistant2")
        if intent is None:
            _speak("برنامه دستیار صوتی نصب نیست")
            return
        intent.setAction("org.tabdeal.voiceassistant2.READ_CHATGPT_CLIPBOARD")
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP)
        service.startActivity(intent)
    except Exception as exc:
        _log_tts("clipboard handoff error=" + str(exc)[:180])
        _speak("باز کردن پاسخ کپی شده ناموفق بود")

def _launch_futures(open_diagnostics=False, command="", share_diagnostics=False):
    """Send a narrowly allowlisted voice action to the Futures Analyzer app."""
    try:
        pm = service.getPackageManager()
        intent = pm.getLaunchIntentForPackage("org.tabdeal.futuresanalyzer")
        if intent is not None:
            intent.addFlags(0x10000000 | 0x20000000)
            if share_diagnostics:
                intent.setAction("org.tabdeal.futuresanalyzer.SHARE_DIAGNOSTICS")
            elif command == "RUN_DIAGNOSTICS_CHECK":
                intent.setAction("org.tabdeal.futuresanalyzer.VOICE_COMMAND")
                intent.putExtra("voice_command", "RUN_DIAGNOSTICS_CHECK")
            elif open_diagnostics:
                intent.setAction("org.tabdeal.futuresanalyzer.OPEN_DIAGNOSTICS")
            service.startActivity(intent)
            if share_diagnostics:
                _speak("گزارش فیوچرز آماده انتقال است؛ چت جی پی تی را انتخاب و ارسال را تأیید کن")
            elif command == "RUN_DIAGNOSTICS_CHECK":
                _speak("فرمان آزمایش دوباره به فیوچرز ارسال شد")
            elif open_diagnostics:
                _speak("مرکز عیب‌یابی فیوچرز باز می‌شود")
            else:
                _speak("برنامه فیوچرز باز شد")
        else:
            _speak("برنامه فیوچرز نصب نیست")
    except Exception as exc:
        _log_tts("launch Futures failed: " + str(exc)[:160])
        _speak("ارسال فرمان به فیوچرز انجام نشد")

def _handle_phrase(phrase):
    global RUNNING
    text = (phrase or "").strip()
    if not text:
        return
    normalized = text.replace("ي", "ی").replace("ك", "ک").strip().lower()
    _log_tts("recognized phrase=" + normalized)
    if any(x in normalized for x in ("خروج", "توقف دستیار", "خاموش شو", "پایان کار")):
        RUNNING = False
        try:
            if recognizer is not None:
                recognizer.destroy()
        except Exception:
            pass
        try:
            service.stopSelf()
        except Exception:
            pass
        return
    if any(x in normalized for x in ("پاسخ چت جی پی تی رو بخون", "پاسخ چت جی پی تی را بخوان", "جواب چت جی پی تی رو بخون", "جواب چت جی پی تی را بخوان", "پاسخ کپی شده رو بخون", "پاسخ کپی شده را بخوان", "read chatgpt answer")):
        _launch_assistant_clipboard()
    elif any(x in normalized for x in ("گزارش رو به چت جی پی تی بفرست", "گزارش را به چت جی پی تی بفرست", "ارسال گزارش به چت جی پی تی", "گزارش فیوچرز به چت جی پی تی", "گزارش رو بفرست برای چت جی پی تی", "گزارش را بفرست برای چت جی پی تی", "send report to chatgpt")):
        _launch_futures(share_diagnostics=True)
    elif normalized in ("آزمایش دوباره", "آزمایش مجدد", "دوباره آزمایش کن"):
        _launch_futures(command="RUN_DIAGNOSTICS_CHECK")
    elif any(x in normalized for x in ("برو مرکز عیب‌یابی", "برو مرکز عیب یابی", "مرکز عیب‌یابی", "مرکز عیب یابی", "گزارش فیوچرز", "گزارش عیب‌یابی", "گزارش عیب یابی")):
        _launch_futures(open_diagnostics=True)
    elif "فیوچرز" in normalized or "futures" in normalized or "بازار" in normalized:
        _launch_futures()
    elif "سلام" in normalized:
        _speak("سلام، آماده اجرای فرمان هستم")
    else:
        _speak("فرمان دریافت شد")

def _schedule_restart(delay=900):
    if not RUNNING or is_speaking or handler is None or restart_runnable is None:
        return
    try:
        handler.removeCallbacks(restart_runnable)
        handler.postDelayed(restart_runnable, delay)
    except Exception:
        pass

def _start_recognition():
    global recognizer
    if not RUNNING:
        return
    try:
        Intent = autoclass("android.content.Intent")
        RecognizerIntent = autoclass("android.speech.RecognizerIntent")
        intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
        intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
        intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE, "fa-IR")
        intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_PREFERENCE, "fa-IR")
        intent.putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, False)
        # Reduce the recognizer end-of-utterance silence wait for quicker replies.
        intent.putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS, 850)
        intent.putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_POSSIBLY_COMPLETE_SILENCE_LENGTH_MILLIS, 500)
        if recognizer is None:
            SpeechRecognizer = autoclass("android.speech.SpeechRecognizer")
            recognizer = SpeechRecognizer.createSpeechRecognizer(service)
            recognizer.setRecognitionListener(listener)
        recognizer.startListening(intent)
    except Exception:
        _schedule_restart(1800)

def main():
    global service, listener, handler, restart_runnable, speech_start_runnable, speech_check_runnable, RUNNING
    RUNNING = True
    try:
        PythonService = autoclass("org.kivy.android.PythonService")
        service = PythonService.mService
        Looper = autoclass("android.os.Looper")
        Handler = autoclass("android.os.Handler")
        handler = Handler(Looper.getMainLooper())

        class Restart(PythonJavaClass):
            __javainterfaces__ = ["java/lang/Runnable"]
            __javacontext__ = "app"
            @java_method("()V")
            def run(self):
                if RUNNING and not is_speaking:
                    _start_recognition()
        restart_runnable = Restart()

        class SpeechStart(PythonJavaClass):
            __javainterfaces__ = ["java/lang/Runnable"]
            __javacontext__ = "app"
            @java_method("()V")
            def run(self):
                if RUNNING and is_speaking:
                    _begin_speech()
        speech_start_runnable = SpeechStart()

        class SpeechCheck(PythonJavaClass):
            __javainterfaces__ = ["java/lang/Runnable"]
            __javacontext__ = "app"
            @java_method("()V")
            def run(self):
                if RUNNING and is_speaking:
                    _check_speech_playback()
        speech_check_runnable = SpeechCheck()

        class Recognition(PythonJavaClass):
            __javainterfaces__ = ["android/speech/RecognitionListener"]
            __javacontext__ = "app"
            @java_method("(Landroid/os/Bundle;)V")
            def onReadyForSpeech(self, params): pass
            @java_method("()V")
            def onBeginningOfSpeech(self): pass
            @java_method("(F)V")
            def onRmsChanged(self, rmsdB): pass
            @java_method("([B)V")
            def onBufferReceived(self, buffer): pass
            @java_method("()V")
            def onEndOfSpeech(self): pass
            @java_method("(I)V")
            def onError(self, error):
                _log_tts("recognition error=" + str(error))
                _schedule_restart(900 if error == 8 else 650)
            @java_method("(Landroid/os/Bundle;)V")
            def onResults(self, results):
                try:
                    key = autoclass("android.speech.RecognizerIntent").EXTRA_RESULTS
                    phrases = results.getStringArrayList(key)
                    if phrases is not None and phrases.size() > 0:
                        _handle_phrase(str(phrases.get(0)))
                except Exception:
                    pass
                if not is_speaking:
                    _schedule_restart(300)
            @java_method("(Landroid/os/Bundle;)V")
            def onPartialResults(self, results): pass
            @java_method("(ILandroid/os/Bundle;)V")
            def onEvent(self, eventType, params): pass
        listener = Recognition()
        handler.post(restart_runnable)
        while RUNNING:
            time.sleep(0.5)
    except Exception:
        try:
            with open(os.path.join(os.environ.get("ANDROID_PRIVATE", "/data/local/tmp"), "voice_service_error.txt"), "w") as f:
                f.write(traceback.format_exc())
        except Exception:
            pass
    finally:
        try:
            if handler is not None:
                if restart_runnable is not None:
                    handler.removeCallbacks(restart_runnable)
                if speech_start_runnable is not None:
                    handler.removeCallbacks(speech_start_runnable)
                if speech_check_runnable is not None:
                    handler.removeCallbacks(speech_check_runnable)
        except Exception:
            pass
        try:
            if recognizer is not None:
                recognizer.cancel()
                recognizer.destroy()
        except Exception:
            pass
        try:
            if tts is not None:
                tts.shutdown()
        except Exception:
            pass

if __name__ == "__main__":
    main()
