// The sound on/off choice, kept per browser. On unless the owner turned it off.
const KEY = 'vigilo.sound';

export function loadSoundOn() {
  try {
    return localStorage.getItem(KEY) !== 'off';
  } catch {
    return true; // storage blocked by the browser: the alarm must still sound
  }
}

export function saveSoundOn(on) {
  try {
    localStorage.setItem(KEY, on ? 'on' : 'off');
  } catch {
    // The choice still holds until the page is closed.
  }
}
