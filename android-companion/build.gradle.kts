// Top-level Gradle file. All app-specific config lives in app/build.gradle.kts.
// We pin the plugin versions here so the build is reproducible.

plugins {
    id("com.android.application") version "9.3.1" apply false
    id("org.jetbrains.kotlin.android") version "2.0.21" apply false
}
