// Applies an alarm state to the browser: siren, blinking title, desktop notifications.
// The effects are injected, so the start/stop decisions are tested with fakes (node --test).
import { alarmRinging, SIREN_TEST_MS, sirenRemainingMs, sirenShouldPlay } from './alarm.js';

/**
 * siren:    { start(ms), stop(), playing() }
 * title:    { start(), stop() }
 * notifier: { show(incident), close(id) }
 */
export function createAlarmController({ siren, title, notifier, now = () => Date.now() }) {
  const notified = new Set();

  return {
    apply(alarm, incidents, soundOn) {
      const at = now();
      if (sirenShouldPlay(alarm, at, soundOn)) siren.start(sirenRemainingMs(alarm, at));
      else siren.stop();

      if (alarmRinging(alarm)) title.start();
      else title.stop();

      for (const id of alarm.ids) {
        const incident = incidents.find((item) => item.id === id);
        if (incident && !notified.has(id)) {
          notified.add(id);
          notifier.show(incident);
        }
      }
      for (const id of [...notified]) {
        if (!alarm.ids.includes(id)) {
          notified.delete(id);
          notifier.close(id);
        }
      }
    },

    // The "Testează sunetul" button: a short siren, never on top of a real alarm.
    test() {
      if (!siren.playing()) siren.start(SIREN_TEST_MS);
    },
  };
}
