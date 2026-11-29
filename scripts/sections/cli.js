#!/usr/bin/env node
/**
 * Section-aware build steps, run from package.json scripts.
 *
 *   generate                       Routes and registry for all Sections (dev, postinstall).
 *   prepare-android                generate, then re-prebuild android/ if it was built for
 *                                  other Sections (e.g. after a `build:android`).
 *   build-android [--sections a,b] Release APK, signed with the debug keystore, for
 *                                  internal testing. Defaults to all Sections. Restores the
 *                                  all-Sections routes afterwards; android/ is restored lazily
 *                                  by the next prepare-android.
 */
const { spawnSync } = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');

const {
  ROOT,
  ANDROID_DIR,
  allSectionIds,
  parseSelection,
  generate,
  androidNeedsPrebuild,
  writeAndroidFingerprint,
} = require('./lib');

function readSectionsFlag(args) {
  const i = args.findIndex((a) => a === '--sections' || a.startsWith('--sections='));
  if (i === -1) return undefined;
  const value = args[i].includes('=') ? args[i].split('=')[1] : args[i + 1];
  if (!value || value.startsWith('--')) throw new Error('--sections needs a value, e.g. --sections bus,video');
  return value;
}

function run(cmd, args, options = {}) {
  console.log(`\n> ${cmd} ${args.join(' ')}`);
  const result = spawnSync(cmd, args, { stdio: 'inherit', cwd: ROOT, ...options });
  if (result.status !== 0) {
    throw new Error(`${cmd} ${args.join(' ')} failed (exit ${result.status ?? result.signal}).`);
  }
}

function androidEnv() {
  const env = { ...process.env, EXPO_NO_GIT_STATUS: '1' };
  const defaultSdk = path.join(os.homedir(), 'Library/Android/sdk');
  if (!env.ANDROID_HOME && fs.existsSync(defaultSdk)) env.ANDROID_HOME = defaultSdk;
  return env;
}

/** Re-prebuilds android/ only when its native config differs from the selection's. */
function ensureAndroid(ids) {
  if (!androidNeedsPrebuild(ids)) return;
  console.log(`android/ was generated for other Sections; prebuilding for: ${ids.join(', ')}`);
  run('npx', ['expo', 'prebuild', '--clean', '--platform', 'android', '--no-install'], { env: androidEnv() });
  writeAndroidFingerprint(ids);
}

function buildAndroid(ids) {
  console.log(`Building a release APK with Sections: ${ids.join(', ')}`);
  try {
    generate(ids);
    ensureAndroid(ids);
    run('./gradlew', ['assembleRelease'], { cwd: ANDROID_DIR, env: androidEnv() });
    const built = path.join(ANDROID_DIR, 'app/build/outputs/apk/release/app-release.apk');
    const out = path.join(ROOT, 'dist/android', `everyday-app-${ids.join('-')}.apk`);
    fs.mkdirSync(path.dirname(out), { recursive: true });
    fs.copyFileSync(built, out);
    console.log(`\nAPK (Sections: ${ids.join(', ')}):\n  ${out}`);
  } finally {
    generate(allSectionIds());
  }
}

function main() {
  const [command, ...args] = process.argv.slice(2);
  switch (command) {
    case 'generate':
      generate(allSectionIds());
      break;
    case 'prepare-android':
      generate(allSectionIds());
      ensureAndroid(allSectionIds());
      break;
    case 'build-android': {
      const flag = readSectionsFlag(args);
      buildAndroid(flag === undefined ? allSectionIds() : parseSelection(flag));
      break;
    }
    default:
      throw new Error(`Unknown command "${command}". Use generate, prepare-android or build-android.`);
  }
}

try {
  main();
} catch (error) {
  console.error(`\n${error.message}`);
  process.exit(1);
}
