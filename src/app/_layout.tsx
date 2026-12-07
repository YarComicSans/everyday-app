import { DarkTheme, DefaultTheme, Stack, ThemeProvider } from 'expo-router';
import * as SplashScreen from 'expo-splash-screen';
import { useColorScheme } from 'react-native';

import { AnimatedSplashOverlay } from '@/components/animated-splash-overlay';
import { sections } from '@/sections/generated/enabled';

SplashScreen.preventAutoHideAsync();

export default function RootLayout() {
  const colorScheme = useColorScheme();
  return (
    <ThemeProvider value={colorScheme === 'dark' ? DarkTheme : DefaultTheme}>
      <AnimatedSplashOverlay />
      <Stack>
        {/* With a single Section, index only redirects into it (see app/index.tsx). */}
        <Stack.Screen name="index" options={{ title: 'Menu', headerShown: sections.length > 1 }} />
        {/* Each Section's routes are generated into the `(<id>)` group (see scripts/sections). */}
        {sections.flatMap((section) =>
          Object.entries(section.screens).map(([name, options]) => (
            <Stack.Screen key={`${section.id}/${name}`} name={`(${section.id})/${name}`} options={options} />
          )),
        )}
      </Stack>
    </ThemeProvider>
  );
}
