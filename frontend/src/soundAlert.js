// Local siren with the Web Audio API: one sawtooth oscillator whose pitch jumps between
// two tones (hi-lo) and slowly sweeps up and down, like a European two-tone siren.
// No audio files, no dependencies.

const BASE_HZ = 880;
const TWO_TONE_HZ = 1.25; // hi-lo switches per second
const TWO_TONE_DEPTH = 220; // 660 Hz <-> 1100 Hz
const SWEEP_HZ = 0.3;
const SWEEP_DEPTH = 140;
const VOLUME = 0.22;

let audioCtx = null;
let siren = null; // { nodes, master } while playing
let stopTimer = null;

function context() {
  if (!audioCtx) {
    const AudioContext = window.AudioContext || window.webkitAudioContext;
    audioCtx = new AudioContext();
  }
  // Not awaited: a stop right after a start must win, and resume() only succeeds after a click.
  if (audioCtx.state === 'suspended') audioCtx.resume().catch(() => {});
  return audioCtx;
}

// Call it from a click: until then the browser keeps audio suspended.
export async function deblocheazaSunetul() {
  const ctx = context();
  if (ctx.state === 'suspended') await ctx.resume();
}

function buildSiren(ctx) {
  const t = ctx.currentTime;
  const master = ctx.createGain();
  master.gain.setValueAtTime(0.0001, t);
  master.gain.exponentialRampToValueAtTime(VOLUME, t + 0.05);

  const filter = ctx.createBiquadFilter(); // takes the edge off the sawtooth
  filter.type = 'lowpass';
  filter.frequency.value = 3500;

  const tone = ctx.createOscillator();
  tone.type = 'sawtooth';
  tone.frequency.value = BASE_HZ;

  const twoTone = ctx.createOscillator();
  twoTone.type = 'square';
  twoTone.frequency.value = TWO_TONE_HZ;
  const twoToneDepth = ctx.createGain();
  twoToneDepth.gain.value = TWO_TONE_DEPTH;

  const sweep = ctx.createOscillator();
  sweep.type = 'triangle';
  sweep.frequency.value = SWEEP_HZ;
  const sweepDepth = ctx.createGain();
  sweepDepth.gain.value = SWEEP_DEPTH;

  twoTone.connect(twoToneDepth).connect(tone.frequency);
  sweep.connect(sweepDepth).connect(tone.frequency);
  tone.connect(filter).connect(master).connect(ctx.destination);

  const oscillators = [tone, twoTone, sweep];
  oscillators.forEach((osc) => osc.start(t));
  return { master, oscillators };
}

export const sirenPlaying = () => siren !== null;

/** Start the siren (or extend it if already playing); it stops by itself after `durationMs`. */
export function startSiren(durationMs) {
  try {
    clearTimeout(stopTimer);
    stopTimer = setTimeout(stopSiren, Math.max(0, durationMs));
    if (!siren) siren = buildSiren(context());
  } catch (err) {
    console.error('Sirena nu a putut porni:', err);
  }
}

export function stopSiren() {
  clearTimeout(stopTimer);
  stopTimer = null;
  if (!siren || !audioCtx) return;
  const { master, oscillators } = siren;
  siren = null;
  const t = audioCtx.currentTime;
  master.gain.cancelScheduledValues(t);
  master.gain.setValueAtTime(Math.max(master.gain.value, 0.0001), t);
  master.gain.exponentialRampToValueAtTime(0.0001, t + 0.08);
  oscillators.forEach((osc) => osc.stop(t + 0.1));
  setTimeout(() => master.disconnect(), 200);
}

export const browserSiren = { start: startSiren, stop: stopSiren, playing: sirenPlaying };
