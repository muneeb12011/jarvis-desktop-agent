//! Jarvis audio front end: noise suppression (RNNoise), voice activity detection and a near-field gate that
//! keeps the speaker's own voice and drops quieter, more distant voices before speech-to-text.
//!
//! One call per clip. The clip is resampled to 48 kHz (RNNoise's rate), cut into 10 ms frames, denoised, and
//! each frame is marked "near speech" when RNNoise hears a voice AND the frame is loud like the user's own
//! voice (within `near_db` of their learned level) AND clearly above the room's noise floor. The result is
//! trimmed to the near speech, everything else is turned down, and it goes back to the input sample rate.
//! State (the user's learned level) lives in Python, so this crate is stateless and easy to test.

use nnnoiseless::DenoiseState;

const RATE: u32 = 48_000;
const FRAME: usize = DenoiseState::FRAME_SIZE; // 480 samples = 10 ms at 48 kHz
const FRAME_MS: f32 = 10.0;

#[derive(Clone, Debug)]
pub struct Params {
    /// The user's usual speaking level in dBFS (learned by the caller); None = use this clip's own level.
    pub user_level_db: Option<f32>,
    /// Speech this many dB quieter than the user's level is treated as someone else / far away.
    pub near_db: f32,
    /// A near frame must be this many dB above the clip's noise floor.
    pub snr_db: f32,
    /// RNNoise speech probability needed for a frame to count as voice.
    pub vad_threshold: f32,
    /// Near speech needed for the clip to be kept at all.
    pub min_speech_ms: f32,
    /// Absolute floor: a frame quieter than this is never near speech.
    pub min_db: f32,
    /// Gain for frames that are not near speech (0.1 = -20 dB).
    pub duck: f32,
    /// Send denoised sound on (true) or the original sound, gated (false).
    pub denoise: bool,
}

impl Default for Params {
    fn default() -> Self {
        Params {
            user_level_db: None,
            near_db: 14.0,
            snr_db: 10.0,
            vad_threshold: 0.6,
            min_speech_ms: 200.0,
            min_db: -48.0,
            duck: 0.1,
            denoise: true,
        }
    }
}

#[derive(Clone, Debug, Default)]
pub struct Outcome {
    pub accepted: bool,
    pub reason: &'static str,
    /// Cleaned audio at the input sample rate, i16 range as f32 (empty when not accepted).
    pub samples: Vec<f32>,
    pub speech_ms: f32,
    pub near_ms: f32,
    pub noise_db: f32,
    /// Level of the near speech (90th percentile, dBFS); what the caller should learn from.
    pub level_db: f32,
    /// Level of all speech in the clip (90th percentile, dBFS).
    pub speech_level_db: f32,
}

fn db(frame: &[f32]) -> f32 {
    let e: f64 = frame.iter().map(|&s| (s as f64) * (s as f64)).sum::<f64>() / frame.len().max(1) as f64;
    (20.0 * ((e.sqrt() / 32768.0).max(1e-9)).log10()) as f32
}

fn percentile(values: &[f32], p: f32) -> f32 {
    if values.is_empty() {
        return -120.0;
    }
    let mut v = values.to_vec();
    v.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let i = ((v.len() - 1) as f32 * p).round() as usize;
    v[i.min(v.len() - 1)]
}

/// Linear resampling; speech is band-limited by the browser's 16 kHz capture so this is enough for RNNoise.
pub fn resample(x: &[f32], from: u32, to: u32) -> Vec<f32> {
    if from == to || x.is_empty() {
        return x.to_vec();
    }
    let n = ((x.len() as u64 * to as u64) / from as u64) as usize;
    let step = from as f64 / to as f64;
    let mut out = Vec::with_capacity(n);
    if to < from {
        // Downsampling: average over each output sample's span (a box low-pass) to avoid aliasing.
        for i in 0..n {
            let a = (i as f64 * step) as usize;
            let b = (((i + 1) as f64 * step) as usize).clamp(a + 1, x.len());
            let s: f32 = x[a.min(x.len() - 1)..b].iter().sum();
            out.push(s / (b - a.min(x.len() - 1)).max(1) as f32);
        }
    } else {
        for i in 0..n {
            let t = i as f64 * step;
            let a = t as usize;
            let f = (t - a as f64) as f32;
            let s0 = x[a.min(x.len() - 1)];
            let s1 = x[(a + 1).min(x.len() - 1)];
            out.push(s0 + (s1 - s0) * f);
        }
    }
    out
}

