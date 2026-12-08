import { useState } from 'react';
import { Modal, Pressable, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { ThemedText } from '@/base/themed-text';
import { ThemedView } from '@/base/themed-view';
import { Spacing } from '@/constants/theme';
import { useNow } from '@/hooks/use-now';
import { useTheme } from '@/hooks/use-theme';

import { remainingLabel, SLEEP_TIMER_OPTIONS } from '../../sleep-timer';
import { styles } from './styles';
import type { SleepTimerMenuProps } from './types';

type Page = 'closed' | 'menu' | 'options';

const OPTIONS: { minutes: number | null; label: string }[] = [
  { minutes: null, label: 'Off' },
  ...SLEEP_TIMER_OPTIONS,
];

/**
 * The ⋮ button in the player's top-right corner and the bottom sheet it opens:
 * a "Sleep timer" row showing its state, which switches the sheet to the options.
 */
export function SleepTimerMenu({ value, onPick }: SleepTimerMenuProps) {
  const [page, setPage] = useState<Page>('closed');
  const insets = useSafeAreaInsets();
  const close = () => setPage('closed');

  return (
    <>
      <Pressable
        onPress={() => setPage('menu')}
        accessibilityRole="button"
        accessibilityLabel="More options"
        hitSlop={8}
        style={({ pressed }) => [styles.button, pressed && styles.pressed]}>
        <Text style={styles.buttonText}>⋮</Text>
      </Pressable>
      <Modal
        visible={page !== 'closed'}
        transparent
        animationType="slide"
        statusBarTranslucent
        navigationBarTranslucent
        onRequestClose={close}>
        <Pressable style={styles.backdrop} onPress={close} accessibilityLabel="Close">
          {/* A plain Pressable so taps inside the sheet do not reach the backdrop. */}
          <Pressable accessible={false}>
            <ThemedView style={[styles.sheet, { paddingBottom: insets.bottom + Spacing.two }]}>
              {page === 'options' ? (
                <Options
                  value={value}
                  onPick={(minutes) => {
                    close();
                    onPick(minutes);
                  }}
                />
              ) : (
                <SleepTimerRow value={value} onPress={() => setPage('options')} />
              )}
            </ThemedView>
          </Pressable>
        </Pressable>
      </Modal>
    </>
  );
}

/** "Sleep timer   Off ›" / "Sleep timer   12 min left ›". Only mounted while the sheet shows it, so the countdown ticks only then. */
function SleepTimerRow({ value, onPress }: { value: SleepTimerMenuProps['value']; onPress: () => void }) {
  const now = useNow(1000).getTime();
  const state = value ? remainingLabel(value.deadline, now) : 'Off';
  return (
    <Pressable
      onPress={onPress}
      accessibilityRole="button"
      accessibilityLabel={`Sleep timer, ${state}`}
      style={({ pressed }) => [styles.row, pressed && styles.pressed]}>
      <ThemedText style={styles.rowLabel}>Sleep timer</ThemedText>
      <ThemedText themeColor="textSecondary">{state}</ThemedText>
      <ThemedText themeColor="textSecondary">›</ThemedText>
    </Pressable>
  );
}

function Options({ value, onPick }: SleepTimerMenuProps) {
  const theme = useTheme();
  const current = value?.minutes ?? null;
  return (
    <View accessibilityRole="radiogroup">
      {OPTIONS.map(({ minutes, label }) => {
        const selected = minutes === current;
        return (
          <Pressable
            key={label}
            onPress={() => onPick(minutes)}
            accessibilityRole="radio"
            accessibilityState={{ selected }}
            style={({ pressed }) => [styles.row, pressed && { backgroundColor: theme.backgroundSelected }]}>
            <ThemedText style={styles.check}>{selected ? '✓' : ''}</ThemedText>
            <ThemedText style={styles.rowLabel}>{label}</ThemedText>
          </Pressable>
        );
      })}
    </View>
  );
}
