import assert from 'node:assert/strict';
import { test } from 'node:test';
import { loadSoundOn, saveSoundOn } from './soundSetting.js';

const useStorage = (get) => Object.defineProperty(globalThis, 'localStorage', { configurable: true, get });

const memoryStorage = () => {
  const items = new Map();
  return { getItem: (key) => items.get(key) ?? null, setItem: (key, value) => items.set(key, value) };
};

test('sound is on by default and the choice is remembered', () => {
  const storage = memoryStorage();
  useStorage(() => storage);
  assert.equal(loadSoundOn(), true);
  saveSoundOn(false);
  assert.equal(loadSoundOn(), false);
  saveSoundOn(true);
  assert.equal(loadSoundOn(), true);
});

test('sound stays on when the browser blocks storage', () => {
  useStorage(() => { throw new Error('SecurityError'); });
  saveSoundOn(false);
  assert.equal(loadSoundOn(), true);
});
