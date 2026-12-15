pluginManagement {
    repositories {
        google()
        // Public mirror fallback for Maven Central; avoids CI failures when Central rate-limits runners.
        maven {
            name = "GoogleMavenCentralMirror"
            url = java.net.URI("https://maven-central.storage-download.googleapis.com/maven2")
        }
        mavenCentral()
        gradlePluginPortal()
    }
}
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        // Public mirror fallback for Maven Central; avoids CI failures when Central rate-limits runners.
        maven {
            name = "GoogleMavenCentralMirror"
            url = java.net.URI("https://maven-central.storage-download.googleapis.com/maven2")
        }
        mavenCentral()
        maven {
            url = java.net.URI("https://api.mapbox.com/downloads/v2/releases/maven")
            authentication {
                create<BasicAuthentication>("basic")
            }
            credentials {
                username = "mapbox"
                password = providers.environmentVariable("MAPBOX_DOWNLOADS_TOKEN")
                           .orElse(providers.gradleProperty("MAPBOX_DOWNLOADS_TOKEN"))
                           .getOrElse("")
            }
        }
    }
}

rootProject.name = "androidAi"
include(":apps:customer-android")
include(":apps:driver-android")
