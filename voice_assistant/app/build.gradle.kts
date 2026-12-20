plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "ir.tabdeal.voiceassistant"
    compileSdk = 35

    defaultConfig {
        applicationId = "ir.tabdeal.voiceassistant.installcheck"
        minSdk = 26
        targetSdk = 33
        versionCode = 12
        versionName = "0.1.13-v1v2-clean-manifest"
    }

    // Explicitly enable both legacy v1 and modern v2 APK signatures
    // to test compatibility with Samsung's Android package installer.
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
