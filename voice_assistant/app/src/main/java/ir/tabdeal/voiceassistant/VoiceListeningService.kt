package ir.tabdeal.voiceassistant

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import java.util.Locale

class VoiceListeningService : Service(), RecognitionListener {
    private var recognizer: SpeechRecognizer? = null
    private var listening = false
    private var restarting = false
    private val handler = Handler(Looper.getMainLooper())

    override fun onCreate() {
        super.onCreate()
        createChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopListening()
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
            return START_NOT_STICKY
        }
        startForeground(NOTIFICATION_ID, buildNotification("در حال آماده‌باش صوتی"))
        startListening()
        return START_STICKY
    }

    private fun startListening() {
        if (listening || restarting) return
        if (!SpeechRecognizer.isRecognitionAvailable(this)) {
            updateNotification("تشخیص گفتار روی این گوشی در دسترس نیست")
            return
        }
        try {
            recognizer = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
                SpeechRecognizer.isOnDeviceRecognitionAvailable(this)) {
                SpeechRecognizer.createOnDeviceSpeechRecognizer(this)
            } else SpeechRecognizer.createSpeechRecognizer(this)
            recognizer?.setRecognitionListener(this)
            listening = true
            beginRecognition()
        } catch (_: Exception) {
            listening = false
            updateNotification("شروع شنود ممکن نشد؛ برنامه را دوباره باز کن")
        }
    }

    private fun beginRecognition() {
        if (!listening) return
        val request = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, "fa-IR")
            putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, false)
            putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 3)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE, true)
        }
        try {
            recognizer?.startListening(request)
            updateNotification("شنود فعال است؛ فرمان فارسی را بگو")
        } catch (_: Exception) { scheduleRestart() }
    }

    override fun onResults(results: Bundle?) {
        val phrase = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull().orEmpty().trim()
        if (phrase.isNotBlank()) handlePhrase(phrase)
        scheduleRestart()
    }

    private fun handlePhrase(phrase: String) {
        val command = phrase.lowercase(Locale.ROOT)
        when {
            command.contains("توقف شنود") || command.contains("شنود رو خاموش") -> {
                stopListening()
                stopForeground(STOP_FOREGROUND_REMOVE)
                stopSelf()
            }
            command.contains("چت جی پی تی") || command.contains("chatgpt") || command.contains("چت‌جی‌پی‌تی") ->
                postCommandNotice("فرمان تشخیص داده شد: بازکردن ChatGPT")
            command.contains("فیوچرز") || command.contains("فیوچر") || command.contains("تحلیلگر") ->
                postCommandNotice("فرمان تشخیص داده شد: بازکردن برنامه فیوچرز")
            else -> updateNotification("شنود فعال است؛ فرمان شناخته‌شده نبود")
        }
    }

    private fun postCommandNotice(message: String) {
        val open = Intent(this, MainActivity::class.java)
        val pending = PendingIntent.getActivity(this, 21, open,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val notification = buildNotification(message).let {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                Notification.Builder(this, CHANNEL_ID)
                    .setSmallIcon(android.R.drawable.ic_btn_speak_now)
                    .setContentTitle("دستیار صوتی")
                    .setContentText(message)
                    .setContentIntent(pending)
                    .setAutoCancel(true)
                    .build()
            } else it
        }
        (getSystemService(NOTIFICATION_SERVICE) as NotificationManager).notify(COMMAND_NOTIFICATION_ID, notification)
    }

    private fun scheduleRestart() {
        if (!listening || restarting) return
        restarting = true
        recognizer?.cancel()
        recognizer?.destroy()
        recognizer = null
        listening = false
        handler.postDelayed({
            restarting = false
            startListening()
        }, 800L)
    }

    private fun stopListening() {
        listening = false
        restarting = false
        handler.removeCallbacksAndMessages(null)
        recognizer?.cancel()
        recognizer?.destroy()
        recognizer = null
    }

    private fun createChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(CHANNEL_ID, "شنود دستیار صوتی", NotificationManager.IMPORTANCE_LOW)
            channel.description = "اعلان دائمی هنگام فعال بودن میکروفون"
            (getSystemService(NOTIFICATION_SERVICE) as NotificationManager).createNotificationChannel(channel)
        }
    }

    private fun buildNotification(message: String): Notification {
        val stop = Intent(this, VoiceListeningService::class.java).setAction(ACTION_STOP)
        val stopPending = PendingIntent.getService(this, 22, stop,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(this, CHANNEL_ID)
                .setSmallIcon(android.R.drawable.ic_btn_speak_now)
                .setContentTitle("دستیار صوتی فعال است")
                .setContentText(message)
                .setOngoing(true)
                .addAction(Notification.Action.Builder(android.R.drawable.ic_media_pause, "توقف شنود", stopPending).build())
                .build()
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(this)
                .setSmallIcon(android.R.drawable.ic_btn_speak_now)
                .setContentTitle("دستیار صوتی فعال است")
                .setContentText(message)
                .setOngoing(true)
                .addAction(android.R.drawable.ic_media_pause, "توقف شنود", stopPending)
                .build()
        }
    }

    private fun updateNotification(message: String) {
        (getSystemService(NOTIFICATION_SERVICE) as NotificationManager).notify(NOTIFICATION_ID, buildNotification(message))
    }

    override fun onReadyForSpeech(params: Bundle?) { updateNotification("میکروفون فعال است؛ فرمان فارسی را بگو") }
    override fun onBeginningOfSpeech() {}
    override fun onRmsChanged(rmsdB: Float) {}
    override fun onBufferReceived(buffer: ByteArray?) {}
    override fun onEndOfSpeech() {}
    override fun onError(error: Int) { scheduleRestart() }
    override fun onPartialResults(partialResults: Bundle?) {}
    override fun onEvent(eventType: Int, params: Bundle?) {}
    override fun onDestroy() { stopListening(); super.onDestroy() }
    override fun onBind(intent: Intent?): IBinder? = null

    companion object {
        const val ACTION_START = "ir.tabdeal.voiceassistant.START_LISTENING"
        const val ACTION_STOP = "ir.tabdeal.voiceassistant.STOP_LISTENING"
        private const val CHANNEL_ID = "voice_assistant_mic"
        private const val NOTIFICATION_ID = 7301
        private const val COMMAND_NOTIFICATION_ID = 7302
    }
}
