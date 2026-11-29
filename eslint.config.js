// https://docs.expo.dev/guides/using-eslint/
const { defineConfig } = require('eslint/config');
const expoConfig = require('eslint-config-expo/flat');

const { allSectionIds, readSection } = require('./scripts/sections/lib');

// Only the youtube service talks to YouTube, so a YouTube breakage is fixed in one place.
const YOUTUBE_SERVICE = ['src/sections/video/services/youtube/**', 'scripts/record-youtube-fixtures.mjs'];
const YOUTUBE_RESTRICTION = {
  paths: [{ name: 'youtubei.js', message: 'Use the youtube service (@/sections/video/services/youtube).' }],
  patterns: [{ group: ['youtubei.js/*'], message: 'Use the youtube service (@/sections/video/services/youtube).' }],
};

// A Section is a deep module: outside code sees only its manifest, through the generated
// registry (@/sections/generated/enabled). Its internals and its section-only packages are
// off limits elsewhere, so an excluded Section can never be pulled into a build.
const sections = allSectionIds().map(readSection);

/** Restrictions on importing the given Sections' internals and packages. */
function sectionRestrictions(others) {
  return {
    paths: others.flatMap((s) =>
      [...s.jsPackages, ...s.nativePackages].map((name) => ({
        name,
        message: `Only the ${s.id} Section may use ${name}.`,
      })),
    ),
    patterns: others.flatMap((s) => [
      {
        group: [`@/sections/${s.id}`, `@/sections/${s.id}/*`],
        message: `The ${s.id} Section is internal to itself; shared code uses @/sections/generated/enabled.`,
      },
      ...[...s.jsPackages, ...s.nativePackages].map((name) => ({
        group: [`${name}/*`],
        message: `Only the ${s.id} Section may use ${name}.`,
      })),
    ]),
  };
}

const merge = (...restrictions) => ({
  paths: restrictions.flatMap((r) => r.paths),
  patterns: restrictions.flatMap((r) => r.patterns),
});

const rule = (restriction) => ({ 'no-restricted-imports': ['error', restriction] });

module.exports = defineConfig([
  expoConfig,
  {
    // Generated from sections.json by scripts/sections.
    ignores: ['dist/*', 'src/sections/generated/**', ...sections.map((s) => `src/app/\\(${s.id}\\)/**`)],
  },
  {
    // Config plugins run in Node at prebuild time.
    files: ['plugins/**/*.js', 'src/sections/*/plugins/**/*.js'],
    languageOptions: { globals: { __dirname: 'readonly', require: 'readonly', module: 'writable' } },
  },
  {
    files: ['src/**'],
    ignores: ['src/sections/**'],
    rules: rule(sectionRestrictions(sections)),
  },
  ...sections.map((section) => ({
    files: [`src/sections/${section.id}/**`],
    ignores: section.id === 'video' ? YOUTUBE_SERVICE : [],
    rules: rule(
      merge(
        sectionRestrictions(sections.filter((s) => s !== section)),
        section.id === 'video' ? YOUTUBE_RESTRICTION : { paths: [], patterns: [] },
      ),
    ),
  })),
  {
    files: YOUTUBE_SERVICE.filter((f) => f.startsWith('src/')),
    rules: rule(sectionRestrictions(sections.filter((s) => s.id !== 'video'))),
  },
]);
