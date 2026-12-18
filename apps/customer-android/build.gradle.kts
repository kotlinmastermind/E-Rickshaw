import java.util.Properties

val localProps = Properties().apply {
    val f = rootProject.file("local.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}
fun resolveAndValidateMapboxPublicToken(): String {
    val gradlePropToken = providers.gradleProperty("MAPBOX_PUBLIC_TOKEN").orNull?.trim()?.takeIf { it.isNotEmpty() }
    val envToken = System.getenv("MAPBOX_PUBLIC_TOKEN")?.trim()?.takeIf { it.isNotEmpty() }
    val localPropToken = localProps.getProperty("MAPBOX_PUBLIC_TOKEN")?.trim()?.takeIf { it.isNotEmpty() }
    val resolved = gradlePropToken ?: envToken ?: localPropToken ?: ""
    val lower = resolved.lowercase()
    val placeholders = listOf("placeholder", "changeme", "your_token", "your-token", "your_mapbox", "<mapbox", "example")
    if (resolved.startsWith("sk.", ignoreCase = true)) {
        throw GradleException(
            "SECURITY ERROR: Mapbox secret tokens (sk.) must never be embedded into the Android APK. Configure a public pk. token."
        )
    }
    if (resolved.isBlank()) {
        throw GradleException(
            "CONFIGURATION ERROR: MAPBOX_PUBLIC_TOKEN is blank or missing. Set a valid Mapbox public (pk.) token in MAPBOX_PUBLIC_TOKEN environment variable or local.properties."
        )
    }
    if (placeholders.any { lower.contains(it) } || !resolved.startsWith("pk.") || resolved.length < 20 || resolved.any { it.isWhitespace() }) {
        throw GradleException(
            "CONFIGURATION ERROR: MAPBOX_PUBLIC_TOKEN must be a valid non-placeholder Mapbox public (pk.) token."
        )
    }
    return resolved
}
val mapboxPublicToken: String = resolveAndValidateMapboxPublicToken()
val escapedMapboxPublicToken: String = mapboxPublicToken
    .replace("\\", "\\\\")
    .replace("\"", "\\\"")

fun resolveDevApiBaseUrl(): String {
    val defaultUrl = "https://e-rickshaw-qa-api-5gdv.onrender.com/"
    val gradlePropUrl = providers.gradleProperty("DEV_API_BASE_URL").orNull?.trim()?.takeIf { it.isNotEmpty() }
    val envUrl = System.getenv("DEV_API_BASE_URL")?.trim()?.takeIf { it.isNotEmpty() }
    val localPropUrl = localProps.getProperty("DEV_API_BASE_URL")?.trim()?.takeIf { it.isNotEmpty() }
    val raw = gradlePropUrl ?: envUrl ?: localPropUrl ?: defaultUrl
    if (!raw.startsWith("https://") && !raw.startsWith("http://")) {
        throw GradleException("CONFIGURATION ERROR: DEV_API_BASE_URL must start with http:// or https:// (got '$raw').")
    }
    return if (raw.endsWith("/")) raw else "$raw/"
}
val escapedDevApiBaseUrl: String = resolveDevApiBaseUrl()
    .replace("\\", "\\\\")
    .replace("\"", "\\\"")

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.android)
    
}

