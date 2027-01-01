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

    // Lint 不作为发布门: 目标机型是 4.1/4.4, 兼容性以模拟器/真机实测为准
    lint {
        checkReleaseBuilds = false
        abortOnError = false
    }

    // 正式签名配置: 从仓库根目录 keystore.properties 读取(该文件不入库, 见同目录 template)
    signingConfigs {
        create("retro41") {
            val kp = rootProject.file("keystore.properties")
            if (kp.exists()) {
                val m = HashMap<String, String>()
                kp.forEachLine { line ->
                    val i = line.indexOf('=')
                    if (i > 0 && !line.trimStart().startsWith("#")) {
                        m[line.substring(0, i).trim()] = line.substring(i + 1).trim()
                    }
                }
                storeFile = rootProject.file(m["storeFile"] ?: "")
                storePassword = m["storePassword"]
                keyAlias = m["keyAlias"]
                keyPassword = m["keyPassword"]
            }
        }
    }

    buildTypes {
        getByName("debug") {
            isMinifyEnabled = false
        }
        getByName("release") {
            isMinifyEnabled = false          // 认知架构类项目, 不做混淆(便于排查/对齐)
            signingConfig = signingConfigs.findByName("retro41")
        }
    }
}
