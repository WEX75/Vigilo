import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  buildRule,
  whyNoAlerts,
  countIncidents,
  describeRule,
  followArmingMode,
  formatDuration,
  incidentSummary,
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

test('a rectangle zone from the backend, polygon included, stays a rectangle', () => {
  const fromApi = zoneFromApi({
    id: 'z1',
    name: 'Intrare',
    kind: 'normal',
    rect: [0.1, 0.1, 0.5, 0.5],
    polygon: [[0.1, 0.1], [0.6, 0.1], [0.6, 0.6], [0.1, 0.6]],
  });
  assert.equal(fromApi.puncte, undefined);
  assert.deepEqual(fromApi.coordonate, { x: 64, y: 48, width: 320, height: 240 });
});

test('a drawn polygon becomes normalized points, without a rect', () => {
  const body = zoneToApi({
    nume: 'Podea',
    tip: 'interzisa',
    puncte: [{ x: 64, y: 480 }, { x: 576, y: 480 }, { x: 384, y: 240 }, { x: 256, y: 240 }],
  });
  assert.deepEqual(body, {
    name: 'Podea',
    kind: 'forbidden',
    polygon: [[0.1, 1], [0.9, 1], [0.6, 0.5], [0.4, 0.5]],
  });
});

test('polygon points outside the frame are clamped and rounded', () => {
  const { polygon } = zoneToApi({
    nume: 'Podea',
    tip: 'normala',
    puncte: [{ x: -5, y: 500 }, { x: 700, y: 10 }, { x: 100.123456, y: 33.333333 }],
  });
  assert.deepEqual(polygon, [[0, 1], [1, 0.0208], [0.1564, 0.0694]]);
  for (const [x, y] of polygon) assert.ok(x >= 0 && x <= 1 && y >= 0 && y <= 1);
});

test('a backend polygon comes back as stage pixels and survives a round trip', () => {
  const puncte = [{ x: 64, y: 480 }, { x: 576, y: 480 }, { x: 384, y: 240 }, { x: 256, y: 240 }];
  const body = zoneToApi({ nume: 'Podea', tip: 'interzisa', puncte });
  // What the backend answers: the polygon plus its bounding rect.
  const fromApi = zoneFromApi({ id: 'z2', ...body, rect: [0.1, 0.5, 0.8, 0.5] });
  assert.deepEqual(fromApi.puncte, puncte);
  assert.equal(fromApi.tip, 'interzisa');
  assert.deepEqual(fromApi.coordonate, { x: 64, y: 240, width: 512, height: 240 });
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

test('an incident is summarized in Romanian with zone, rules, people and local time', () => {
  const incident = {
    id: 7, opened_at: '2026-12-21T01:02:03+00:00', zone_name: 'Intrare',
    rule_types: ['loiter', 'group'], people_count: 3,
  };
  const summary = incidentSummary(incident, { timeZone: 'Europe/Bucharest' });
  assert.equal(summary.title, 'Vigilo: Staționare prelungită, Grup de persoane');
  assert.equal(summary.time, '03:02:03');
  assert.equal(summary.body, 'Zona Intrare, 3 persoane, ora 03:02:03');
  const offline = incidentSummary({ ...incident, zone_name: null, rule_types: ['camera_offline'], people_count: 0 }, { timeZone: 'UTC' });
  assert.equal(offline.body, 'Camera, ora 01:02:03');
  assert.equal(incidentSummary({ ...incident, people_count: 1 }, { timeZone: 'UTC' }).people, '1 persoană');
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

test('the arming panel follows a mode changed from Telegram', () => {
  const arming = { mode: 'schedule', schedule: { start: '22:00', end: '07:00' }, armed_now: true };
  assert.equal(followArmingMode(arming, { arming_mode: 'schedule', armed_now: true }), arming);
  assert.deepEqual(followArmingMode(arming, { arming_mode: 'disarmed', armed_now: false }), {
    ...arming, mode: 'disarmed', armed_now: false,
  });
  assert.equal(followArmingMode(null, { arming_mode: 'armed' }), null);
  assert.equal(followArmingMode(arming, {}), arming, 'an older backend without arming_mode');
});

test('durations are worded like the Telegram button', () => {
  assert.deepEqual([3600, 7200, 1800, 45, 90].map(formatDuration), ['1 oră', '2 h', '30 min', '45 s', '90 s']);
});
