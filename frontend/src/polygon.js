// Pure helpers for drawing a polygon zone on the 640x480 stage (no browser APIs, tested with node --test).

import { STAGE_HEIGHT, STAGE_WIDTH } from './mapping.js';

export const MIN_POLYGON_POINTS = 3;
export const CLOSE_RADIUS = 10; // pixels around the first point where a click closes the polygon
export const DUPLICATE_RADIUS = 4; // a click this close to the last point adds nothing (double click)
export const MIN_POLYGON_AREA = 25; // square pixels; anything flatter is a line, not a zone

const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);

export function clampToStage({ x, y }) {
  return {
    x: Math.min(Math.max(x, 0), STAGE_WIDTH),
    y: Math.min(Math.max(y, 0), STAGE_HEIGHT),
  };
}

/** Shoelace formula; the absolute value, so the drawing direction does not matter. */
export function polygonArea(points) {
  let twice = 0;
  points.forEach((a, i) => {
    const b = points[(i + 1) % points.length];
    twice += a.x * b.y - b.x * a.y;
  });
  return Math.abs(twice) / 2;
}

export function canClosePolygon(points) {
  return points.length >= MIN_POLYGON_POINTS && polygonArea(points) >= MIN_POLYGON_AREA;
}

export function isNearFirstPoint(points, point) {
  return points.length > 0 && distance(points[0], point) <= CLOSE_RADIUS;
}

export function appendPoint(points, point) {
  const clamped = clampToStage(point);
  const last = points[points.length - 1];
  if (last && distance(last, clamped) <= DUPLICATE_RADIUS) return points;
  return [...points, clamped];
}

/**
 * One click while drawing: a click on the first point closes the polygon when it can be closed,
 * anywhere else it adds a corner.
 */
export function polygonClick(points, point) {
  if (isNearFirstPoint(points, point)) return { points, closed: canClosePolygon(points) };
  return { points: appendPoint(points, point), closed: false };
}

export function movePoint(points, index, point) {
  return points.map((current, i) => (i === index ? clampToStage(point) : current));
}

/** Konva Line wants [x1, y1, x2, y2, ...]. */
export function flattenPoints(points) {
  return points.flatMap(({ x, y }) => [x, y]);
}

/** Where the zone name goes: the topmost corner (leftmost on a tie), so the label sits on the zone. */
export function labelAnchor(points) {
  return points.reduce((best, p) => (p.y < best.y || (p.y === best.y && p.x < best.x) ? p : best));
}
