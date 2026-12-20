[app]
title = دستیار صوتی
package.name = voiceassistant
package.domain = org.tabdeal
source.dir = .
source.include_exts = py,kv,png,jpg,atlas,ttf,txt,svg
version = 0.1.21
requirements = python3,kivy==2.3.0,pyjnius,arabic-reshaper==3.0.0,python-bidi==0.4.2
orientation = portrait
fullscreen = 0
icon.filename = %(source.dir)s/icon.png
android.permissions = INTERNET,RECORD_AUDIO,FOREGROUND_SERVICE,FOREGROUND_SERVICE_MICROPHONE,POST_NOTIFICATIONS
android.api = 35
android.minapi = 23
android.archs = arm64-v8a
android.numeric_version = 121
android.allow_backup = False
android.services = Voice:voice_service.py:foreground:sticky:foregroundServiceType=microphone
android.release_artifact = apk
p4a.branch = v2024.01.21
android.accept_sdk_license = True

[buildozer]
log_level = 2
warn_on_root = 1
