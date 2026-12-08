/**
 * Web Audio API synthesizer for:
 * 1. Authentic RFC 2833 DTMF keypad dual-tones
 * 2. Subtle US carrier ringback tone (440Hz + 480Hz)
 * 3. Smooth lounge-jazz Rhodes electric piano hold music during warm transfers
 */

const DTMF_FREQS: Record<string, [number, number]> = {
  "1": [697, 1209],
  "2": [697, 1336],
  "3": [697, 1477],
  "4": [770, 1209],
  "5": [770, 1336],
  "6": [770, 1477],
  "7": [852, 1209],
  "8": [852, 1336],
  "9": [852, 1477],
  "*": [941, 1209],
  "0": [941, 1336],
  "#": [941, 1477],
};

let sharedCtx: AudioContext | null = null;

function getAudioContext(): AudioContext | null {
  if (typeof window === "undefined") return null;
  if (!sharedCtx) {
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return null;
    sharedCtx = new AudioCtx();
  }
  if (sharedCtx.state === "suspended") {
    sharedCtx.resume().catch(() => {});
  }
  return sharedCtx;
}

export function playDtmfTone(digit: string, durationMs = 140): void {
  const freqs = DTMF_FREQS[digit];
  if (!freqs) return;
  const ctx = getAudioContext();
  if (!ctx) return;

  const now = ctx.currentTime;
  const gain = ctx.createGain();
  gain.gain.setValueAtTime(0.001, now);
  gain.gain.exponentialRampToValueAtTime(0.08, now + 0.01);
  gain.gain.exponentialRampToValueAtTime(0.0001, now + durationMs / 1000);
  gain.connect(ctx.destination);

  for (const freq of freqs) {
    const osc = ctx.createOscillator();
    osc.type = "sine";
    osc.frequency.setValueAtTime(freq, now);
    osc.connect(gain);
    osc.start(now);
    osc.stop(now + durationMs / 1000 + 0.02);
  }
}

export function playRingbackChime(): void {
  const ctx = getAudioContext();
  if (!ctx) return;

  const now = ctx.currentTime;
  const gain = ctx.createGain();
  gain.gain.setValueAtTime(0.001, now);
  gain.gain.exponentialRampToValueAtTime(0.045, now + 0.04);
  gain.gain.setValueAtTime(0.045, now + 0.55);
  gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.7);
  gain.connect(ctx.destination);

  for (const freq of [440, 480]) {
    const osc = ctx.createOscillator();
    osc.type = "sine";
    osc.frequency.setValueAtTime(freq, now);
    osc.connect(gain);
    osc.start(now);
    osc.stop(now + 0.72);
  }
}

export function playHangupTone(): void {
  const ctx = getAudioContext();
  if (!ctx) return;

  const now = ctx.currentTime;
  [
    [520, 0.0],
    [400, 0.11],
  ].forEach(([freq, offset]) => {
    const osc = ctx.createOscillator();
    const g = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(freq, now + offset);
    g.gain.setValueAtTime(0.001, now + offset);
    g.gain.exponentialRampToValueAtTime(0.06, now + offset + 0.015);
    g.gain.exponentialRampToValueAtTime(0.0001, now + offset + 0.1);
    osc.connect(g);
    g.connect(ctx.destination);
    osc.start(now + offset);
    osc.stop(now + offset + 0.11);
  });
}

// ---------------------------------------------------------------------------
// Upbeat Lounge / Bossa Jazz Hold Music (~116 BPM)
// Warm Rhodes EP syncopated comping + 4-beat walking bass + soft brushed hi-hat
// ---------------------------------------------------------------------------

interface JazzBar {
  bassLine: number[];
  notes: number[];
  melody: [number, number][]; // [freq, beatOffset]
}

const JAZZ_PROGRESSION: JazzBar[] = [
  // Dm9
  {
    bassLine: [73.42, 87.31, 110.0, 98.0],
    notes: [261.63, 329.63, 349.23, 440.0],
    melody: [
      [523.25, 0.0],
      [659.25, 0.75],
      [587.33, 1.5],
      [523.25, 2.5],
    ],
  },
  // G13
  {
    bassLine: [98.0, 123.47, 146.83, 130.81],
    notes: [246.94, 329.63, 349.23, 440.0],
    melody: [
      [493.88, 0.0],
      [587.33, 0.75],
      [659.25, 1.75],
      [523.25, 2.75],
    ],
  },
  // Cmaj9
  {
    bassLine: [65.41, 82.41, 98.0, 123.47],
    notes: [246.94, 293.66, 329.63, 392.0],
    melody: [
      [587.33, 0.0],
      [523.25, 1.0],
      [493.88, 2.0],
      [392.0, 3.0],
    ],
  },
  // A7#5
  {
    bassLine: [110.0, 98.0, 87.31, 82.41],
    notes: [277.18, 311.13, 392.0, 440.0],
    melody: [
      [440.0, 0.0],
      [523.25, 1.0],
      [493.88, 2.0],
      [440.0, 3.0],
    ],
  },
];

let jazzIntervalId: ReturnType<typeof setInterval> | null = null;
let jazzMasterGain: GainNode | null = null;
let jazzChordIndex = 0;

