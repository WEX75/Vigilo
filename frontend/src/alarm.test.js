import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  ALARM_MAX_MS,
  INITIAL_ALARM,
  SIREN_TEST_MS,
  alarmIncident,
  alarmOnIncidents,
  alarmRinging,
  blinkingTitle,
  silenceAlarm,
  sirenShouldPlay,
} from './alarm.js';
import { createAlarmController } from './alarmController.js';

const high = (id, status = 'open') => ({ id, severity: 'high', status, rule_types: ['loiter'] });
const low = (id, status = 'open') => ({ ...high(id, status), severity: 'low' });

test('a new high incident starts the alarm for at most 60 s', () => {
  const alarm = alarmOnIncidents(INITIAL_ALARM, [], [high(1)], 1000);
  assert.deepEqual(alarm.ids, [1]);
  assert.equal(alarm.sirenUntil, 1000 + ALARM_MAX_MS);
  assert.equal(sirenShouldPlay(alarm, 1000 + ALARM_MAX_MS - 1, true), true);
  assert.equal(sirenShouldPlay(alarm, 1000 + ALARM_MAX_MS, true), false);
  assert.equal(alarmRinging(alarm), true, 'the overlay stays after the siren times out');
});

test('low incidents and incidents already closed do not ring', () => {
  assert.deepEqual(alarmOnIncidents(INITIAL_ALARM, [], [low(1)], 0).ids, []);
  assert.deepEqual(alarmOnIncidents(INITIAL_ALARM, [], [high(1, 'acknowledged')], 0).ids, []);
});

test('a repeated update of the same incident does not restart the siren', () => {
  const started = alarmOnIncidents(INITIAL_ALARM, [], [high(1)], 0);
  const again = alarmOnIncidents(started, [high(1)], [{ ...high(1), people_count: 2 }], 30_000);
  assert.equal(again.sirenUntil, ALARM_MAX_MS);
});

test('a low incident that becomes high starts the alarm', () => {
  const alarm = alarmOnIncidents(INITIAL_ALARM, [low(1)], [high(1)], 5);
  assert.deepEqual(alarm.ids, [1]);
});

test('escalation restarts the siren for another 60 s', () => {
  const started = alarmOnIncidents(INITIAL_ALARM, [], [high(1)], 0);
  const escalated = alarmOnIncidents(started, [high(1)], [high(1, 'escalated')], 180_000);
  assert.equal(escalated.sirenUntil, 180_000 + ALARM_MAX_MS);
  assert.equal(sirenShouldPlay(escalated, 200_000, true), true);
});

for (const status of ['acknowledged', 'false_alarm', 'closed']) {
  test(`the alarm stops when the incident becomes ${status} (dashboard or Telegram)`, () => {
    const started = alarmOnIncidents(INITIAL_ALARM, [], [high(1)], 0);
    const stopped = alarmOnIncidents(started, [high(1)], [high(1, status)], 10);
    assert.deepEqual(stopped.ids, []);
    assert.equal(sirenShouldPlay(stopped, 10, true), false);
  });
}

test('with two ringing incidents, resolving one keeps the other ringing', () => {
  let alarm = alarmOnIncidents(INITIAL_ALARM, [], [high(1), high(2)], 0);
  assert.equal(alarmIncident(alarm, [high(1), high(2)]).id, 2, 'the overlay shows the newest');
  alarm = alarmOnIncidents(alarm, [high(1), high(2)], [high(2, 'acknowledged')], 5);
  assert.deepEqual(alarm.ids, [1]);
  assert.equal(alarmIncident(alarm, [high(1), high(2, 'acknowledged')]).id, 1);
});

test('"Oprește alarma" silences locally and the same incident does not ring again', () => {
  const started = alarmOnIncidents(INITIAL_ALARM, [], [high(1)], 0);
  const silenced = silenceAlarm(started);
  assert.equal(alarmRinging(silenced), false);
  const escalated = alarmOnIncidents(silenced, [high(1)], [high(1, 'escalated')], 180_000);
  assert.equal(alarmRinging(escalated), false);
  const other = alarmOnIncidents(escalated, [high(1, 'escalated')], [high(2)], 181_000);
  assert.deepEqual(other.ids, [2], 'a different incident still rings');
});

test('the sound switch mutes the siren but not the alarm', () => {
  const alarm = alarmOnIncidents(INITIAL_ALARM, [], [high(1)], 0);
  assert.equal(sirenShouldPlay(alarm, 1, false), false);
  assert.equal(alarmRinging(alarm), true);
});

test('the tab title alternates while ringing', () => {
  assert.equal(blinkingTitle('Vigilo', 0), 'ALARMĂ - Vigilo');
  assert.equal(blinkingTitle('Vigilo', 1), 'Vigilo');
});

const fakes = () => {
  const log = [];
  let playing = false;
  return {
    log,
    siren: {
      start: (ms) => { playing = true; log.push(`siren start ${ms}`); },
      stop: () => { if (playing) log.push('siren stop'); playing = false; },
      playing: () => playing,
    },
    title: { start: () => log.push('title start'), stop: () => log.push('title stop') },
    notifier: { show: (incident) => log.push(`notify ${incident.id}`), close: (id) => log.push(`close ${id}`) },
  };
};

test('the controller starts and stops siren, title and notification together', () => {
  let clock = 0;
  const f = fakes();
  const controller = createAlarmController({ ...f, now: () => clock });
  const started = alarmOnIncidents(INITIAL_ALARM, [], [high(1)], 0);
  controller.apply(started, [high(1)], true);
  assert.deepEqual(f.log, [`siren start ${ALARM_MAX_MS}`, 'title start', 'notify 1']);

  f.log.length = 0;
  clock = 20_000;
  controller.apply(started, [high(1)], true);
  assert.deepEqual(f.log, [`siren start ${ALARM_MAX_MS - 20_000}`, 'title start'], 'no second notification');

  f.log.length = 0;
  const stopped = alarmOnIncidents(started, [high(1)], [high(1, 'acknowledged')], clock);
  controller.apply(stopped, [high(1, 'acknowledged')], true);
  assert.deepEqual(f.log, ['siren stop', 'title stop', 'close 1']);
});

test('the controller stops the siren when sound is turned off mid alarm', () => {
  const f = fakes();
  const controller = createAlarmController({ ...f, now: () => 0 });
  const alarm = alarmOnIncidents(INITIAL_ALARM, [], [high(1)], 0);
  controller.apply(alarm, [high(1)], true);
  f.log.length = 0;
  controller.apply(alarm, [high(1)], false);
  assert.deepEqual(f.log, ['siren stop', 'title start']);
});

test('the test button plays 3 s of siren, but not over a real alarm', () => {
  const f = fakes();
  const controller = createAlarmController({ ...f, now: () => 0 });
  controller.test();
  assert.deepEqual(f.log, [`siren start ${SIREN_TEST_MS}`]);
  f.log.length = 0;
  controller.test();
  assert.deepEqual(f.log, [], 'already playing');
});
