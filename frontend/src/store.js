import { create } from 'zustand';
import { apiService } from './api';
import { connectEvents } from './events';
import { alarmOnIncidents, INITIAL_ALARM, isActiveIncident, silenceAlarm } from './alarm';
import { createAlarmController } from './alarmController';
import {
  askNotificationPermission, desktopNotifier, notificationPermission, titleBlinker,
} from './alarmEffects';
import { followArmingMode, MAX_INCIDENTS, mergeIncidents, zoneFromApi } from './mapping';
import { browserSiren, deblocheazaSunetul } from './soundAlert';
import { loadSoundOn, saveSoundOn } from './soundSetting';

const OFFLINE_STATUS = { fps: 0, people: 0, armed_now: false, snooze_seconds: 3600 };

const alarmController = createAlarmController({
  siren: browserSiren,
  title: titleBlinker,
  notifier: desktopNotifier,
});

export const useStore = create((set, get) => {
  const applyAlarm = () => {
    const { alarm, incidents, soundOn } = get();
    alarmController.apply(alarm, incidents, soundOn);
  };

  // Runs a backend action; on failure shows the message and returns false, so forms keep their input.
  const attempt = async (action) => {
    try {
      await action();
      set({ error: null });
      return true;
    } catch (err) {
      set({ error: err.message });
      return false;
    }
  };

  const receiveIncidents = (incoming, { silent = false } = {}) => {
    const { incidents: current, alarm } = get();
    // Silent (first page load): old incidents never start the alarm, but resolved ones still stop it.
    const starters = silent ? incoming.filter((incident) => !isActiveIncident(incident)) : incoming;
    set({
      incidents: mergeIncidents(current, incoming),
      alarm: alarmOnIncidents(alarm, current, starters, Date.now()),
    });
    applyAlarm();
  };

  const loadAll = () => attempt(async () => {
    const [zones, rules, arming, source, incidents] = await Promise.all([
      apiService.listeazaZone(),
      apiService.listeazaReguli(),
      apiService.getArming(),
      apiService.getSource(),
      apiService.listIncidents(MAX_INCIDENTS),
    ]);
    // Old incidents are silent on page load, but one opened while we were disconnected still sounds.
    receiveIncidents(incidents, { silent: !get().loaded });
    set({ zoneDesenate: zones.map(zoneFromApi), reguliActive: rules, arming, source, loaded: true });
  });

  return {
    zoneDesenate: [],
    reguliActive: [],
    incidents: [],
    arming: null,
    source: null,
    status: OFFLINE_STATUS,
    connected: false,
    connectionId: 0, // grows on every reconnect, so the video feed is reopened too
    loaded: false,
    error: null,
    soundReady: false, // browsers block audio until the first click in the page
    soundOn: loadSoundOn(),
    alarm: INITIAL_ALARM,
    notificationPermission: notificationPermission(),

    unlockSound: async () => {
      await deblocheazaSunetul();
      set({ soundReady: true });
    },

    toggleSound: () => {
      const soundOn = !get().soundOn;
      saveSoundOn(soundOn);
      set({ soundOn });
      applyAlarm();
    },

    testSiren: () => alarmController.test(),

    // "Oprește alarma": quiet in this browser only; the incident stays open and Telegram still escalates.
    silenceAlarm: () => {
      set((state) => ({ alarm: silenceAlarm(state.alarm) }));
      applyAlarm();
    },

    requestNotifications: async () => {
      set({ notificationPermission: await askNotificationPermission() });
    },

    connect: () => connectEvents({
      onOpen: () => {
        set((state) => ({ connected: true, connectionId: state.connectionId + 1 }));
        loadAll();
      },
      onClose: () => set({ connected: false, status: OFFLINE_STATUS }),
      onMessage: (message) => {
        if (message.type === 'incident') receiveIncidents([message.incident]);
        else if (message.type === 'status') set((state) => ({ status: message, arming: followArmingMode(state.arming, message) }));
      },
    }),

    dismissError: () => set({ error: null }),

    adaugaZona: (nouaZona) => attempt(async () => {
      const saved = zoneFromApi(await apiService.salveazaZona(nouaZona));
      set((state) => ({ zoneDesenate: [...state.zoneDesenate, saved] }));
    }),

    stergeZona: (idZona) => attempt(async () => {
      await apiService.stergeZona(idZona);
      set((state) => ({
        zoneDesenate: state.zoneDesenate.filter((z) => z.id !== idZona),
        reguliActive: state.reguliActive.filter((r) => r.zone_id !== idZona),
      }));
    }),

    adaugaRegula: (nouaRegula) => attempt(async () => {
      const saved = await apiService.salveazaRegula(nouaRegula);
      set((state) => ({ reguliActive: [...state.reguliActive, saved] }));
    }),

    stergeRegula: (idRegula) => attempt(async () => {
      await apiService.stergeRegula(idRegula);
      set((state) => ({ reguliActive: state.reguliActive.filter((r) => r.id !== idRegula) }));
    }),

    updateArming: (changes) => attempt(async () => {
      const { mode, schedule } = { ...get().arming, ...changes };
      const arming = await apiService.saveArming({ mode, schedule });
      set((state) => ({ arming, status: { ...state.status, armed_now: arming.armed_now } }));
    }),

    updateSource: (source) => attempt(async () => {
      await apiService.saveSource(source);
      // Read it back: GET hides camera credentials, the PUT response does not.
      set({ source: await apiService.getSource() });
    }),

    resolveIncident: (id, action) => attempt(async () => {
      receiveIncidents([await apiService.resolveIncident(id, action)]);
    }),
  };
});
