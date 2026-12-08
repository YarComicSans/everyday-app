import { useEffect } from 'react';
import { AccessibilityInfo, Text, View } from 'react-native';
import Animated, { FadeIn, FadeOut } from 'react-native-reanimated';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { Spacing } from '@/constants/theme';

import { styles } from './styles';
import type { ToastProps } from './types';

const VISIBLE_MS = 2500;
const FADE_MS = 150;

/**
 * A short message near the bottom of the screen that asks to be hidden after a moment.
 * Render it with a new `key` to show a message again, even the same one.
 */
export function Toast({ message, onHide }: ToastProps) {
  const insets = useSafeAreaInsets();

  useEffect(() => {
    AccessibilityInfo.announceForAccessibility(message);
    const timer = setTimeout(onHide, VISIBLE_MS);
    return () => clearTimeout(timer);
  }, [message, onHide]);

  return (
    <Animated.View
      entering={FadeIn.duration(FADE_MS)}
      exiting={FadeOut.duration(FADE_MS)}
      style={[styles.container, { bottom: insets.bottom + Spacing.four }]}>
      <View style={styles.toast}>
        <Text style={styles.text}>{message}</Text>
      </View>
    </Animated.View>
  );
}
