import { Redirect } from 'expo-router';

import { sections } from '@/sections/generated/enabled';
import MenuScreen from '@/screens/menu';

/** The Menu, or, when the build has a single Section, that Section directly. */
export default function Index() {
  if (sections.length === 1) return <Redirect href={sections[0].tile.href} />;
  return <MenuScreen />;
}
