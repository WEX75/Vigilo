// Browser side effects of the alarm: blinking tab title and desktop notifications.
// The decisions about when to call them live in alarm.js and alarmController.js.
import { backendUrl } from './api';
import { blinkingTitle } from './alarm';
import { incidentSummary } from './mapping';

const BLINK_MS = 800;

let blinkTimer = null;
let baseTitle = null;

export const titleBlinker = {
  start() {
    if (blinkTimer) return;
    baseTitle = document.title;
    let tick = 0;
    document.title = blinkingTitle(baseTitle, tick++);
    blinkTimer = setInterval(() => { document.title = blinkingTitle(baseTitle, tick++); }, BLINK_MS);
  },
  stop() {
    if (!blinkTimer) return;
    clearInterval(blinkTimer);
    blinkTimer = null;
    document.title = baseTitle;
  },
};

/** 'granted' | 'denied' | 'default' | 'unsupported' */
export const notificationPermission = () => (
  typeof Notification === 'undefined' ? 'unsupported' : Notification.permission
);

// Browsers allow the permission prompt only from a click, so it is asked from a button.
export async function askNotificationPermission() {
  if (notificationPermission() === 'unsupported') return 'unsupported';
  try {
    return await Notification.requestPermission();
  } catch {
    return notificationPermission();
  }
}

const shown = new Map();

export const desktopNotifier = {
  show(incident) {
    if (notificationPermission() !== 'granted') return;
    const { title, body } = incidentSummary(incident);
    try {
      const notification = new Notification(title, {
        body,
        tag: `vigilo-incident-${incident.id}`,
        requireInteraction: true,
        icon: incident.snapshot_url ? backendUrl(incident.snapshot_url) : undefined,
      });
      notification.onclick = () => {
        window.focus();
        notification.close();
      };
      shown.set(incident.id, notification);
    } catch (err) {
      // Some mobile browsers allow notifications only from a service worker.
      console.error('Notificarea desktop nu a putut fi afișată:', err);
    }
  },
  close(id) {
    shown.get(id)?.close();
    shown.delete(id);
  },
};
