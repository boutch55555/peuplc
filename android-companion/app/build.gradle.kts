// peuplc-companion: a tiny Android app whose only job is to auto-launch Larix
// Broadcaster after every boot. It declares itself as a HOME activity so the
// system delivers the post-boot home intent straight to it; we then forward
// to Larix and finish.
//
// Why HOME instead of a BOOT_COMPLETED receiver:
//   - On Android 10+ background activity starts are heavily restricted, so a
//     BOOT_COMPLETED -> startActivity flow is unreliable.
//   - HOME intents are user-driven by design and exempt from those rules.
//   - Bonus: pressing the Home button anywhere bounces back to Larix, which
//     makes the device feel kiosk-locked.

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.peuplc.companion"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.peuplc.companion"
        minSdk = 28          // Android 9 Pie — our "last 5 years" floor.
        targetSdk = 34
        versionCode = 1
        versionName = "0.1.0"
    }

    buildTypes {
        getByName("release") {
            isMinifyEnabled = false
            // We sign with the debug key by default so `gradle assembleRelease`
            // produces an installable APK out of the box. Replace
            // `signingConfig` for a proper release build.
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }

    // We don't need any of the build-default features for this micro-app.
    buildFeatures {
        buildConfig = false
        viewBinding = false
    }
}

dependencies {
    // The absolute minimum AndroidX dependency to use modern Android APIs.
    implementation("androidx.core:core-ktx:1.13.1")
}
