package ir.tabdeal.voiceassistant

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.speech.RecognizerIntent
import android.speech.tts.TextToSpeech
import android.view.Gravity
import android.view.ViewGroup
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import java.util.Locale

class MainActivity : Activity(), TextToSpeech.OnInitListener {
    private var tts: TextToSpeech? = null
    private lateinit var status: TextView
    private lateinit var commandInput: EditText

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        tts = TextToSpeech(this, this)

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(28, 36, 28, 28)
            layoutDirection = LinearLayout.LayoutDirection.RTL
            gravity = Gravity.TOP
        }
        val title = TextView(this).apply {
            text = "دستیار صوتی"
            textSize = 26f
            gravity = Gravity.CENTER
        }
        status = TextView(this).apply {
            text = "آماده‌ام. فرمان را تایپ کن یا با دکمه میکروفون بگو."
            textSize = 17f
            setPadding(0, 24, 0, 20)
        }
        commandInput = EditText(this).apply {
            hint = "مثلاً: فیوچرز رو باز کن"
            textSize = 18f
            singleLine = true
        }
        val run = Button(this).apply {
            text = "اجرای فرمان"
            setOnClickListener { handleCommand(commandInput.text.toString()) }
        }
        val speak = Button(this).apply {
            text = "گفتن فرمان با میکروفون"
            setOnClickListener { startSpeechInput() }
        }
        val chatgpt = Button(this).apply {
            text = "باز کردن ChatGPT"
            setOnClickListener { openChatGPT() }
        }
        root.addView(title, matchWrap())
        root.addView(status, matchWrap())
        root.addView(commandInput, matchWrap())
        root.addView(run, matchWrap())
        root.addView(speak, matchWrap())
        root.addView(chatgpt, matchWrap())
        val scroll = ScrollView(this).apply { addView(root) }
        setContentView(scroll)
    }

    private fun matchWrap() = LinearLayout.LayoutParams(
        ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
    ).apply { bottomMargin = 12 }

    override fun onInit(result: Int) {
        if (result == TextToSpeech.SUCCESS) {
            val languageResult = tts?.setLanguage(Locale("fa", "IR"))
            if (languageResult == TextToSpeech.LANG_MISSING_DATA ||
                languageResult == TextToSpeech.LANG_NOT_SUPPORTED) {
                status.text = "موتور گفتار فارسی روی گوشی نصب نیست؛ متن فرمان‌ها همچنان کار می‌کند."
            }
        }
    }

    private fun startSpeechInput() {
        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, "fa-IR")
            putExtra(RecognizerIntent.EXTRA_PROMPT, "فرمانت را بگو")
        }
        try {
            @Suppress("DEPRECATION")
            startActivityForResult(intent, REQUEST_SPEECH)
        } catch (_: Exception) {
            show("تشخیص گفتار فارسی در حال حاضر در دسترس نیست.")
        }
    }

    @Deprecated("Handled for compatibility with Android speech recognition activity")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == REQUEST_SPEECH && resultCode == RESULT_OK) {
            val spoken = data?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)?.firstOrNull().orEmpty()
            commandInput.setText(spoken)
            handleCommand(spoken)
        }
    }

    private fun handleCommand(raw: String) {
        val command = raw.trim().lowercase(Locale.ROOT)
        when {
            command.isBlank() -> show("اول یک فرمان وارد کن.")
            listOf("چت جی پی تی", "chatgpt", "چت‌جی‌پی‌تی").any { command.contains(it) } ->
                openChatGPT()
            listOf("فیوچرز", "فیوچر", "تحلیلگر", "تبدیل").any { command.contains(it) } ->
                openInstalledApp(listOf("tabdeal", "تبدیل", "futures", "فیوچرز"))
            command.contains("توقف") || command.contains("خاموش") ->
                show("در این نسخه فقط ورودی فرمان در زمان باز بودن برنامه فعال است.")
            else -> show("این فرمان هنوز تعریف نشده است. فعلاً «فیوچرز رو باز کن» یا «ChatGPT رو باز کن» را امتحان کن.")
        }
    }

    private fun openChatGPT() {
        val launch = packageManager.getLaunchIntentForPackage("com.openai.chatgpt")
        if (launch != null) {
            startActivity(launch)
            show("ChatGPT باز شد.")
        } else {
            show("برنامه ChatGPT پیدا نشد. ابتدا نسخه رسمی آن را نصب کن.")
        }
    }

    private fun openInstalledApp(keywords: List<String>) {
        val launcher = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val candidates = packageManager.queryIntentActivities(launcher, 0)
        val match = candidates.firstOrNull { info ->
            val label = info.loadLabel(packageManager).toString().lowercase(Locale.ROOT)
            keywords.any { label.contains(it) }
        }
        if (match == null) {
            show("برنامه تابل‌دیل روی گوشی پیدا نشد. نام برنامه را از فهرست برنامه‌ها بررسی کن.")
            return
        }
        val intent = packageManager.getLaunchIntentForPackage(match.activityInfo.packageName)
        if (intent != null) {
            startActivity(intent)
            show("برنامه موردنظر باز شد.")
        } else show("باز کردن برنامه ممکن نشد.")
    }

    private fun show(message: String) {
        status.text = message
        tts?.speak(message, TextToSpeech.QUEUE_FLUSH, null, "assistant-status")
    }

    override fun onDestroy() {
        tts?.stop()
        tts?.shutdown()
        tts = null
        super.onDestroy()
    }

    companion object { private const val REQUEST_SPEECH = 4102 }
}
