//! Packet loss concealment for the samples the SIP line hands the modem.
//!
//! BinModem's SIP line fills a packet that never arrived with G.711 silence,
//! deliberately ("concealment is silence, and silence is a fault": see
//! `sip::jitter`). That is the honest choice for a line-quality instrument.
//! For a V.23 call it is fatal: the modem ends the call the moment its
//! receiver stops believing in the far carrier, and the 75 bit/s backward
//! channel's receiver gives up as soon as its level halves, which a 20 ms
//! hole does. One lost RTP packet on a LAN hangs the Minitel up.
//!
//! This does what a softphone does instead: while the call is connected, a
//! run of exact digital zeros (which a live analogue line carrying a carrier
//! never produces) is replaced by a continuation of what was heard just
//! before it -- the last whole period of the signal, repeated, so a steady
//! tone carries on with no phase jump. At 75 bit/s a 20 ms hole is a
//! fraction of one bit, so the character in flight usually survives too.
//!
//! Only holes up to `MAX_HOLE` are filled. A longer silence is passed on as
//! it is, so a caller who has really gone is still seen to go.

/// Longest hole filled, in seconds.
const MAX_HOLE: f64 = 0.2;
/// Zeros in a row before they are taken as a hole, not a zero crossing.
const MIN_RUN: usize = 6;
/// History kept, in seconds: enough for the longest period searched.
const HISTORY: f64 = 0.03;
/// The line must have had at least this RMS before a hole is filled.
const LIVE_RMS: f64 = 1e-3;
/// How long the resampler's fade into a hole lasts: the period is taken
/// from before it.
const RAMP_SECONDS: f64 = 0.003;

#[derive(Debug)]
pub struct Concealer {
    fs: f64,
    history: Vec<f32>,
    /// Zeros seen in a row, and how many of them were already passed on
    /// unfilled (at the start of a run, before it was long enough to judge).
    zero_run: usize,
    filling: bool,
    filled_in_hole: usize,
    period: Vec<f32>,
    pos: usize,
    ramp: usize,
    pub filled_samples: u64,
    pub holes: u64,
}

impl Concealer {
    pub fn new(fs: f64) -> Self {
        Self {
            fs,
            history: Vec::with_capacity((fs * HISTORY) as usize + 1),
            zero_run: 0,
            filling: false,
            filled_in_hole: 0,
            period: Vec::new(),
            pos: 0,
            ramp: 0,
            filled_samples: 0,
            holes: 0,
        }
    }

    #[allow(dead_code)] // not used by replay-call, which shares this file
    pub fn reset_counts(&mut self) {
        self.filled_samples = 0;
        self.holes = 0;
    }

    /// Process a block in place. `active` false passes it through untouched
    /// (and keeps the history fresh).
    pub fn process(&mut self, block: &mut [f32], active: bool) {
        let max_hole = (MAX_HOLE * self.fs) as usize;
        for i in 0..block.len() {
            let s = block[i];
            let zero = s == 0.0;
            if !zero {
                self.zero_run = 0;
                self.filling = false;
                self.push_history(s);
                continue;
            }
            self.zero_run += 1;
            if !active {
                self.push_history(s);
                continue;
            }
            if !self.filling {
                // Is this the start of a hole? Look ahead in the block; at
                // its end, judge by what has been seen so far.
                let ahead = block[i..].iter().take(MIN_RUN).take_while(|x| **x == 0.0).count();
                let at_end = i + ahead == block.len();
                let hole = self.zero_run >= MIN_RUN || ahead >= MIN_RUN || (at_end && self.zero_run + ahead - 1 >= 2);
                if hole && self.live() {
                    self.filling = true;
                    self.filled_in_hole = 0;
                    self.holes += 1;
                    self.choose_period();
                } else {
                    self.push_history(s);
                    continue;
                }
            }
            if self.filled_in_hole >= max_hole || self.period.is_empty() {
                // Too long to be a lost packet: let the silence through.
                self.push_history(s);
                continue;
            }
            // The period was taken `RAMP` samples before the hole: offset by
            // that much so the repeat carries on in phase.
            let v = self.period[(self.pos + self.ramp) % self.period.len()];
            self.pos += 1;
            block[i] = v;
            self.filled_in_hole += 1;
            self.filled_samples += 1;
            // Not pushed to history: the next hole repeats real audio.
        }
    }

