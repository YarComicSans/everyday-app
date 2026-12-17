# Everyday App: build discovery notes

Written by the prepare-build skill. Procedure: [config.json](config.json). Runner contract: `.agents/skills/prepare-build/REFERENCE.md`.
Discovered 2026-12-09 on branch `feat/verification-skill`. Host: Apple Silicon (arm64) macOS, Xcode 26.4 (17E192), Zulu OpenJDK 17.0.20.1, Node 24.21.0, Python 3.14.7.

## Sources inspected

`AGENTS.md`, `README.md`, `docs/adr/0001-sections-excluded-at-build-time.md`, `package.json` scripts and hooks, `app.json`, `app.config.ts`, `sections.json`, `scripts/sections/{cli,lib}.js`, `android/gradle.properties`, `android/app/build.gradle` (applicationId, signing), Gradle `output-metadata.json`, `ios/.xcode.env`, `ios/Podfile.properties.json`, the Xcode workspace schemes and configurations, and the Pods sync state. The repository has no CI workflows and no `eas.json`.

## Reuse decisions

- **Android: reuse `npm run build:android` unchanged.** This is the project's documented internal-testing build (see the ADR). It generates the Section routes, re-runs `expo prebuild --clean` only when `android/.sections-native.json` differs from the selection, runs `./gradlew assembleRelease`, copies the APK to `dist/android/everyday-app-<sections>.apk`, and restores the all-Sections routes. The release variant is signed with the debug keystore and embeds the Hermes bundle, so it installs on an emulator and needs no Metro. The script defaults `ANDROID_HOME` to `~/Library/Android/sdk`, which the prerequisite mirrors.
- **iOS: compose the existing steps.** The project has no iOS build script. `npm run ios` is `expo run:ios`, which also boots and installs, so it is out of Stage 1 scope. The runner reuses the `preios` step (`node scripts/sections/cli.js generate`) and runs `xcodebuild` on the existing prebuilt `ios/everydayapp.xcworkspace` (scheme `everydayapp`). It uses the Release configuration with the `iphonesimulator` SDK and the generic simulator destination, so the JS bundle is embedded, no Metro is needed and no simulator boots. ADR 0001 says `ios/` is always prebuilt with every Section, which matches the all-Sections generate.
- **No wrappers or new scripts were needed.**

## Choices and reasons

- **Build mode.** Both platforms build Release with an embedded bundle (`runtime.devServerRequired: false`), so Stage 2 can install and launch without starting Metro.
- **Android ABI.** The required ABI is `arm64-v8a`, the emulator ABI on this Apple Silicon host. The APK also contains `armeabi-v7a`, `x86` and `x86_64` (from `reactNativeArchitectures`).
- **iOS architecture.** `ARCHS=arm64` is passed on the command line. Release otherwise builds every simulator architecture (`ONLY_ACTIVE_ARCH=NO`), doubling the build time. arm64 matches this host's simulators. Change it if Intel hosts must be supported.
- **iOS DerivedData** is `ios/build/DerivedData`: inside generated, Git-ignored `ios/`, a deterministic artifact path, and a native cache that persists across runs. It is not the `ios/build/generated` codegen directory.
- **Artifact provenance.** The Android artifact is the `dist/` copy and must hash-equal Gradle's `app-release.apk`; the applicationId is checked against Gradle's `output-metadata.json`. `cli.js` copies the file only after Gradle succeeds. Freshness is not required, because a no-op incremental Gradle build legitimately yields identical bytes. The iOS artifact is checked through `Info.plist` (bundle ID, simulator platform), the Mach-O executable (arm64, `LC_BUILD_VERSION` platform ios-simulator) and `main.jsbundle`.
- **Concurrency is off.** Both builds bundle JS through Metro over the same generated `src/app/(*)` stubs and the same Metro cache, and `build:android` regenerates routes and may re-prebuild. Nobody has shown concurrent runs to be safe.
- **Rediscovery triggers.** `scripts/sections/cli.js` implements the reused workflow, and `sections.json` determines the APK file name. Other watched inputs (manifests, lockfiles, app config, config plugins, generated native build files, Podfile/lock, the Xcode project) trigger revalidation only.

## Prerequisites (checked, never installed)

Shared: node, npm, `node_modules/`. Android: java, and an Android SDK (`ANDROID_HOME` or `~/Library/Android/sdk`). iOS: xcodebuild, an available iOS Simulator SDK, an existing `ios/everydayapp.xcworkspace`, and `ios/Podfile.lock` identical to `ios/Pods/Manifest.lock`. Regenerating `ios/` or running `pod install` changes native setup, so those steps are escalated to the user rather than automated.

## Validation evidence

See the Stage 1 entry in `docs/specs/development-framework.md` for run IDs and measurements.

## Limitations

- The applicationId inside the APK's binary manifest is not decoded. It is verified through Gradle's output metadata plus a hash match with Gradle's output.
- Structural validation does not prove installation or launch (Stage 2).
- The Android SDK, AVD and simulator runtimes outside the project directory were not enumerated; only the SDK root is checked.
- Generated native build files (`android/*.gradle`, Xcode project) are watched, but because they are regenerated, their changes signal revalidation rather than rediscovery.
