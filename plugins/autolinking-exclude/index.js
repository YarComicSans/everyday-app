/**
 * Expo config plugin: leave the native packages of excluded Sections out of the Android build.
 *
 * Autolinking normally reads `expo.autolinking.exclude` from package.json, but that file is
 * tracked and the exclude list depends on the build. The Gradle settings plugin of
 * expo-modules-autolinking 58 also accepts `expoAutolinking.exclude` (passed to its
 * `resolve --exclude`), so this sets it in the generated android/settings.gradle instead.
 */
const { withSettingsGradle } = require('expo/config-plugins');

const MARKER = '// sections: autolinking exclude';
const ANCHOR = 'expoAutolinking.useExpoModules()';

module.exports = function withAutolinkingExclude(config, { exclude = [] } = {}) {
  if (exclude.length === 0) return config;
  return withSettingsGradle(config, (cfg) => {
    const contents = cfg.modResults.contents;
    if (contents.includes(MARKER)) return cfg;
    if (!contents.includes(ANCHOR)) {
      throw new Error(`autolinking-exclude: "${ANCHOR}" not found in settings.gradle.`);
    }
    const list = exclude.map((name) => `'${name}'`).join(', ');
    cfg.modResults.contents = contents.replace(
      ANCHOR,
      `${MARKER}\nexpoAutolinking.exclude = [${list}]\n${ANCHOR}`,
    );
    return cfg;
  });
};
