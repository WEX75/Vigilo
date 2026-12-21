import { create } from 'zustand';
import { apiService } from './api';
import { connectEvents } from './events';
import { followArmingMode, isNewHighIncident, MAX_INCIDENTS, mergeIncidents, zoneFromApi } from './mapping';
import { deblocheazaSunetul, redaAlarmaSonora } from './soundAlert';
import { loadSoundOn, saveSoundOn } from './soundSetting';

const OFFLINE_STATUS = { fps: 0, people: 0, armed_now: false, snooze_seconds: 3600 };

export const useStore = create((set, get) => {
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
    const current = get().incidents;
    const sounds = !silent && get().soundOn;
    if (sounds && incoming.some((incident) => isNewHighIncident(current, incident))) redaAlarmaSonora();
    set({ incidents: mergeIncidents(current, incoming) });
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

    unlockSound: async () => {
      await deblocheazaSunetul();
      set({ soundReady: true });
    },

    toggleSound: () => {
      const soundOn = !get().soundOn;
      saveSoundOn(soundOn);
      set({ soundOn });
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
