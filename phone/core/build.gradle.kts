import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    kotlin("jvm")
}

// What Android's own tools can read, whichever JDK builds it.
kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
        allWarningsAsErrors.set(true)
    }
}
java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

dependencies {
    testImplementation(kotlin("test"))
    testImplementation("org.json:json:20240303")
}

tasks.test {
    useJUnitPlatform()
    // The contract that both ends are tested against.
    systemProperty("contract", rootDir.resolve("../tests/fixtures/phone_findings.v1.json").path)
    // Set by the test against a real receiver, and absent otherwise.
    for (name in listOf("address", "token", "ca", "own", "own_address", "leaf").map { "receiver.$it" }) {
        providers.systemProperty(name).orNull?.let { systemProperty(name, it) }
    }
}
