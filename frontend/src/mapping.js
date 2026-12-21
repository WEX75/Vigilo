// Pure conversions between the UI state and the backend contract (no browser APIs, tested with node --test).

// The MJPEG frame is exactly 640x480, so stage pixels are frame pixels.
export const STAGE_WIDTH = 640;
export const STAGE_HEIGHT = 480;
export const MAX_INCIDENTS = 50;

export const RULE_TYPES = {
  loiter: { label: 'Staționare prelungită', defaults: { seconds: 60 } },
  group: { label: 'Grup de persoane', defaults: { min_people: 3, seconds: 10 } },
  repeated_entries: { label: 'Intrări repetate', defaults: { entries: 3, window_seconds: 600 } },
  intrusion: { label: 'Intruziune', defaults: { seconds: 2 } },
  // Pose rules: body posture at the door, always low severity (no siren), only in forbidden zones.
  crouching: { label: 'Persoană ghemuită', defaults: { seconds: 5 }, pose: true },
  hands_high: { label: 'Mâini ridicate', defaults: { seconds: 3 }, pose: true },
  lying_still: { label: 'Persoană căzută, nemișcată', defaults: { seconds: 10 }, pose: true },
};

export const isPoseRule = (type) => Boolean(RULE_TYPES[type]?.pose);

// Rules the backend evaluates only in forbidden zones.
export const needsForbiddenZone = (type) => type === 'loiter' || isPoseRule(type);

export const RULE_FIELDS = {
  seconds: { label: 'Durată (secunde)', min: 0 },
  min_people: { label: 'Minim persoane', min: 2, integer: true },
  entries: { label: 'Număr de intrări', min: 2, integer: true },
  window_seconds: { label: 'Interval (secunde)', min: 1 },
};

// Same wording as format_duration_ro in the backend, used by the Telegram button.
export function formatDuration(seconds) {
  if (seconds === 3600) return '1 oră';
  if (seconds && seconds % 3600 === 0) return `${seconds / 3600} h`;
  if (seconds >= 120 && seconds % 60 === 0) return `${seconds / 60} min`;
  return `${seconds} s`;
}

export function ruleLabel(type) {
  if (type === 'camera_offline') return 'Cameră offline';
  return RULE_TYPES[type]?.label ?? type;
}

// Both edges are rounded, not the width, so that left + width never goes past 1.
function normalizeSpan(start, length, total) {
  const toUnit = (value) => Math.round((Math.min(Math.max(value, 0), total) / total) * 1e4);
  const low = toUnit(Math.min(start, start + length));
  const high = toUnit(Math.max(start, start + length));
  return [low / 1e4, (high - low) / 1e4];
}

const normalizeCoordinate = (value, total) => Math.round((Math.min(Math.max(value, 0), total) / total) * 1e4) / 1e4;

/**
 * A zone drawn as a rectangle has coordonate; one drawn as a polygon also has puncte, its corners in
 * stage pixels. A polygon is sent as polygon only: the backend derives rect from it.
 */
export function zoneToApi({ nume, tip, coordonate, puncte }) {
  const zone = { name: nume, kind: tip === 'interzisa' ? 'forbidden' : 'normal' };
  if (puncte) {
    return {
      ...zone,
      polygon: puncte.map(({ x, y }) => [normalizeCoordinate(x, STAGE_WIDTH), normalizeCoordinate(y, STAGE_HEIGHT)]),
    };
  }
  const [x, width] = normalizeSpan(coordonate.x, coordonate.width, STAGE_WIDTH);
  const [y, height] = normalizeSpan(coordonate.y, coordonate.height, STAGE_HEIGHT);
  return { ...zone, rect: [x, y, width, height] };
}

// The backend stores a rectangle zone as the polygon of its four corners, in this order.
function isRectangleCorners(polygon, [x, y, width, height]) {
  const corners = [[x, y], [x + width, y], [x + width, y + height], [x, y + height]];
  return polygon.length === 4 && polygon.every(
    ([px, py], i) => Math.abs(px - corners[i][0]) < 1e-6 && Math.abs(py - corners[i][1]) < 1e-6,
  );
}

