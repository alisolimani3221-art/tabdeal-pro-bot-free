# دستیار صوتی اندروید — MVP در حال توسعه

برنامه‌ای مستقل از تحلیل‌گر فیوچرز، با شناسه `ir.tabdeal.voiceassistant` و هدف آزمایش روی Samsung Galaxy A22 / Android 13.

## قابلیت‌های پیاده‌سازی‌شده در شاخه فعلی
- پروژه Native Android با Kotlin و رابط فارسی راست‌به‌چپ.
- ورود فرمان به‌صورت تایپی و ورودی گفتار از رابط سیستم.
- پاسخ صوتی فارسی با موتور TTS نصب‌شده روی گوشی.
- سرویس میکروفون foreground با اعلان دائمی، دکمه شروع/توقف و تلاش برای بازشناسی پیوسته فارسی.
- انتخاب بازشناسی آفلاین دستگاه در صورت پشتیبانی، با fallback به سرویس تشخیص گفتار سیستم.
- تشخیص چند فرمان آزمایشی: «توقف شنود»، «ChatGPT» و «فیوچرز».
- workflow مستقل برای ساخت debug APK.

## محدودیت‌ها و موارد آزمایش‌نشده
- سرویس پس‌زمینه هنوز روی گوشی واقعی آزمایش نشده؛ پایداری با صفحه خاموش، محدودیت باتری Samsung و بازراه‌اندازی پس از خطای SpeechRecognizer باید تست شود.
- بازشناسی صدای فارسی و بسته آفلاین زبان به موتور گفتار دستگاه وابسته است.
- این نسخه صدای صاحب گوشی را احراز هویت نمی‌کند؛ هر صدای قابل‌تشخیص ممکن است فرمان را فعال کند. برای اقدام حساس باید تأیید جداگانه اضافه شود.
- فرمان تشخیص داده‌شده در حالت پس‌زمینه فعلاً اعلان می‌دهد؛ بازکردن خودکار برنامه‌ها از پس‌زمینه به محدودیت‌های Android وابسته است و هنوز تضمین نشده.
- ارسال گزارش به ChatGPT، دسترسی Accessibility، کنترل صفحه و دستیار بیدارباش اختصاصی هنوز پیاده‌سازی نشده‌اند.
- خاموش‌کردن اجباری برنامه (Force Stop) یا محدودیت‌های سیستم ممکن است سرویس را متوقف کند.

## حریم خصوصی و ایمنی
- برنامه هیچ صدای خامی را عمداً در فایل ذخیره یا به سرور اختصاصی ارسال نمی‌کند؛ اما در حالت تشخیص گفتار آنلاین، موتور تشخیص گفتار سیستم ممکن است از سرویس شبکه‌ای خودش استفاده کند.
- شنود فقط با اقدام صریح کاربر و نمایش اعلان foreground شروع می‌شود و از اعلان هم قابل توقف است.
- هیچ دسترسی به حساب صرافی، کلید API یا سفارش‌گذاری ندارد.

## ساخت APK
در GitHub Actions، workflow با نام **Build Voice Assistant APK** در شاخه `feature/voice-assistant-android-mvp` اجرا می‌شود. خروجی debug APK امضانشده است و تا پایان build و تست دستگاه نسخه نهایی محسوب نمی‌شود.


## Clean-install test build 0.1.6-test

This temporary Android 13 test build uses the isolated application ID `ir.tabdeal.voiceassistant.test` and the standard CI debug signing key. It is intended only to test whether the APK installs and launches on a clean device. It is not a production release; debug signatures can change between CI runs, so uninstall this test package before installing a later test build.
