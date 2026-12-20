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
tts = None
_tts_listener = None
_tts_ready = False
_tts_pending = None
service = None

def _speak(text):
    global tts, _tts_listener, _tts_ready, _tts_pending
    try:
        if tts is None:
            _tts_pending = str(text)
            TextToSpeech = autoclass("android.speech.tts.TextToSpeech")
            Locale = autoclass("java.util.Locale")
            class Init(PythonJavaClass):
                __javainterfaces__ = ["android/speech/tts/TextToSpeech$OnInitListener"]
                __javacontext__ = "app"
                @java_method("(I)V")
                def onInit(self, status):
                    global _tts_ready, _tts_pending
                    try:
                        if status == 0:
                            result = tts.setLanguage(Locale("fa", "IR"))
                            _tts_ready = result >= 0
                            if _tts_ready and _tts_pending:
                                tts.speak(_tts_pending, 0, None, "voice-assistant")
                                _tts_pending = None
                    except Exception:
                        pass
            _tts_listener = Init()
            tts = TextToSpeech(service, _tts_listener)
        elif _tts_ready:
            tts.speak(str(text), 0, None, "voice-assistant")
        else:
            _tts_pending = str(text)
    except Exception:
        pass

def _launch_futures():
    try:
        pm = service.getPackageManager()
        intent = pm.getLaunchIntentForPackage("org.tabdeal.futuresanalyzer")
        if intent is not None:
            intent.addFlags(0x10000000)
            service.startActivity(intent)
            _speak("برنامه فیوچرز باز شد")
        else:
            _speak("برنامه فیوچرز نصب نیست")
    except Exception:
        _speak("باز کردن فیوچرز انجام نشد")

def _handle_phrase(phrase):
    global RUNNING
    text = (phrase or "").strip()
    if not text:
        return
    normalized = text.replace("ي", "ی").replace("ك", "ک").lower()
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
    if "فیوچرز" in normalized or "futures" in normalized or "بازار" in normalized:
        _launch_futures()
    elif "سلام" in normalized:
        _speak("سلام، آماده اجرای فرمان هستم")
    else:
        _speak("فرمان دریافت شد")

def _schedule_restart(delay=900):
    if not RUNNING or handler is None or restart_runnable is None:
        return
    try:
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
        if recognizer is None:
            SpeechRecognizer = autoclass("android.speech.SpeechRecognizer")
            recognizer = SpeechRecognizer.createSpeechRecognizer(service)
            recognizer.setRecognitionListener(listener)
        recognizer.startListening(intent)
    except Exception:
        _schedule_restart(1800)

def main():
    global service, listener, handler, restart_runnable, RUNNING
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
                _start_recognition()
        restart_runnable = Restart()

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
                _schedule_restart(1000 if error in (6, 7, 8) else 1600)
            @java_method("(Landroid/os/Bundle;)V")
            def onResults(self, results):
                try:
                    SpeechRecognizer = autoclass("android.speech.SpeechRecognizer")
                    key = autoclass("android.speech.RecognizerIntent").EXTRA_RESULTS
                    phrases = results.getStringArrayList(key)
                    if phrases is not None and phrases.size() > 0:
                        _handle_phrase(str(phrases.get(0)))
                except Exception:
                    pass
                _schedule_restart(700)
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
            if recognizer is not None:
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
