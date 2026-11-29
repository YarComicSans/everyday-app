import type { ConfigContext, ExpoConfig } from 'expo/config';

// eslint-disable-next-line @typescript-eslint/no-require-imports
const { activeSelection, nativeConfig } = require('./scripts/sections/lib');

/**
 * app.json holds everything that doesn't depend on Sections. The selected Sections
 * (see scripts/sections) add their config plugins, and the native packages of the
 * excluded ones are left out of autolinking.
 */
export default ({ config }: ConfigContext): ExpoConfig => {
  const { plugins, autolinkingExclude } = nativeConfig(activeSelection());
  return {
    ...config,
    name: config.name ?? 'everyday-app',
    slug: config.slug ?? 'everyday-app',
    plugins: [
      ...(config.plugins ?? []),
      ...plugins,
      ['./plugins/autolinking-exclude', { exclude: autolinkingExclude }],
    ],
  };
};
