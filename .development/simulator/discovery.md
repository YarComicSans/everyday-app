# Everyday App: simulator discovery notes

Written for the prepare-simulator skill. Profiles: [config.json](config.json). Runner contract: `.agents/skills/prepare-simulator/REFERENCE.md`.
Discovered 2026-12-09 on branch `feat/verification-skill`. Host: Apple Silicon (arm64) macOS, Xcode 26.4 (17E192), adb 37.0.1 (Homebrew, on PATH), Android emulator 37.1.11.0 (SDK `~/Library/Android/sdk`), Python 3.14.7.

## Sources inspected

- `AGENTS.md`
- Stage 1 `.development/build/config.json` and `discovery.md`
- build result `sleep-timer-repeat-20261209-160521`: APK ABIs arm64-v8a/armeabi-v7a/x86/x86_64; `.app` arm64 simulator, MinimumOSVersion 16.4; both `devServerRequired: false`
- `emulator -list-avds`, `adb devices`, `xcrun simctl list devices|runtimes --json`

The project has no device-setup scripts, so no setup hooks are configured.

## Device choices

- **Android: AVD `everyday_api36`**, designated by the user and the only AVD. Its `config.ini` says android-36, google_apis, arm64-v8a, pixel_8. It is booted with no extra emulator arguments, so the AVD's own saved state (quickboot) is used and never wiped. The ABI constraint is `arm64-v8a`, the host-native ABI. `minApi` is not set because the APK's minSdk is not decoded from the binary manifest. The installer enforces it, and the installed copy reports minSdk 26.
- **iOS: iPhone 17 Pro, iOS 26.4, UDID `860EAD8D-59F2-415F-B2BD-2A4E4D48E6A1`**, designated by the user, in the default device set. Runtime 23E244 supports arm64, which matches the app and host. The 16.1 runtime is below the app minimum. The 26.0 devices were not chosen.
- **Concurrency is off.** Concurrent cold boots on this host have not been shown to be safe, so platforms run sequentially.

## Validation evidence (run IDs under Git-ignored `.development/runs/`)

| Run | Outcome |
| --- | --- |
| `stage2-implementation-01-check` | `--check` passed both platforms; nothing booted or reserved |
| `stage2-implementation-02-prepare` | Android: emulator cold-started (`emulator-5554`, ready in 18.4 s, API 36, arm64-v8a); install **blocked by an existing app with a different signing key** (see below); reservation released, emulator left running. iOS: cold boot 22.5 s, install 4.8 s, launch 0.4 s, process alive after 5 s, ready (`ses-9ac6c51d…`) |
| `stage2-implementation-03-conflict` | Second iOS prepare blocked with `ownership_conflict` naming `ses-9ac6c51d…` (exit 2) |
| `status` / `release` of `ses-9ac6c51d…` | Present readiness confirmed; released without shutdown |
| `stage2-implementation-04-repeat-ios` (`--update-validation`) | Reused the booted simulator; install and launch passed; baseline written. Reported `preserved: false`: a runner bug, see Limitations |
| `stage2-implementation-05-repeat-android` | Reused the running emulator (`booted`); `install_signature_conflict` (exit 2) |
| `stage2-implementation-06-final` | iOS: compatibility `unchanged`, reused the booted simulator, `dataPreservation.preserved: true`, ready, **left running as `ses-271b4254bba442a49ae087930006dc9a`**. Android: `install_signature_conflict` again |

## Historical Android blocker (resolved)

The AVD already has `com.everydayapp` installed with signer `270b4994`. It was installed 2026-11-09 16:29:11 by `com.android.shell` (versionCode 1, versionName 1.0.0, minSdk 26). Stage 1's release APK is signed with the project debug keystore, a different key, so Android rejects the update with `INSTALL_FAILED_UPDATE_INCOMPATIBLE`. Only an uninstall resolves this, and an uninstall deletes that app's data. That needs user authorization, and the runner never does it. The user manually removed the incompatible app on 2026-12-09; subsequent preparation and repeat succeeded (see follow-up below).

## Limitations

- **iOS readiness.** Readiness rests on the launch PID and launchctl liveness. Foreground state cannot be confirmed through public simctl. The screenshot is raw evidence only.
- **iOS data preservation.** CoreSimulator renames the app's data container on reinstall. The first repeat (`04`) compared paths and wrongly reported `preserved: false`, even though the inode and birthtime were unchanged. The runner now compares filesystem device, inode and birthtime, and run `06` reports `true`. The `04` result is kept unchanged as historical evidence.
- **Android data preservation** uses an unchanged `firstInstallTime`. It was also observed on the real emulator during the repeat below; this is a proxy, not exhaustive data verification.
- **Headless iOS boot.** Simulator.app is not opened.
- **Synthetic-only fault cases.** Interruption, timeouts, recovery, ABI or runtime incompatibility, tampered artifacts and launch failures were demonstrated only with fake tools. Injecting them on real devices would be destructive or would require editing tracked files.


## Follow-up validation (2026-12-09)

- `stage2-android-validated-20261209-225352`: passed, exit 0, 7.586 s; new install, launch, foreground and process checks passed, screenshot captured; Android baseline saved.
- First reservation status passed; released without shutdown.
- `stage2-android-repeat-20261209-225408`: passed, exit 0, 7.786 s; unchanged compatibility, booted emulator reused, data-preservation indicator true, screenshot captured. Ready reservation `ses-eb08e4d45fe143ab94a36a0df061fef3`.
- iOS reservation `ses-271b4254bba442a49ae087930006dc9a` independently checked ready; Simulator.app opened manually at user request. No app restart.