/// Clean one clip. `samples` are mono, in i16 range (-32768..32767) as f32, at `rate` Hz.
pub fn process(samples: &[f32], rate: u32, p: &Params) -> Outcome {
    let x48 = resample(samples, rate, RATE);
    let frames = x48.len() / FRAME;
    if frames < 5 {
        return Outcome { reason: "too_short", ..Default::default() };
    }

    let mut st = DenoiseState::new();
    let mut den = vec![0.0f32; frames * FRAME];
    let mut vad = vec![0.0f32; frames];
    let mut in_db = vec![0.0f32; frames];
    for f in 0..frames {
        let src = &x48[f * FRAME..(f + 1) * FRAME];
        vad[f] = st.process_frame(&mut den[f * FRAME..(f + 1) * FRAME], src);
        in_db[f] = db(src);
    }

    let noise_db = percentile(&in_db, 0.15);
    let speech: Vec<bool> = vad.iter().map(|&v| v >= p.vad_threshold).collect();
    let speech_levels: Vec<f32> = (0..frames).filter(|&f| speech[f]).map(|f| in_db[f]).collect();
    let speech_level_db = percentile(&speech_levels, 0.9);
    let speech_ms = speech_levels.len() as f32 * FRAME_MS;
    let reference = p.user_level_db.unwrap_or(speech_level_db);

    let near: Vec<bool> = (0..frames)
        .map(|f| {
            speech[f]
                && in_db[f] >= p.min_db
                && in_db[f] >= noise_db + p.snr_db
                && in_db[f] >= reference - p.near_db
        })
        .collect();
    let near_levels: Vec<f32> = (0..frames).filter(|&f| near[f]).map(|f| in_db[f]).collect();
    let near_ms = near_levels.len() as f32 * FRAME_MS;
    let level_db = percentile(&near_levels, 0.9);

    let mut out = Outcome { speech_ms, near_ms, noise_db, level_db, speech_level_db, ..Default::default() };
    if speech_ms < p.min_speech_ms {
        out.reason = "no_speech";
        return out;
    }
    if near_ms < p.min_speech_ms {
        out.reason = "far_speech";
        return out;
    }

    // Keep word edges: a near frame opens the gate for 150 ms around it (RNNoise's VAD lags onsets a little).
    const HOLD: usize = 15;
    let mut open = vec![false; frames];
    for f in (0..frames).filter(|&f| near[f]) {
        for g in open.iter_mut().take((f + HOLD + 1).min(frames)).skip(f.saturating_sub(HOLD)) {
            *g = true;
        }
    }
    let first = open.iter().position(|&o| o).unwrap_or(0);
    let last = open.iter().rposition(|&o| o).unwrap_or(frames - 1);

    let src = if p.denoise { &den } else { &x48 };
    let mut y = Vec::with_capacity((last + 1 - first) * FRAME);
    let mut gain = if open[first] { 1.0 } else { p.duck };
    for f in first..=last {
        let target = if open[f] { 1.0 } else { p.duck };
        let step = (target - gain) / FRAME as f32; // ramp across the frame so gain changes never click
        for &s in &src[f * FRAME..(f + 1) * FRAME] {
            gain += step;
            y.push(s * gain);
        }
        gain = target;
    }
    out.samples = resample(&y, RATE, rate);
    out.accepted = true;
    out.reason = "ok";
    out
}

#[cfg(feature = "python")]
mod py {
    use pyo3::prelude::*;
    use pyo3::types::{PyBytes, PyDict};

