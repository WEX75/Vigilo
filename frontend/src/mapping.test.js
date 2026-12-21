import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  buildRule,
  whyNoAlerts,
  countIncidents,
  describeRule,
  formatDuration,
  isNewHighIncident,
  isPoseRule,
  mergeIncidents,
  needsForbiddenZone,
  ruleLabel,
  zoneFromApi,
  zoneToApi,
} from './mapping.js';

const zone = (coordonate, tip = 'interzisa') => ({ nume: 'Intrare', tip, coordonate });

test('a drawn zone becomes a normalized rect', () => {
  assert.deepEqual(zoneToApi(zone({ x: 64, y: 48, width: 320, height: 240 })), {
    name: 'Intrare',
    kind: 'forbidden',
    rect: [0.1, 0.1, 0.5, 0.5],
  });
  assert.equal(zoneToApi(zone({ x: 0, y: 0, width: 64, height: 48 }, 'normala')).kind, 'normal');
});

test('a zone drawn backwards or past the edge stays inside the frame', () => {
  assert.deepEqual(zoneToApi(zone({ x: 384, y: 288, width: -320, height: -240 })).rect, [0.1, 0.1, 0.5, 0.5]);
  assert.deepEqual(zoneToApi(zone({ x: 320, y: 240, width: 900, height: 900 })).rect, [0.5, 0.5, 0.5, 0.5]);
  assert.deepEqual(zoneToApi(zone({ x: -10, y: -10, width: 74, height: 58 })).rect, [0, 0, 0.1, 0.1]);
});

test('zones touching the right or bottom edge never exceed 1', () => {
  for (let x = 0; x < 640; x += 0.37) {
    const [left, , width] = zoneToApi(zone({ x, y: 0, width: 640 - x, height: 480 })).rect;
    assert.ok(left + width <= 1, `x=${x}: ${left} + ${width}`);
  }
});

test('a backend zone is converted back to stage pixels', () => {
  assert.deepEqual(zoneFromApi({ id: 'z1', name: 'Intrare', kind: 'forbidden', rect: [0.1, 0.1, 0.5, 0.5] }), {
    id: 'z1',
    nume: 'Intrare',
    tip: 'interzisa',
    coordonate: { x: 64, y: 48, width: 320, height: 240 },
  });
});

test('a rule carries only the fields of its type', () => {
  const form = { seconds: '15', min_people: '3', entries: '4', window_seconds: '600', severity: 'low' };
  assert.deepEqual(buildRule({ ...form, type: 'loiter' }, 'z1'), {
    zone_id: 'z1', type: 'loiter', severity: 'low', seconds: 15,
  });
  assert.deepEqual(buildRule({ ...form, type: 'group' }, 'z1'), {
    zone_id: 'z1', type: 'group', severity: 'low', min_people: 3, seconds: 15,
  });
  assert.deepEqual(buildRule({ ...form, type: 'repeated_entries' }, 'z1'), {
    zone_id: 'z1', type: 'repeated_entries', severity: 'low', entries: 4, window_seconds: 600,
  });
});

test('pose rules are always low severity and need a forbidden zone', () => {
  const form = { type: 'crouching', seconds: '5', severity: 'high' };
  assert.deepEqual(buildRule(form, 'z1'), { zone_id: 'z1', type: 'crouching', severity: 'low', seconds: 5 });
  assert.equal(isPoseRule('lying_still'), true);
  assert.equal(isPoseRule('loiter'), false);
  assert.deepEqual(
    ['loiter', 'group', 'intrusion', 'crouching', 'hands_high', 'lying_still'].map(needsForbiddenZone),
    [true, false, false, true, true, true],
  );
  assert.equal(ruleLabel('hands_high'), 'Mâini ridicate');
});

test('invalid rule numbers are rejected', () => {
  const base = { type: 'group', severity: 'high', min_people: '3', seconds: '10' };
  assert.equal(buildRule({ ...base, min_people: '1' }, 'z1'), null);
  assert.equal(buildRule({ ...base, min_people: '2.5' }, 'z1'), null);
  assert.equal(buildRule({ ...base, seconds: '' }, 'z1'), null);
  assert.equal(buildRule({ ...base, seconds: '-1' }, 'z1'), null);
});

test('rules are described with their parameters', () => {
  assert.equal(describeRule({ type: 'loiter', seconds: 15 }), 'cel puțin 15 s');
  assert.equal(describeRule({ type: 'group', min_people: 3, seconds: 10 }), 'minim 3 persoane, 10 s');
  assert.equal(describeRule({ type: 'repeated_entries', entries: 3, window_seconds: 600 }), '3 intrări în 600 s');
});

test('incidents are updated in place, newest first', () => {
  const merged = mergeIncidents(
    [{ id: 2, status: 'open' }, { id: 1, status: 'open' }],
    [{ id: 1, status: 'acknowledged' }, { id: 3, status: 'open' }],
  );
  assert.deepEqual(merged.map((i) => [i.id, i.status]), [[3, 'open'], [2, 'open'], [1, 'acknowledged']]);
});

test('only an incident that becomes high while open is a new high incident', () => {
  const high = { id: 1, severity: 'high', status: 'open' };
  assert.equal(isNewHighIncident([], high), true);
  assert.equal(isNewHighIncident([{ ...high, severity: 'low' }], high), true);
  assert.equal(isNewHighIncident([high], high), false);
  assert.equal(isNewHighIncident([], { ...high, severity: 'low' }), false);
  assert.equal(isNewHighIncident([], { ...high, status: 'acknowledged' }), false);
});

test('incidents are counted per zone and rule type', () => {
  const counts = countIncidents([
    { zone_name: 'Intrare', rule_types: ['loiter', 'group'] },
    { zone_name: 'Intrare', rule_types: ['loiter'] },
    { zone_name: null, rule_types: ['camera_offline'] },
  ]);
  assert.deepEqual(counts.map((c) => [c.zone, c.type, c.total]), [
    ['Intrare', 'loiter', 2],
    ['Intrare', 'group', 1],
    ['Camera', 'camera_offline', 1],
  ]);
});

test('the page explains why no alert can fire', () => {
  const rule = { enabled: true };
  const schedule = { start: '22:00', end: '07:00' };
  assert.match(whyNoAlerts([], { mode: 'armed', schedule }, true), /nicio regulă/);
  assert.match(whyNoAlerts([{ enabled: false }], { mode: 'armed', schedule }, true), /nicio regulă/);
  assert.match(whyNoAlerts([rule], { mode: 'disarmed', schedule }, false), /dezarmat/);
  assert.match(whyNoAlerts([rule], { mode: 'schedule', schedule }, false), /22:00/);
  assert.equal(whyNoAlerts([rule], { mode: 'schedule', schedule }, true), null);
});

test('durations are worded like the Telegram button', () => {
  assert.deepEqual([3600, 7200, 1800, 45, 90].map(formatDuration), ['1 oră', '2 h', '30 min', '45 s', '90 s']);
});
