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

    // Test APK uses the standard Android debug signing key.
    // This is for clean-install testing only, not for future in-place upgrades.

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}