export function zoneFromApi({ id, name, kind, rect, polygon }) {
  const [x, y, width, height] = rect;
  const zone = {
    id,
    nume: name,
    tip: kind === 'forbidden' ? 'interzisa' : 'normala',
    coordonate: {
      x: x * STAGE_WIDTH,
      y: y * STAGE_HEIGHT,
      width: width * STAGE_WIDTH,
      height: height * STAGE_HEIGHT,
    },
  };
  if (polygon && !isRectangleCorners(polygon, rect)) {
    zone.puncte = polygon.map(([px, py]) => ({ x: px * STAGE_WIDTH, y: py * STAGE_HEIGHT }));
  }
  return zone;
}

/** Build the POST /api/rules body from form strings, or null if a number is invalid. */
export function buildRule(form, zoneId) {
  const rule = { zone_id: zoneId, type: form.type, severity: isPoseRule(form.type) ? 'low' : form.severity };
  for (const name of Object.keys(RULE_TYPES[form.type].defaults)) {
    const { min, integer } = RULE_FIELDS[name];
    const value = String(form[name]).trim() === '' ? NaN : Number(form[name]);
    if (!Number.isFinite(value) || value < min || (integer && !Number.isInteger(value))) return null;
    rule[name] = value;
  }
  return rule;
}

export function describeRule(rule) {
  if (rule.type === 'group') return `minim ${rule.min_people} persoane, ${rule.seconds} s`;
  if (rule.type === 'repeated_entries') return `${rule.entries} intrări în ${rule.window_seconds} s`;
  return `cel puțin ${rule.seconds} s`;
}

export function mergeIncidents(current, incoming) {
  const byId = new Map(current.map((incident) => [incident.id, incident]));
  incoming.forEach((incident) => byId.set(incident.id, incident));
  return [...byId.values()].sort((a, b) => b.id - a.id).slice(0, MAX_INCIDENTS);
}

const peopleText = (count) => {
  if (count <= 0) return null;
  return count === 1 ? '1 persoană' : `${count} persoane`;
};

/** Short Romanian wording of an incident, for the alarm overlay and the desktop notification. */
export function incidentSummary(incident, { timeZone } = {}) {
  const rules = incident.rule_types.map(ruleLabel).join(', ');
  const zone = incident.zone_name ? `Zona ${incident.zone_name}` : 'Camera';
  const time = new Date(incident.opened_at).toLocaleTimeString('ro-RO', {
    hour: '2-digit', minute: '2-digit', second: '2-digit', timeZone,
  });
  const people = peopleText(incident.people_count);
  return {
    title: `Vigilo: ${rules}`,
    zone,
    rules,
    people,
    time,
    body: [zone, people, `ora ${time}`].filter(Boolean).join(', '),
  };
}

export function countIncidents(incidents) {
  const counts = new Map();
  for (const incident of incidents) {
    const zone = incident.zone_name ?? 'Camera';
    for (const type of incident.rule_types) {
      const key = JSON.stringify([zone, type]);
      const entry = counts.get(key) ?? { key, zone, type, total: 0 };
      entry.total += 1;
      counts.set(key, entry);
    }
  }
  return [...counts.values()].sort((a, b) => b.total - a.total);
}

/** The arming panel follows a mode changed elsewhere (Telegram /arm, /disarm, /schedule). */
export function followArmingMode(arming, status) {
  if (!arming || !status.arming_mode || arming.mode === status.arming_mode) return arming;
  return { ...arming, mode: status.arming_mode, armed_now: status.armed_now };
}

/** Why a person in a zone would not raise an alert right now, or null if it would. */
export function whyNoAlerts(rules, arming, armedNow) {
  if (!rules.some((rule) => rule.enabled)) {
    return 'Nu poate suna nimic: nu există nicio regulă activă. Zonele singure nu dau alerte.';
  }
  if (armedNow) return null;
  return arming.mode === 'schedule'
    ? `Nu poate suna nimic acum: sistemul se armează la ${arming.schedule.start}.`
    : 'Nu poate suna nimic acum: sistemul este dezarmat.';
}