    /// process(pcm16le: bytes, rate: int, user_level_db: float | None = None, near_db=14.0, snr_db=10.0,
    ///         vad_threshold=0.6, min_speech_ms=200.0, denoise=True) -> dict
    /// Returns {"accepted", "reason", "pcm" (bytes, 16-bit mono at rate), "speech_ms", "near_ms",
    ///          "noise_db", "level_db", "speech_level_db"}.
    #[pyfunction]
    #[pyo3(signature = (pcm, rate, user_level_db=None, near_db=14.0, snr_db=10.0, vad_threshold=0.6,
                        min_speech_ms=200.0, denoise=true))]
    #[allow(clippy::too_many_arguments)]
    fn process<'py>(
        py: Python<'py>,
        pcm: &[u8],
        rate: u32,
        user_level_db: Option<f32>,
        near_db: f32,
        snr_db: f32,
        vad_threshold: f32,
        min_speech_ms: f32,
        denoise: bool,
    ) -> PyResult<Bound<'py, PyDict>> {
        if rate == 0 {
            return Err(pyo3::exceptions::PyValueError::new_err("rate must be > 0"));
        }
        let samples: Vec<f32> = pcm.chunks_exact(2).map(|b| i16::from_le_bytes([b[0], b[1]]) as f32).collect();
        let params = super::Params {
            user_level_db,
            near_db,
            snr_db,
            vad_threshold,
            min_speech_ms,
            denoise,
            ..Default::default()
        };
        let o = py.allow_threads(|| super::process(&samples, rate, &params));
        let mut bytes = Vec::with_capacity(o.samples.len() * 2);
        for s in &o.samples {
            bytes.extend_from_slice(&(s.round().clamp(-32768.0, 32767.0) as i16).to_le_bytes());
        }
        let d = PyDict::new(py);
        d.set_item("accepted", o.accepted)?;
        d.set_item("reason", o.reason)?;
        d.set_item("pcm", PyBytes::new(py, &bytes))?;
        d.set_item("speech_ms", o.speech_ms)?;
        d.set_item("near_ms", o.near_ms)?;
        d.set_item("noise_db", o.noise_db)?;
        d.set_item("level_db", o.level_db)?;
        d.set_item("speech_level_db", o.speech_level_db)?;
        Ok(d)
    }

    #[pymodule]
    fn jarvis_audio(m: &Bound<'_, PyModule>) -> PyResult<()> {
        m.add_function(wrap_pyfunction!(process, m)?)?;
        m.add("__version__", env!("CARGO_PKG_VERSION"))?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resample_round_trip_keeps_length_and_shape() {
        let x: Vec<f32> = (0..1600).map(|i| (i as f32 * 0.05).sin() * 1000.0).collect();
        let up = resample(&x, 16_000, 48_000);
        assert_eq!(up.len(), 4800);
        let back = resample(&up, 48_000, 16_000);
        assert_eq!(back.len(), 1600);
        let err: f32 = x.iter().zip(&back).skip(2).map(|(a, b)| (a - b).abs()).fold(0.0, f32::max);
        assert!(err < 60.0, "round trip error {err}");
    }

    #[test]
    fn silence_is_dropped() {
        let o = process(&vec![0.0; 16_000], 16_000, &Params::default());
        assert!(!o.accepted);
        assert_eq!(o.samples.len(), 0);
    }

    #[test]
    fn short_clip_is_dropped() {
        let o = process(&vec![100.0; 100], 16_000, &Params::default());
        assert!(!o.accepted);
        assert_eq!(o.reason, "too_short");
    }

    #[test]
    fn steady_noise_is_dropped() {
        let mut seed = 1u32;
        let noise: Vec<f32> = (0..32_000)
            .map(|_| {
                seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                ((seed >> 16) as f32 / 65536.0 - 0.5) * 3000.0
            })
            .collect();
        let o = process(&noise, 16_000, &Params::default());
        assert!(!o.accepted, "noise accepted: {o:?}");
    }
}
