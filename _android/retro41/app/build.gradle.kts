plugins {
    id("com.android.application")
}

android {
    namespace = "com.windoworld.retro41"
    compileSdk = 27

    defaultConfig {
        applicationId = "com.windoworld.retro41"
        minSdk = 16          // Android 4.1 —— 本 PoC 的目标底线
        targetSdk = 22       // 旧行为时代, 避开动态权限与后台限制变化
        versionCode = 2
        versionName = "0.2-dnsfix"
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_1_8
        targetCompatibility = JavaVersion.VERSION_1_8
    }

    buildTypes {
        getByName("debug") {
            isMinifyEnabled = false
        }
    }
}
