import { ScrollView } from 'react-native';

import { ThemedView } from '@/base/themed-view';
import { sections } from '@/sections/generated/enabled';

import { MenuTile } from './components/menu-tile';
import { styles } from './styles';

export default function MenuScreen() {
  return (
    <ThemedView style={styles.container}>
      <ScrollView contentContainerStyle={styles.grid} contentInsetAdjustmentBehavior="automatic">
        {sections.map((section) => (
          <MenuTile key={section.id} {...section.tile} />
        ))}
      </ScrollView>
    </ThemedView>
  );
}