android {
    namespace = "com.vaisentra.mobility.rider"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.vaisentra.mobility.rider"
        minSdk = 24
        targetSdk = 34
        versionCode = 1
        versionName = "1.0.0"
        resValue("string", "mapbox_access_token", mapboxPublicToken)
        buildConfigField("String", "MAPBOX_PUBLIC_TOKEN", "\"$escapedMapboxPublicToken\"")

        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
        vectorDrawables {
            useSupportLibrary = true
        }
    }

    signingConfigs {
        create("release") {
            val storeFilePath = (localProps.getProperty("RELEASE_STORE_FILE") ?: System.getenv("RELEASE_STORE_FILE") ?: "").trim()
            val storePass = (localProps.getProperty("RELEASE_STORE_PASSWORD") ?: System.getenv("RELEASE_STORE_PASSWORD") ?: "").trim()
            val alias = (localProps.getProperty("RELEASE_KEY_ALIAS") ?: System.getenv("RELEASE_KEY_ALIAS") ?: "").trim()
            val keyPass = (localProps.getProperty("RELEASE_KEY_PASSWORD") ?: System.getenv("RELEASE_KEY_PASSWORD") ?: "").trim()
            if (storeFilePath.isNotEmpty() && storePass.isNotEmpty() && alias.isNotEmpty() && keyPass.isNotEmpty()) {
                storeFile = rootProject.file(storeFilePath)
                storePassword = storePass
                keyAlias = alias
                keyPassword = keyPass
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            val relConfig = signingConfigs.getByName("release")
            if (relConfig.storeFile != null) {
                signingConfig = relConfig
            }
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }

    flavorDimensions += "env"
    productFlavors {
        create("dev") {
            dimension = "env"
            applicationIdSuffix = ".dev"
            versionNameSuffix = "-dev"
            buildConfigField("String", "API_BASE_URL", "\"$escapedDevApiBaseUrl\"")
        }
        create("staging") {
            dimension = "env"
            applicationIdSuffix = ".staging"
            versionNameSuffix = "-staging"
            buildConfigField("String", "API_BASE_URL", "\"https://e-rickshaw-qa-api-5gdv.onrender.com/\"")
        }
        create("prod") {
            dimension = "env"
            buildConfigField("String", "API_BASE_URL", "\"https://api.vaisentratechnologies.in/\"")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    composeOptions {
        kotlinCompilerExtensionVersion = "1.5.8"
    }

    packaging {
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
    }
}

// Razorpay Checkout 1.6.40 publishes standard-core with the dynamic Maven version
// "LATEST"/"latest.integration". Resolve either spelling to a fixed version so CI
// and production builds do not need mutable Maven metadata for every dependency resolution.
configurations.configureEach {
    resolutionStrategy.eachDependency {
        if (requested.group == "com.razorpay" &&
            requested.name == "standard-core" &&
            requested.version.equals("LATEST", ignoreCase = true) ||
            (requested.group == "com.razorpay" &&
                requested.name == "standard-core" &&
                requested.version.equals("latest.integration", ignoreCase = true))
        ) {
            useVersion("1.7.22")
            because("Pin Razorpay's dynamic transitive dependency for reproducible builds")
        }
    }
}

dependencies {
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.startup)
    implementation(libs.androidx.lifecycle.runtime.ktx)
    implementation(libs.androidx.activity.compose)
    implementation(libs.androidx.navigation.compose)

    val composeBom = platform(libs.androidx.compose.bom)
    implementation(composeBom)
    implementation(libs.androidx.compose.ui)
    implementation(libs.androidx.compose.ui.graphics)
    implementation(libs.androidx.compose.ui.tooling.preview)
    implementation(libs.androidx.compose.material3)
    implementation(libs.androidx.compose.material.icons.extended)
    implementation(libs.androidx.compose.foundation)
    implementation(libs.androidx.compose.runtime)
    implementation(libs.razorpay.checkout)
    implementation(libs.retrofit)
    implementation(libs.converter.gson)
    implementation(libs.gson)
    implementation(libs.okhttp)
    implementation(libs.logging.interceptor)
    implementation(libs.kotlinx.coroutines.android)
    implementation(libs.kotlinx.coroutines.core)
    implementation(libs.androidx.biometric)
    implementation(libs.androidx.fragment.ktx)
    implementation(libs.play.services.auth.api.phone)
    implementation(platform(libs.firebase.bom))
    implementation(libs.firebase.messaging.ktx)
    implementation(libs.mapbox.maps)
    implementation(libs.mapbox.compose)
    testImplementation(libs.junit)
    androidTestImplementation(libs.androidx.junit)
    androidTestImplementation(libs.androidx.espresso.core)
    androidTestImplementation(composeBom)
    androidTestImplementation(libs.androidx.compose.ui.test.junit4)
    debugImplementation(libs.androidx.compose.ui.tooling)
    debugImplementation(libs.androidx.compose.ui.test.manifest)
}

if (file("google-services.json").exists()) {
    apply(plugin = "com.google.gms.google-services")
} else if (gradle.startParameter.taskNames.any { it.contains("Release", ignoreCase = true) }) {
    throw GradleException("Missing google-services.json for release build. Firebase FCM will not function.")
}
