import { router, useLocalSearchParams } from 'expo-router';
import { useHeaderHeight } from 'expo-router/react-navigation';
import { VideoView } from 'expo-video';
import { useCallback, useState } from 'react';
import { ActivityIndicator, FlatList, Linking, Platform, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

import { ThemedText } from '@/base/themed-text';
import { ThemedView } from '@/base/themed-view';
import { Toast } from '@/components/toast';
import { PlaybackFailureView } from '@/sections/video/components/playback-failure-view';
import { VideoRow } from '@/sections/video/components/video-row';
import { metaLine } from '@/sections/video/components/video-row/helpers';
import type { VideoSummary } from '@/sections/video/services/youtube';

import { QualityControl } from './components/quality-control';
import { SleepTimerMenu } from './components/sleep-timer-menu';
import { UpNextOverlay } from './components/up-next-overlay';
import { infoLine, parseStartAt, youtubeWatchUrl } from './helpers';
import { toastFor } from './sleep-timer';
import { styles } from './styles';
import { useWatchSession } from './use-watch-session';

export default function WatchScreen() {
  const { id = '', t } = useLocalSearchParams<{ id?: string; t?: string }>();
  const {
    player,
    status,
    video,
    related,
    upNext,
    qualityMode,
    setQualityMode,
    sleepTimer,
    setSleepTimer,
    retry,
  } = useWatchSession(id, parseStartAt(t));
  const insets = useSafeAreaInsets();
  const headerHeight = useHeaderHeight();
  /** The toast showing; `key` changes on every pick so even the same message shows again. */
  const [toast, setToast] = useState<{ key: number; message: string } | null>(null);

  const pickSleepTimer = useCallback(
    (minutes: number | null) => {
      setSleepTimer(minutes);
      setToast((previous) => ({ key: (previous?.key ?? 0) + 1, message: toastFor(minutes) }));
    },
    [setSleepTimer],
  );
  const hideToast = useCallback(() => setToast(null), []);

  // Replace, so Back always returns to Search. Pause first so audio never overlaps the next page.
  const open = useCallback(
    (next: VideoSummary) => {
      player.pause();
      router.replace({ pathname: '/video/watch', params: { id: next.id } });
    },
    [player],
  );

  const replay = useCallback(() => {
    // eslint-disable-next-line react-hooks/immutability -- seeking the expo-video player is a mutation by design
    player.currentTime = 0;
    player.play();
  }, [player]);

  const openInYouTube = useCallback(() => {
    Linking.openURL(youtubeWatchUrl(id)).catch(() => {});
  }, [id]);

  const back = useCallback(() => {
    if (router.canGoBack()) router.back();
    else router.replace('/video');
  }, []);

  if (status.state === 'error') {
    return (
      <ThemedView style={styles.container}>
        <PlaybackFailureView
          kind={status.error.kind}
          code={status.error.code}
          onRetry={retry}
          onOpenInYouTube={openInYouTube}
          onBack={back}
        />
      </ThemedView>
    );
  }

  return (
    <ThemedView style={styles.container}>
      {/* iOS: the screen extends under the translucent header; on Android the header is opaque. */}
      <View style={[styles.player, Platform.OS === 'ios' && { marginTop: headerHeight }]}>
        {status.state === 'loading' ? (
          <ActivityIndicator color="#ffffff" style={styles.loading} />
        ) : (
          <VideoView player={player} style={styles.video} nativeControls />
        )}
        {status.state === 'ended' && upNext && (
          <UpNextOverlay
            thumbnailUrl={upNext.thumbnailUrl}
            title={upNext.title}
            onPlay={() => open(upNext)}
            onReplay={replay}
          />
        )}
        {status.state !== 'loading' && <SleepTimerMenu value={sleepTimer} onPick={pickSleepTimer} />}
      </View>

      <FlatList
        data={related}
        keyExtractor={(item) => item.id}
        contentContainerStyle={{ paddingBottom: insets.bottom }}
        ListHeaderComponent={
          video ? (
            <View style={styles.info}>
              <ThemedText type="subtitle" style={styles.title} numberOfLines={2}>
                {video.title}
              </ThemedText>
              <ThemedText type="small" themeColor="textSecondary" numberOfLines={1}>
                {infoLine(video)}
              </ThemedText>
              <QualityControl value={qualityMode} onChange={setQualityMode} />
              {related.length > 0 && (
                <ThemedText type="smallBold" style={styles.relatedHeader}>
                  Related
                </ThemedText>
              )}
            </View>
          ) : undefined
        }
        renderItem={({ item }) => (
          <VideoRow
            thumbnailUrl={item.thumbnailUrl}
            title={item.title}
            channel={item.channel}
            durationSeconds={item.durationSeconds}
            meta={metaLine(item)}
            onPress={() => open(item)}
          />
        )}
      />
      {toast && <Toast key={toast.key} message={toast.message} onHide={hideToast} />}
    </ThemedView>
  );
}
