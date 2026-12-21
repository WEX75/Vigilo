// Alarm state machine for the local siren, the red overlay, the blinking title and
// the desktop notification. Pure functions, no browser APIs, tested with node --test.
//
// An alarm starts when a high severity incident opens (or escalates) and stops when
// the incident is acknowledged, marked as a false alarm, snoozed or closed, wherever
// that happened (dashboard or Telegram, both arrive through the WebSocket).
// The siren itself plays at most ALARM_MAX_MS; the overlay stays until someone reacts.

export const ALARM_MAX_MS = 60_000;
export const SIREN_TEST_MS = 3_000;
const MAX_SILENCED = 200;

export const INITIAL_ALARM = Object.freeze({ ids: [], sirenUntil: 0, silenced: [] });

export const isActiveIncident = (incident) => incident.status === 'open' || incident.status === 'escalated';

const startsAlarm = (previous, incident) => {
  if (incident.severity !== 'high' || !isActiveIncident(incident)) return false;
  if (!previous) return true;
  if (previous.severity !== 'high') return true; // a low incident got a high rule aggregated into it
  return incident.status === 'escalated' && previous.status !== 'escalated';
};

/**
 * New alarm state after incidents arrive (REST or WebSocket).
 * `current` is the incident list before the update, `now` is in milliseconds.
 */
export function alarmOnIncidents(alarm, current, incoming, now) {
  let ids = [...alarm.ids];
  let { sirenUntil } = alarm;

  for (const incident of incoming) {
    const previous = current.find(({ id }) => id === incident.id);
    if (!isActiveIncident(incident)) {
      ids = ids.filter((id) => id !== incident.id);
      continue;
    }
    if (alarm.silenced.includes(incident.id) || !startsAlarm(previous, incident)) continue;
    if (!ids.includes(incident.id)) ids.push(incident.id);
    sirenUntil = now + ALARM_MAX_MS;
  }

  if (ids.length === 0) sirenUntil = 0;
  return { ...alarm, ids, sirenUntil };
}

/** "Oprește alarma": stops siren and overlay locally, the incidents stay open. */
export function silenceAlarm(alarm) {
  const silenced = [...alarm.silenced, ...alarm.ids].slice(-MAX_SILENCED);
  return { ids: [], sirenUntil: 0, silenced };
}

export const alarmRinging = (alarm) => alarm.ids.length > 0;

export const sirenShouldPlay = (alarm, now, soundOn) => soundOn && alarmRinging(alarm) && now < alarm.sirenUntil;

export const sirenRemainingMs = (alarm, now) => Math.max(0, alarm.sirenUntil - now);

/** The incident the overlay shows: the newest one still ringing. */
export function alarmIncident(alarm, incidents) {
  const ringing = incidents.filter(({ id }) => alarm.ids.includes(id));
  return ringing.sort((a, b) => b.id - a.id)[0] ?? null;
}

/** Tab title while ringing: alternates between the warning and the normal title. */
export const blinkingTitle = (baseTitle, tick) => (tick % 2 === 0 ? 'ALARMĂ - Vigilo' : baseTitle);
