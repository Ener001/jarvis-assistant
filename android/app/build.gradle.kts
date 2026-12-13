// The Kav phone app: the same call screen as the browser (a WebView on the PC's Kav server), plus what a browser
// can't do: listening for "Hey Kav" with the screen off, real notifications, location in the background, and the
// phone's own speech recognition / voice for offline mode. No libraries: only the Android SDK.
plugins { id("com.android.application") }

android {
    namespace = "app.kav"
    compileSdk = 36
    defaultConfig {
        applicationId = "app.kav"
        minSdk = 26
        targetSdk = 36
        versionCode = 1
        versionName = "1.0"
    }
    buildTypes {
        release { isMinifyEnabled = false; signingConfig = signingConfigs.getByName("debug") }
    }
    lint { checkReleaseBuilds = false }      // lint needs extra downloads; the code is checked by javac
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}
