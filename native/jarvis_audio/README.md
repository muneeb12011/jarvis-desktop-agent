# jarvis_audio (optional)

A small Rust extension that cleans each spoken clip before Jarvis turns it into words:

1. **Noise suppression**: RNNoise (the `nnnoiseless` port) removes fans, keyboards and hum.
2. **Voice activity detection**: RNNoise's own speech probability, per 10 ms frame.
3. **Near-field gate**: speech only counts when it is loud and close like *your* voice. Jarvis learns
   your speaking level from the clips it accepts; quieter speech from people further away is turned
   down, and a clip with only that kind of speech is dropped before speech-to-text, so it can't
   trigger a command.

Jarvis works without it: if the module isn't installed, `backend/app/audio_front.py` passes audio
through unchanged (the old Python path).

## Build

`setup-jarvis.bat` builds it automatically when Rust is installed, and skips it otherwise. To build
by hand (needs Rust from https://rustup.rs and the Visual Studio C++ Build Tools on Windows):

    backend\venv\Scripts\python.exe -m pip install native\jarvis_audio

Rust unit tests: `cargo test` inside this folder.

## Settings (.env)

- `JARVIS_AUDIO_FRONT=0` turns it off.
- `JARVIS_NEAR_DB` (default 14): how much quieter than your voice speech may be and still count.
  Lower is stricter (other voices are cut sooner); raise it if Jarvis misses you from further away.
- `JARVIS_AUDIO_DENOISE=0` keeps the gate but sends the original (not denoised) sound to speech-to-text.
