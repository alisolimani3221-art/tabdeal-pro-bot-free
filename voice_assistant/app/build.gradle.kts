plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "ir.tabdeal.voiceassistant"
    compileSdk = 35

    defaultConfig {
        // Keep this applicationId unchanged for in-place upgrades.
        applicationId = "ir.tabdeal.voiceassistant.test"
        minSdk = 26
        targetSdk = 33
        versionCode = 7
        versionName = "0.1.6-test"
    }

    // Every distributed build must use the same owner-managed keystore.
    // CI supplies these values from GitHub Actions Secrets; never generate a
    // fresh debug keystore on each runner, because Android rejects upgrades
    // signed by a different certificate.
    signingConfigs.create("stable") {
        storeFile = file(
            System.getenv("ANDROID_KEYSTORE_PATH")
                ?: error("ANDROID_KEYSTORE_PATH is required for a stable installable APK")
        )
        storePassword = System.getenv("ANDROID_KEYSTORE_PASSWORD")
            ?: error("ANDROID_KEYSTORE_PASSWORD is required")
        keyAlias = System.getenv("ANDROID_KEY_ALIAS")
            ?: error("ANDROID_KEY_ALIAS is required")
        keyPassword = System.getenv("ANDROID_KEY_PASSWORD")
            ?: error("ANDROID_KEY_PASSWORD is required")
        enableV1Signing = true
        enableV2Signing = true
    }
    buildTypes.getByName("debug").signingConfig = signingConfigs.getByName("stable")

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}
