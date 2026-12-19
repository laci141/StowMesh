import java.io.FileInputStream
import java.util.Properties

plugins {
    id("com.android.application")
    id("kotlin-android")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

// Release signing key — never in git. First found: $STOWMESH_KEY_PROPERTIES, android/key.properties,
// ~/.stowmesh/key.properties (storeFile, storePassword, keyAlias, keyPassword).
val keyFile = listOfNotNull(
    System.getenv("STOWMESH_KEY_PROPERTIES")?.let { file(it) },
    rootProject.file("key.properties"),
    File(System.getProperty("user.home"), ".stowmesh/key.properties"),
).firstOrNull { it.exists() }
val keyProperties = Properties().apply { keyFile?.let { f -> FileInputStream(f).use { load(it) } } }
// A release APK without the production key only on purpose (review v17 B1): STOWMESH_TEST_SIGNING=1 (or
// -PstowmeshTestSigning=1) signs it with the debug key for a test; such an APK never passes tools/app_gate.py.
val testSigning = System.getenv("STOWMESH_TEST_SIGNING") == "1" || project.findProperty("stowmeshTestSigning") == "1"
gradle.taskGraph.whenReady {
    if (keyFile == null && !testSigning && allTasks.any { it.name.contains("Release") }) {
        throw GradleException("Stowmesh: no key.properties - a release APK needs the production key " +
            "(STOWMESH_KEY_PROPERTIES, android/key.properties or ~/.stowmesh/key.properties); " +
            "for a test build set STOWMESH_TEST_SIGNING=1")
    }
}

// Plain http is refused (token and PIN would travel readable). Hosts allowed to use it are named at build time:
// STOWMESH_HTTP_HOSTS="10.0.0.5,wms.local" (or -PstowmeshHttpHosts=...); "*" = any host, for demo/test builds only.
val httpHosts = (System.getenv("STOWMESH_HTTP_HOSTS") ?: project.findProperty("stowmeshHttpHosts")?.toString() ?: "")
    .split(',').map { it.trim() }.filter { it.isNotEmpty() }
val securityRes = layout.buildDirectory.dir("generated/stowmesh-res").get().asFile
File(securityRes, "xml/network_security_config.xml").apply {
    parentFile.mkdirs()
    val anyHost = "*" in httpHosts
    val domains = httpHosts.filter { it != "*" }.joinToString("") {
        "\n        <domain includeSubdomains=\"false\">${it.replace("&", "&amp;").replace("<", "&lt;")}</domain>"
    }
    writeText(buildString {
        append("<?xml version=\"1.0\" encoding=\"utf-8\"?>\n<network-security-config>\n")
        append("    <base-config cleartextTrafficPermitted=\"$anyHost\" />\n")
        if (domains.isNotEmpty()) append("    <domain-config cleartextTrafficPermitted=\"true\">$domains\n    </domain-config>\n")
        append("</network-security-config>\n")
    })
}
if (httpHosts.isNotEmpty()) logger.warn("Stowmesh: plain http allowed for $httpHosts")

// The app compares the server's offer with appVersion in lib/version.dart: if it lags behind pubspec.yaml, the new
// APK offers itself again forever (pilot +14, +27). Such an APK is never built.
val pubspecVersion = rootProject.file("../pubspec.yaml").readLines()
    .first { it.startsWith("version:") }.substringAfter("version:").trim()
val dartVersion = Regex("appVersion = '([^']+)'").find(rootProject.file("../lib/version.dart").readText())?.groupValues?.get(1)
if (dartVersion != pubspecVersion) {
    throw GradleException("Stowmesh: lib/version.dart has appVersion '$dartVersion', pubspec.yaml has '$pubspecVersion' - make them equal")
}

android {
    namespace = "org.stowmesh.stowmesh_scanner"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = flutter.ndkVersion

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = JavaVersion.VERSION_17.toString()
    }

    sourceSets.getByName("main").res.srcDir(securityRes)

    defaultConfig {
        applicationId = "org.stowmesh.scanner"
        // You can update the following values to match your application needs.
        // For more information, see: https://flutter.dev/to/review-gradle-config.
        minSdk = flutter.minSdkVersion
        targetSdk = flutter.targetSdkVersion
        versionCode = flutter.versionCode
        versionName = flutter.versionName
    }

    signingConfigs {
        if (keyFile != null) {
            create("release") {
                storeFile = keyFile.parentFile.resolve(keyProperties.getProperty("storeFile"))
                storePassword = keyProperties.getProperty("storePassword")
                keyAlias = keyProperties.getProperty("keyAlias")
                keyPassword = keyProperties.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            signingConfig = if (keyFile != null) {
                signingConfigs.getByName("release")
            } else {
                if (testSigning) logger.warn("Stowmesh: STOWMESH_TEST_SIGNING - the release APK is signed with the DEBUG key (tests only)")
                signingConfigs.getByName("debug")
            }
        }
    }
}

flutter {
    source = "../.."
}
