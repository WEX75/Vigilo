import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  canClosePolygon,
  clampToStage,
  flattenPoints,
  labelAnchor,
  movePoint,
  polygonArea,
  polygonClick,
} from './polygon.js';

const triangle = [{ x: 100, y: 100 }, { x: 200, y: 100 }, { x: 150, y: 200 }];

test('the area does not depend on the drawing direction', () => {
  assert.equal(polygonArea(triangle), 5000);
  assert.equal(polygonArea([...triangle].reverse()), 5000);
});

test('a polygon closes only with at least 3 points and a real area', () => {
  assert.equal(canClosePolygon(triangle.slice(0, 2)), false);
  assert.equal(canClosePolygon(triangle), true);
  assert.equal(canClosePolygon([{ x: 0, y: 0 }, { x: 100, y: 0 }, { x: 200, y: 0 }]), false);
});

test('clicks add corners, clamped to the image', () => {
  let points = [];
  for (const p of [{ x: 10, y: 10 }, { x: 700, y: -20 }]) points = polygonClick(points, p).points;
  assert.deepEqual(points, [{ x: 10, y: 10 }, { x: 640, y: 0 }]);
});

test('a double click adds its corner and closes the polygon', () => {
  const twoPoints = triangle.slice(0, 2);
  const first = polygonClick(twoPoints, { x: 150, y: 200 });
  assert.deepEqual(first, { points: triangle, closed: false });
  // The second click of the double click lands on the corner just added.
  assert.deepEqual(polygonClick(first.points, { x: 151, y: 202 }), { points: triangle, closed: true });
});

test('a click on the first point closes the polygon once it has 3 points', () => {
  const near = { x: 104, y: 97 };
  assert.deepEqual(polygonClick(triangle, near), { points: triangle, closed: true });
  // Too early: nothing is added on top of the first point and the polygon stays open.
  assert.deepEqual(polygonClick(triangle.slice(0, 2), near), { points: triangle.slice(0, 2), closed: false });
  // Nor on top of the last one.
  assert.deepEqual(polygonClick(triangle.slice(0, 2), { x: 198, y: 103 }), { points: triangle.slice(0, 2), closed: false });
});

test('a flat polygon does not close, the user keeps adding corners', () => {
  const flat = [{ x: 0, y: 0 }, { x: 100, y: 0 }, { x: 200, y: 0 }];
  assert.equal(polygonClick(flat, { x: 2, y: 1 }).closed, false);
  assert.equal(polygonClick(flat, { x: 200, y: 100 }).points.length, 4);
});

test('dragging a point moves only that point and keeps it on the image', () => {
  const moved = movePoint(triangle, 1, { x: 900, y: 50 });
  assert.deepEqual(moved, [{ x: 100, y: 100 }, { x: 640, y: 50 }, { x: 150, y: 200 }]);
  assert.deepEqual(triangle[1], { x: 200, y: 100 });
  assert.deepEqual(clampToStage({ x: -1, y: 481 }), { x: 0, y: 480 });
});

test('Konva gets flat coordinates and the label goes on the topmost corner', () => {
  assert.deepEqual(flattenPoints(triangle), [100, 100, 200, 100, 150, 200]);
  assert.deepEqual(labelAnchor(triangle), { x: 100, y: 100 });
  assert.deepEqual(labelAnchor([{ x: 50, y: 300 }, { x: 80, y: 20 }, { x: 10, y: 400 }]), { x: 80, y: 20 });
});
