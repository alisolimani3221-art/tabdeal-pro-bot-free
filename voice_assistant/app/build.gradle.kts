plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "ir.tabdeal.voiceassistant"
    compileSdk = 35

    defaultConfig {
        applicationId = "ir.tabdeal.installprobe"
        minSdk = 23
        targetSdk = 28
        versionCode = 1
        versionName = "install-probe-1"
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}
