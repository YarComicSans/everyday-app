import type { Href, Stack } from 'expo-router';
import type { SymbolViewProps } from 'expo-symbols';
import type { ComponentProps } from 'react';

/**
 * What a Section exposes to the rest of the app at runtime. Everything else in
 * `src/sections/<id>/` is internal to that Section.
 */
export type SectionManifest = {
  /** The Section's Menu tile. `href` is also where a single-Section build opens. */
  tile: {
    title: string;
    subtitle?: string;
    icon: SymbolViewProps['name'];
    href: Href;
    color: string;
  };
  /**
   * Options for this Section's screens in the root Stack, keyed by route name
   * relative to the Section's `routes/` folder (e.g. `bus-timetable/index`).
   */
  screens: Record<string, ComponentProps<typeof Stack.Screen>['options']>;
};

/** A Section included in this build. The id is its folder name under `src/sections/`. */
export type Section = SectionManifest & { id: string };
