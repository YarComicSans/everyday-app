import type { SectionManifest } from '@/sections/types';

const bus: SectionManifest = {
  tile: {
    title: 'Bus timetable',
    subtitle: 'Novi Sad · GSP',
    icon: { ios: 'bus.fill', android: 'directions_bus', web: 'directions_bus' },
    href: '/bus-timetable',
    color: '#3E63DD',
  },
  screens: {
    'bus-timetable/index': { title: 'Pick lines' },
    'bus-timetable/timetable': { title: 'Timetable' },
  },
};

export default bus;
