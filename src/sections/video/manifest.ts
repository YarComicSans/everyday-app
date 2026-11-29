import type { SectionManifest } from '@/sections/types';

const video: SectionManifest = {
  tile: {
    title: 'Videos',
    subtitle: 'Search · History',
    icon: { ios: 'play.rectangle.fill', android: 'smart_display', web: 'smart_display' },
    href: '/video',
    color: '#E5484D',
  },
  screens: {
    // The Video Section has its own Stack (routes/video/_layout.tsx) with its own headers.
    video: { headerShown: false },
  },
};

export default video;
