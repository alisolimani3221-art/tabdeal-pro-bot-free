plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "ir.tabdeal.voiceassistant"
    compileSdk = 35

    defaultConfig {
        applicationId = "ir.tabdeal.voiceassistant.v2"
        minSdk = 26
        targetSdk = 33
        versionCode = 5
        versionName = "0.1.4"
    }

    // Keep the debug APK installable on Android 8–13 by including
    // both legacy v1 and modern v2 APK signatures.
    signingConfigs.getByName("debug").apply {
        enableV1Signing = true
        enableV2Signing = true
    }
    buildTypes.getByName("debug").signingConfig = signingConfigs.getByName("debug")

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}
