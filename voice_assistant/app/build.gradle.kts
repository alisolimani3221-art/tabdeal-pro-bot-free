plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "ir.tabdeal.voiceassistant"
    compileSdk = 35

    defaultConfig {
        // Match the org.tabdeal application namespace used by the
        // user-confirmed installable Futures Analyzer APK.
        applicationId = "org.tabdeal.voiceassistant"
        minSdk = 24
        targetSdk = 35
        versionCode = 13
        versionName = "0.1.14-futures-compatible"
    }

    signingConfigs {
        getByName("debug") {
            enableV1Signing = true
            enableV2Signing = true
        }
    }
    buildTypes {
        getByName("debug") {
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}