    fn push_history(&mut self, s: f32) {
        let cap = (self.fs * HISTORY) as usize;
        if self.history.len() >= cap {
            self.history.remove(0);
        }
        self.history.push(s);
    }

    fn live(&self) -> bool {
        if self.history.len() < self.history.capacity() / 2 {
            return false;
        }
        let rms = (self.history.iter().map(|x| f64::from(*x) * f64::from(*x)).sum::<f64>() / self.history.len() as f64)
            .sqrt();
        rms > LIVE_RMS
    }

    /// A whole period of the signal from just before the hole, by
    /// autocorrelation over the lags of 250 Hz to 2500 Hz, which covers both
    /// V.23 channels.
    ///
    /// The SIP line resamples 8 kHz to 16 kHz, so a hole does not start with
    /// a clean step to zero: the last few milliseconds before it fade out
    /// through the resampler's filter. A period copied from the fade would
    /// fill the hole at a fraction of the level, which the modem reads as the
    /// carrier going. So the period is taken from `RAMP` samples earlier.
    fn choose_period(&mut self) {
        self.ramp = (RAMP_SECONDS * self.fs) as usize;
        let full = self.history.len();
        let h = &self.history[..full.saturating_sub(self.ramp)];
        let n = h.len();
        let min_lag = (self.fs / 2500.0) as usize;
        let max_lag = ((self.fs / 250.0) as usize).min(n / 2);
        let mut best = (0usize, f64::MIN);
        for lag in min_lag..=max_lag {
            let mut num = 0.0;
            let mut e1 = 0.0;
            let mut e2 = 0.0;
            for k in 0..lag.max(n / 3) {
                if k + lag >= n {
                    break;
                }
                let a = f64::from(h[n - 1 - k]);
                let b = f64::from(h[n - 1 - k - lag]);
                num += a * b;
                e1 += a * a;
                e2 += b * b;
            }
            let score = num / (e1 * e2).sqrt().max(1e-12);
            if score > best.1 {
                best = (lag, score);
            }
        }
        self.period = if best.0 > 0 && n > best.0 { h[n - best.0..].to_vec() } else { Vec::new() };
        self.pos = 0;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_hole_in_a_tone_is_filled_without_a_jump() {
        let fs = 16_000.0;
        let tone = |i: usize| (0.2 * (2.0 * std::f64::consts::PI * 390.0 * i as f64 / fs).sin()) as f32;
        let mut block: Vec<f32> = (0..3200).map(tone).collect();
        for s in &mut block[1600..1920] {
            *s = 0.0; // one 20 ms packet lost
        }
        let mut c = Concealer::new(fs);
        c.process(&mut block, true);
        assert_eq!(c.holes, 1);
        assert_eq!(c.filled_samples, 320);
        let worst = (1..block.len()).map(|i| (block[i] - block[i - 1]).abs()).fold(0.0f32, f32::max);
        let natural = (1..1600).map(|i| (block[i] - block[i - 1]).abs()).fold(0.0f32, f32::max);
        assert!(worst < natural * 1.5, "a step of {worst} against {natural} in the tone itself");
    }

    #[test]
    fn a_long_silence_is_not_hidden() {
        let fs = 16_000.0;
        let mut block: Vec<f32> =
            (0..1600).map(|i| (0.2 * (2.0 * std::f64::consts::PI * 390.0 * i as f64 / fs).sin()) as f32).collect();
        block.extend(std::iter::repeat_n(0.0, 16_000));
        let mut c = Concealer::new(fs);
        c.process(&mut block, true);
        assert_eq!(c.filled_samples, (MAX_HOLE * fs) as u64);
        assert!(block[block.len() - 1000..].iter().all(|s| *s == 0.0));
    }

    #[test]
    fn inactive_passes_through() {
        let mut block = vec![0.1f32; 800];
        block.extend(vec![0.0; 320]);
        let copy = block.clone();
        let mut c = Concealer::new(16_000.0);
        c.process(&mut block, false);
        assert_eq!(block, copy);
    }
}
