plugins {
    id("com.android.application")
}

android {
    namespace = "io.github.infamousrusty.cookiejar.phone.app"
    compileSdk = 36

    defaultConfig {
        applicationId = "io.github.infamousrusty.cookiejar.phone"
        minSdk = 29
        // With 37 the app has to ask for access to the local network, see README.md.
        targetSdk = 36
        versionCode = 1
        versionName = "0.1.0"
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }

    // As source and not as a library, so that Android's lint finds what an older Android lacks.
    sourceSets["main"].kotlin.directories.add("../core/src/main/kotlin")

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"))
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    lint {
        warningsAsErrors = true
        abortOnError = true
        // Newer versions are Dependabot's to report, not a reason for a build to fail.
        disable += setOf("AndroidGradlePluginVersion", "GradleDependency", "NewerVersionAvailable", "OldTargetApi")
    }

    testOptions {
        unitTests.isIncludeAndroidResources = true
        unitTests.all { test ->
            test.systemProperty("contract", rootDir.resolve("../tests/fixtures/phone_findings.v1.json").path)
            for (name in listOf("receiver.address", "receiver.token", "receiver.ca")) {
                providers.systemProperty(name).orNull?.let { test.systemProperty(name, it) }
            }
        }
    }

    dependenciesInfo {
        includeInApk = false
    }
}

dependencies {
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.robolectric:robolectric:4.18.1")
    androidTestImplementation("androidx.test:runner:1.7.0")
    androidTestImplementation("androidx.test.ext:junit:1.3.0")
}