function triggerBrushTick(ctx: AudioContext, dest: AudioNode, at: number, loud: boolean): void {
  const len = Math.floor(ctx.sampleRate * 0.035);
  const buffer = ctx.createBuffer(1, len, ctx.sampleRate);
  const data = buffer.getChannelData(0);
  for (let i = 0; i < len; i++) {
    data[i] = (Math.random() * 2 - 1) * Math.exp(-i / (len * 0.35));
  }
  const src = ctx.createBufferSource();
  src.buffer = buffer;

  const hp = ctx.createBiquadFilter();
  hp.type = "highpass";
  hp.frequency.setValueAtTime(5200, at);

  const g = ctx.createGain();
  g.gain.setValueAtTime(loud ? 0.055 : 0.025, at);
  g.gain.exponentialRampToValueAtTime(0.0001, at + 0.035);

  src.connect(hp);
  hp.connect(g);
  g.connect(dest);
  src.start(at);
}

function playRhodesBar(ctx: AudioContext, dest: AudioNode, bar: JazzBar): void {
  const now = ctx.currentTime;
  const beat = 0.36; // ~166ms eighth / ~116 BPM upbeat lounge feel (1.44s per 4-beat bar)

  // 4-beat walking bass + gentle brushed swing hi-hat
  bar.bassLine.forEach((bassFreq, b) => {
    const t = now + b * beat;
    const osc = ctx.createOscillator();
    const g = ctx.createGain();
    osc.type = "triangle";
    osc.frequency.setValueAtTime(bassFreq, t);
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(0.18, t + 0.02);
    g.gain.exponentialRampToValueAtTime(0.0001, t + beat * 0.92);
    osc.connect(g);
    g.connect(dest);
    osc.start(t);
    osc.stop(t + beat);

    // Swing brush on beat + off-beat skip
    triggerBrushTick(ctx, dest, t, b === 1 || b === 3);
    if (b === 1 || b === 3) {
      triggerBrushTick(ctx, dest, t + beat * 0.66, false);
    }
  });

  // Syncopated Rhodes chord stabs (beat 1 & beat 2.5 — classic bossa/lounge comping)
  [0, beat * 1.5, beat * 3].forEach((offset, stabIdx) => {
    const dur = stabIdx === 1 ? beat * 1.2 : beat * 0.85;
    bar.notes.forEach((freq, idx) => {
      const start = now + offset + idx * 0.015;
      const osc = ctx.createOscillator();
      const tine = ctx.createOscillator();
      const g = ctx.createGain();
      const tineG = ctx.createGain();

      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, start);
      tine.type = "triangle";
      tine.frequency.setValueAtTime(freq * 2, start);

      tineG.gain.setValueAtTime(0.14, start);
      tineG.gain.exponentialRampToValueAtTime(0.001, start + 0.22);

      g.gain.setValueAtTime(0.0001, start);
      g.gain.exponentialRampToValueAtTime(0.085, start + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, start + dur);

      osc.connect(g);
      tine.connect(tineG);
      tineG.connect(g);
      g.connect(dest);

      osc.start(start);
      tine.start(start);
      osc.stop(start + dur + 0.02);
      tine.stop(start + 0.25);
    });
  });

  // Lively melodic top notes
  bar.melody.forEach(([freq, beatOffset]) => {
    const start = now + beatOffset * beat;
    const osc = ctx.createOscillator();
    const g = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(freq, start);
    g.gain.setValueAtTime(0.0001, start);
    g.gain.exponentialRampToValueAtTime(0.055, start + 0.02);
    g.gain.exponentialRampToValueAtTime(0.0001, start + beat * 0.8);
    osc.connect(g);
    g.connect(dest);
    osc.start(start);
    osc.stop(start + beat * 0.85);
  });
}

export function startHoldJazz(): void {
  if (jazzIntervalId !== null) return;
  const ctx = getAudioContext();
  if (!ctx) return;

  const filter = ctx.createBiquadFilter();
  filter.type = "lowpass";
  filter.frequency.setValueAtTime(2400, ctx.currentTime);

  const master = ctx.createGain();
  master.gain.setValueAtTime(0.001, ctx.currentTime);
  master.gain.linearRampToValueAtTime(0.35, ctx.currentTime + 0.35);

  filter.connect(master);
  master.connect(ctx.destination);
  jazzMasterGain = master;
  jazzChordIndex = 0;

  const playNext = () => {
    if (!sharedCtx || !jazzMasterGain) return;
    playRhodesBar(sharedCtx, filter, JAZZ_PROGRESSION[jazzChordIndex % JAZZ_PROGRESSION.length]);
    jazzChordIndex += 1;
  };

  playNext();
  jazzIntervalId = setInterval(playNext, 1440);
}

export function stopHoldJazz(): void {
  if (jazzIntervalId !== null) {
    clearInterval(jazzIntervalId);
    jazzIntervalId = null;
  }
  if (jazzMasterGain && sharedCtx) {
    const now = sharedCtx.currentTime;
    try {
      jazzMasterGain.gain.cancelScheduledValues(now);
      jazzMasterGain.gain.setValueAtTime(Math.max(0.001, jazzMasterGain.gain.value), now);
      jazzMasterGain.gain.exponentialRampToValueAtTime(0.0001, now + 0.35);
    } catch {
      // ignore if audio context already closed
    }
    jazzMasterGain = null;
  }
}
