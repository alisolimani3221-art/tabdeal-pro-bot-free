export function diagnoseStream(health, now = Date.now()) {
  const d = health.socket_diagnostics || {};
  const age = (value) => Number.isSafeInteger(value) ? Math.max(0, now - value) : null;
  const messageAge = age(d.last_message_time_ms);
  const tradeAge = age(health.last_accepted_trade_time_ms);
  const tradeValidationReasons = new Set(["invalid_or_missing_symbol", "symbol_mismatch", "invalid_price_or_quantity", "invalid_timestamp", "stale_or_future_trade", "invalid_sequence"]);
  const tradeRejectionCount = Number.isSafeInteger(d.trade_validation_rejection_count)
    ? d.trade_validation_rejection_count
    : (tradeValidationReasons.has(d.last_invalid_message_reason) ? Number(d.invalid_message_count) || 0 : 0);
  const tradeRejectionReason = d.last_trade_validation_rejection_reason || (tradeValidationReasons.has(d.last_invalid_message_reason) ? d.last_invalid_message_reason : null);
  const base = { code: "insufficient_evidence", title: "شواهد کافی برای تعیین علت قطعی وجود ندارد",
    certainty: "low", evidence: [], recommended_action: "گزارش‌های بعدی را جمع‌آوری کنید؛ اتصال را بی‌دلیل راه‌اندازی مجدد نکنید." };

  if (health.upstream === "connected" && tradeAge !== null && tradeAge > 30_000 && (messageAge === null || messageAge > 30_000)) {
    return { code: "upstream_silent", title: "اتصال برقرار است اما پیام تازه‌ای دریافت نمی‌شود",
      certainty: "medium", evidence: [`سن آخرین پیام: ${messageAge === null ? "نامشخص" : Math.round(messageAge / 1000) + " ثانیه"}`, `سن آخرین معامله معتبر: ${Math.round(tradeAge / 1000)} ثانیه`],
      recommended_action: "وضعیت منبع و سکوت WebSocket بررسی شود؛ علت سمت سرویس‌دهنده بدون لاگ آن قابل اثبات نیست." };
  }
  if (health.upstream === "connected" && tradeRejectionCount > 0 && tradeRejectionReason && tradeAge !== null && tradeAge > 30_000) {
    return { code: "message_validation_rejection", title: "پیام دریافت می‌شود اما دادهٔ معامله پذیرفته نمی‌شود",
      certainty: "high", evidence: [`آخرین علت رد معامله: ${tradeRejectionReason || "نامشخص"}`, `تعداد پیام‌های معاملاتی نامعتبر: ${tradeRejectionCount}`],
      recommended_action: "قالب پیام یا فیلدهای نماد، قیمت، مقدار و زمان با پیام واقعی منبع تطبیق داده شود." };
  }
  if (health.upstream === "disconnected" && d.last_disconnect_cause === "websocket_constructor_error") {
    return { code: "websocket_creation_failed", title: "ساخت اتصال WebSocket شکست خورده است",
      certainty: "high", evidence: [health.last_error || "خطای سازندهٔ WebSocket ثبت شده است."],
      recommended_action: "خطای ساخت اتصال و محدودیت‌های خروجی محیط اجرا بررسی شود." };
  }
  if (health.upstream === "disconnected" && d.last_disconnect_cause === "websocket_connect_timeout") {
    return { code: "websocket_connect_timeout", title: "اتصال WebSocket ساخته شد اما در مهلت ۳۰ ثانیه‌ای باز نشد",
      certainty: "high", evidence: ["رویداد open تا پایان مهلت اتصال ثبت نشده است.", health.last_error || "مهلت اتصال به پایان رسیده است."],
      recommended_action: "دسترس‌پذیری میزبان و برقراری WebSocket خروجی از محیط Worker بررسی شود؛ علت شبکه‌ای دقیق بدون لاگ دو سمت قابل تعیین نیست." };
  }
  if (health.upstream === "disconnected" && d.last_close_code === 1006) {
    return { code: "abnormal_websocket_close", title: "اتصال با بسته‌شدن غیرعادی خاتمه یافته است",
      certainty: "high", evidence: ["کد بسته‌شدن 1006 (بدون close handshake)", d.last_close_reason ? `دلیل ثبت‌شده: ${d.last_close_reason}` : "سرور مقابل دلیل متنی ارسال نکرده است."],
      recommended_action: "این کد قطع غیرعادی را ثابت می‌کند، نه علت شبکه‌ای دقیق را؛ لاگ‌های دو سمت و زمان‌بندی قطع باید مقایسه شوند." };
  }
  if (health.upstream === "disconnected" && d.last_close_code !== null && d.last_close_code !== undefined) {
    return { code: "upstream_closed_socket", title: "اتصال توسط یکی از طرفین بسته شده است",
      certainty: "medium", evidence: [`کد بسته‌شدن: ${d.last_close_code}`, `علت ثبت‌شده: ${d.last_disconnect_cause || "نامشخص"}`, `متن close: ${d.last_close_reason || "خالی"}`],
      recommended_action: "کد و متن close با مستندات سرویس‌دهنده تطبیق داده شود؛ علت نهایی ممکن است فقط در لاگ طرف مقابل باشد." };
  }
  if (health.upstream === "disconnected" && health.reconnect_failures > 0) {
    return { code: "reconnect_failing", title: "تلاش‌های اتصال مجدد ناموفق بوده‌اند",
      certainty: "medium", evidence: [`تعداد شکست‌های متوالی: ${health.reconnect_failures}`, `آخرین خطا: ${health.last_error || "ثبت نشده"}`],
      recommended_action: "جزئیات آخرین خطای اتصال و پاسخ/دسترس‌پذیری میزبان بالادستی بررسی شود." };
  }
  if (health.upstream === "connected" && d.instance_restart_detected === true && tradeAge !== null && tradeAge <= 30_000) {
    return { code: "durable_object_instance_restarted", title: "نمونهٔ Durable Object دوباره ساخته شده است",
      certainty: "high", evidence: [`شناسه نمونه قبلی: ${d.previous_instance_id || "نامشخص"}`, `شناسه نمونه فعلی: ${d.instance_id || "نامشخص"}`, `شماره راه‌اندازی نمونه: ${d.instance_boot_count || "نامشخص"}`, "شناسه نمونه در ذخیره‌سازی پایدار با شناسه فعلی متفاوت است."],
      recommended_action: "راه‌اندازی مجدد نمونه تأیید شده است؛ زمان آن با استقرار Worker و رخدادهای Cloudflare تطبیق داده شود. علت دقیق راه‌اندازی مجدد فقط از این داده قابل تعیین نیست." };
  }
  if (health.upstream === "connected" && d.previous_session_missing_close === true && tradeAge !== null && tradeAge <= 30_000) {
    return { code: "previous_session_lost_without_close_event", title: "نشست قبلی بدون رویداد بسته‌شدن جایگزین شده است",
      certainty: "high", evidence: [`شناسه نشست قبلی: ${d.previous_session_id || "نامشخص"}`, `شناسه نشست فعلی: ${d.last_session_id || "نامشخص"}`, "برای نشست قبلی رویداد close ثبت نشده است.", "راه‌اندازی مجدد نمونه تأیید نشده است."],
      recommended_action: "نشست بدون close جایگزین شده، اما راه‌اندازی مجدد نمونه اثبات نشده است؛ خط زمانی socket و رخدادهای Cloudflare بررسی شود. علت شبکه‌ای از این شواهد به‌تنهایی قابل اثبات نیست." };
  }
  if (health.upstream === "connected" && tradeAge !== null && tradeAge <= 30_000) {
    return { code: "stream_healthy", title: "جریان معامله تازه و فعال است",
      certainty: "high", evidence: [`آخرین معامله ${Math.round(tradeAge / 1000)} ثانیه قبل دریافت شده است.`],
      recommended_action: "جمع‌آوری کندل‌ها ادامه یابد؛ نیازی به راه‌اندازی مجدد نیست." };
  }
  return { ...base, evidence: [`وضعیت اتصال: ${health.upstream}`, `آخرین خطا: ${health.last_error || "ندارد"}`] };
}
