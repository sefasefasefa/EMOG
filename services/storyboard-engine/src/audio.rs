use std::fmt;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

use crate::config::Config;

const MASTER_SAMPLE_RATE: u32 = 44_100;
const PIPER_MODEL: &str = "tr_TR-dfki-medium.onnx";
static TEMP_COUNTER: AtomicU64 = AtomicU64::new(0);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TtsEngine {
    Piper,
    Sapi,
    None,
}

impl fmt::Display for TtsEngine {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::Piper => "piper",
            Self::Sapi => "sapi",
            Self::None => "none",
        })
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct TtsClip {
    pub text: String,
    pub start: f32,
    pub duration: f32,
}

#[derive(Debug, thiserror::Error)]
pub enum AudioError {
    #[error("TTS engine {engine} failed: {detail}")]
    TtsFailed { engine: TtsEngine, detail: String },
    #[error("no TTS engine is available for the requested narration")]
    NoEngine,
}

pub(crate) fn available_engines_in(
    config: &Config,
    path_var: Option<&str>,
    windows: bool,
) -> Vec<TtsEngine> {
    let mut engines = Vec::new();
    let piper_exe = config.piper_dir.join("piper.exe");
    let piper_model = config.piper_dir.join("models").join(PIPER_MODEL);
    if piper_exe.is_file() && piper_model.is_file() {
        engines.push(TtsEngine::Piper);
    }

    if windows && path_has_file(path_var, "powershell.exe", ';') {
        engines.push(TtsEngine::Sapi);
    }
    engines
}

pub fn available_engines(config: &Config) -> Vec<TtsEngine> {
    available_engines_in(config, std::env::var("PATH").ok().as_deref(), cfg!(windows))
}

pub fn synthesize(clips: &[TtsClip], config: &Config) -> Result<(Vec<u8>, TtsEngine), AudioError> {
    if clips.is_empty() {
        return Err(AudioError::NoEngine);
    }

    let engines = available_engines(config);
    if engines.is_empty() {
        return Err(AudioError::NoEngine);
    }
    synthesize_with(clips, config, &engines)
}

pub(crate) fn synthesize_with(
    clips: &[TtsClip],
    config: &Config,
    engines: &[TtsEngine],
) -> Result<(Vec<u8>, TtsEngine), AudioError> {
    synthesize_using(clips, engines, |engine, clip| match engine {
        TtsEngine::Piper => run_piper(config, &clip.text),
        TtsEngine::Sapi => run_sapi(&clip.text),
        TtsEngine::None => Err("none is a fallback label, not a real TTS engine".to_owned()),
    })
}

fn synthesize_using<F>(
    clips: &[TtsClip],
    engines: &[TtsEngine],
    mut synthesize_clip: F,
) -> Result<(Vec<u8>, TtsEngine), AudioError>
where
    F: FnMut(TtsEngine, &TtsClip) -> Result<Vec<u8>, String>,
{
    if clips.is_empty() {
        return Err(AudioError::NoEngine);
    }
    if engines.is_empty() {
        return Ok((build_master_wav(clips, &[]), TtsEngine::None));
    }

    let mut diagnostics = Vec::new();
    for engine in engines {
        match render_clips(clips, *engine, &mut synthesize_clip) {
            Ok(rendered) => {
                return Ok((build_master_wav(clips, &rendered), *engine));
            }
            Err(detail) => {
                let detail = if detail.trim().is_empty() {
                    "unknown engine error".to_owned()
                } else {
                    detail
                };
                diagnostics.push(format!("{engine}: {detail}"));
            }
        }
    }

    Err(AudioError::TtsFailed {
        engine: *engines.last().expect("non-empty engine list was checked"),
        detail: diagnostics.join(" | "),
    })
}

fn render_clips<F>(
    clips: &[TtsClip],
    engine: TtsEngine,
    synthesize_clip: &mut F,
) -> Result<Vec<Vec<i16>>, String>
where
    F: FnMut(TtsEngine, &TtsClip) -> Result<Vec<u8>, String>,
{
    let mut rendered = Vec::with_capacity(clips.len());
    for (index, clip) in clips.iter().enumerate() {
        let bytes =
            synthesize_clip(engine, clip).map_err(|detail| format!("clip {index}: {detail}"))?;
        let (sample_rate, samples) = parse_wav_pcm16_mono(&bytes)
            .ok_or_else(|| format!("clip {index}: output is not valid mono 16-bit PCM WAV"))?;
        if samples.is_empty() || samples.iter().all(|sample| *sample == 0) {
            return Err(format!("clip {index}: {engine} produced silent PCM output"));
        }
        rendered.push(resample_linear(&samples, sample_rate));
    }
    Ok(rendered)
}

fn run_piper(config: &Config, text: &str) -> Result<Vec<u8>, String> {
    let executable = config.piper_dir.join("piper.exe");
    let model = config.piper_dir.join("models").join(PIPER_MODEL);
    if !executable.is_file() {
        return Err(format!(
            "Piper executable does not exist: {}",
            executable.display()
        ));
    }
    if !model.is_file() {
        return Err(format!("Piper model does not exist: {}", model.display()));
    }

    let temp = TempAudioDir::new()?;
    let wav_path = temp.path.join("piper.wav");
    let mut child = Command::new(&executable)
        .arg("--model")
        .arg(&model)
        .arg("--output_file")
        .arg(&wav_path)
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|error| format!("could not start Piper: {error}"))?;

    let mut stdin = child
        .stdin
        .take()
        .ok_or_else(|| "Piper stdin was not available".to_owned())?;
    if let Err(error) = stdin.write_all(text.as_bytes()) {
        let _ = child.kill();
        let _ = child.wait();
        return Err(format!("could not write narration to Piper stdin: {error}"));
    }
    drop(stdin);

    let output = child
        .wait_with_output()
        .map_err(|error| format!("could not wait for Piper: {error}"))?;
    let stderr = String::from_utf8_lossy(&output.stderr);
    if !output.status.success() {
        return Err(format!(
            "Piper exited with {}: {}",
            output.status,
            stderr.trim()
        ));
    }
    read_engine_wav(&wav_path, "Piper", &stderr)
}

fn run_sapi(text: &str) -> Result<Vec<u8>, String> {
    if !cfg!(windows) {
        return Err("SAPI is only available on Windows".to_owned());
    }

    let temp = TempAudioDir::new()?;
    let text_path = temp.path.join("narration.txt");
    let wav_path = temp.path.join("sapi.wav");
    std::fs::write(&text_path, text.as_bytes())
        .map_err(|error| format!("could not write SAPI narration temp file: {error}"))?;

    let wav_literal = powershell_path_literal(&wav_path);
    let text_literal = powershell_path_literal(&text_path);
    let script = format!(
        "$ErrorActionPreference = 'Stop'; \
         Add-Type -AssemblyName System.Speech; \
         $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; \
         $fmt = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(\
             44100, \
             [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, \
             [System.Speech.AudioFormat.AudioChannel]::Mono); \
         $s.SetOutputToWaveFile({wav_literal}, $fmt); \
         try {{ $s.Speak((Get-Content -Raw -Encoding UTF8 -LiteralPath {text_literal})); }} \
         finally {{ $s.Dispose(); }}"
    );

    let output = Command::new("powershell.exe")
        .arg("-NoProfile")
        .arg("-NonInteractive")
        .arg("-ExecutionPolicy")
        .arg("Bypass")
        .arg("-Command")
        .arg(script)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .output()
        .map_err(|error| format!("could not start PowerShell for SAPI: {error}"))?;
    let stderr = String::from_utf8_lossy(&output.stderr);
    if !output.status.success() {
        return Err(format!(
            "SAPI PowerShell exited with {}: {}",
            output.status,
            stderr.trim()
        ));
    }
    read_engine_wav(&wav_path, "SAPI", &stderr)
}

fn read_engine_wav(path: &Path, engine: &str, stderr: &str) -> Result<Vec<u8>, String> {
    if !path.is_file() {
        return Err(format!(
            "{engine} exited successfully but did not create a WAV; diagnostics: {}",
            stderr.trim()
        ));
    }
    let bytes =
        std::fs::read(path).map_err(|error| format!("could not read {engine} WAV: {error}"))?;
    if bytes.len() <= 44 {
        return Err(format!(
            "{engine} WAV contains no PCM payload; diagnostics: {}",
            stderr.trim()
        ));
    }
    Ok(bytes)
}

fn powershell_path_literal(path: &Path) -> String {
    format!("'{}'", path.to_string_lossy().replace('\'', "''"))
}

fn path_has_file(path_var: Option<&str>, file_name: &str, separator: char) -> bool {
    path_var.is_some_and(|value| {
        value
            .split(separator)
            .filter(|directory| !directory.is_empty())
            .any(|directory| Path::new(directory).join(file_name).is_file())
    })
}

fn parse_wav_pcm16_mono(bytes: &[u8]) -> Option<(u32, Vec<i16>)> {
    if bytes.len() < 12 || &bytes[0..4] != b"RIFF" || &bytes[8..12] != b"WAVE" {
        return None;
    }

    let mut offset = 12_usize;
    let mut format = None;
    let mut data = None;
    while offset.checked_add(8)? <= bytes.len() {
        let chunk_id = &bytes[offset..offset + 4];
        let chunk_size =
            u32::from_le_bytes(bytes[offset + 4..offset + 8].try_into().ok()?) as usize;
        let chunk_start = offset + 8;
        let chunk_end = chunk_start.checked_add(chunk_size)?;
        if chunk_end > bytes.len() {
            return None;
        }

        match chunk_id {
            b"fmt " if chunk_size >= 16 => {
                let audio_format =
                    u16::from_le_bytes(bytes[chunk_start..chunk_start + 2].try_into().ok()?);
                let channels =
                    u16::from_le_bytes(bytes[chunk_start + 2..chunk_start + 4].try_into().ok()?);
                let sample_rate =
                    u32::from_le_bytes(bytes[chunk_start + 4..chunk_start + 8].try_into().ok()?);
                let bits_per_sample =
                    u16::from_le_bytes(bytes[chunk_start + 14..chunk_start + 16].try_into().ok()?);
                format = Some((audio_format, channels, sample_rate, bits_per_sample));
            }
            b"data" => data = Some(&bytes[chunk_start..chunk_end]),
            _ => {}
        }

        offset = chunk_end.checked_add(chunk_size & 1)?;
        if offset > bytes.len() {
            return None;
        }
    }

    let (audio_format, channels, sample_rate, bits_per_sample) = format?;
    if audio_format != 1 || channels != 1 || sample_rate == 0 || bits_per_sample != 16 {
        return None;
    }
    let data = data?;
    if data.len() % 2 != 0 {
        return None;
    }
    let samples = data
        .chunks_exact(2)
        .map(|sample| i16::from_le_bytes([sample[0], sample[1]]))
        .collect();
    Some((sample_rate, samples))
}

fn resample_linear(samples: &[i16], input_rate: u32) -> Vec<i16> {
    if input_rate == MASTER_SAMPLE_RATE || samples.is_empty() {
        return samples.to_vec();
    }

    let output_len =
        (samples.len() as f64 * MASTER_SAMPLE_RATE as f64 / input_rate as f64).round() as usize;
    let mut output = Vec::with_capacity(output_len);
    for index in 0..output_len {
        let position = index as f64 * input_rate as f64 / MASTER_SAMPLE_RATE as f64;
        let left = (position.floor() as usize).min(samples.len() - 1);
        let right = (left + 1).min(samples.len() - 1);
        let fraction = position - position.floor();
        let interpolated =
            f64::from(samples[left]) * (1.0 - fraction) + f64::from(samples[right]) * fraction;
        output.push(
            interpolated
                .round()
                .clamp(f64::from(i16::MIN), f64::from(i16::MAX)) as i16,
        );
    }
    output
}

fn build_master_wav(clips: &[TtsClip], rendered: &[Vec<i16>]) -> Vec<u8> {
    let master_len = clips
        .iter()
        .map(|clip| seconds_to_samples_ceil(clip.start + clip.duration))
        .max()
        .unwrap_or(0);
    let mut master = vec![0_i16; master_len];

    for (clip, samples) in clips.iter().zip(rendered) {
        let start = seconds_to_samples_round(clip.start).min(master_len);
        let slot_len = seconds_to_samples_round(clip.duration);
        let copy_len = slot_len.min(samples.len()).min(master_len - start);
        master[start..start + copy_len].copy_from_slice(&samples[..copy_len]);
    }
    master_wav_bytes(&master)
}

fn seconds_to_samples_ceil(seconds: f32) -> usize {
    if !seconds.is_finite() || seconds <= 0.0 {
        return 0;
    }

    let samples = f64::from(seconds) * MASTER_SAMPLE_RATE as f64;
    let nearest = samples.round();
    if (samples - nearest).abs() < 0.001 {
        nearest as usize
    } else {
        samples.ceil() as usize
    }
}

fn seconds_to_samples_round(seconds: f32) -> usize {
    if !seconds.is_finite() || seconds <= 0.0 {
        0
    } else {
        (f64::from(seconds) * MASTER_SAMPLE_RATE as f64).round() as usize
    }
}

fn master_wav_bytes(samples: &[i16]) -> Vec<u8> {
    let data_len = samples.len() * 2;
    let mut bytes = Vec::with_capacity(44 + data_len);
    bytes.extend_from_slice(b"RIFF");
    bytes.extend_from_slice(&(36_u32 + data_len as u32).to_le_bytes());
    bytes.extend_from_slice(b"WAVEfmt ");
    bytes.extend_from_slice(&16_u32.to_le_bytes());
    bytes.extend_from_slice(&1_u16.to_le_bytes());
    bytes.extend_from_slice(&1_u16.to_le_bytes());
    bytes.extend_from_slice(&MASTER_SAMPLE_RATE.to_le_bytes());
    bytes.extend_from_slice(&(MASTER_SAMPLE_RATE * 2).to_le_bytes());
    bytes.extend_from_slice(&2_u16.to_le_bytes());
    bytes.extend_from_slice(&16_u16.to_le_bytes());
    bytes.extend_from_slice(b"data");
    bytes.extend_from_slice(&(data_len as u32).to_le_bytes());
    for sample in samples {
        bytes.extend_from_slice(&sample.to_le_bytes());
    }
    bytes
}

struct TempAudioDir {
    path: PathBuf,
}

impl TempAudioDir {
    fn new() -> Result<Self, String> {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(|error| format!("system clock is before the Unix epoch: {error}"))?
            .as_nanos();
        for _ in 0..16 {
            let counter = TEMP_COUNTER.fetch_add(1, Ordering::Relaxed);
            let path = std::env::temp_dir().join(format!(
                "storyboard-engine-audio-{}-{nanos}-{counter}",
                std::process::id()
            ));
            match std::fs::create_dir(&path) {
                Ok(()) => return Ok(Self { path }),
                Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {}
                Err(error) => {
                    return Err(format!(
                        "could not create audio temp directory {}: {error}",
                        path.display()
                    ));
                }
            }
        }
        Err("could not allocate a unique audio temp directory".to_owned())
    }
}

impl Drop for TempAudioDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.path);
    }
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;

    use super::*;
    use crate::config::test_config;

    fn clip(text: &str, start: f32, duration: f32) -> TtsClip {
        TtsClip {
            text: text.to_owned(),
            start,
            duration,
        }
    }

    fn installed_config() -> Config {
        Config::from_env_with(|_| None)
    }

    fn wav_bytes(sample_rate: u32, samples: &[i16]) -> Vec<u8> {
        let data_len = samples.len() * 2;
        let mut bytes = Vec::with_capacity(44 + data_len);
        bytes.extend_from_slice(b"RIFF");
        bytes.extend_from_slice(&(36 + data_len as u32).to_le_bytes());
        bytes.extend_from_slice(b"WAVEfmt ");
        bytes.extend_from_slice(&16_u32.to_le_bytes());
        bytes.extend_from_slice(&1_u16.to_le_bytes());
        bytes.extend_from_slice(&1_u16.to_le_bytes());
        bytes.extend_from_slice(&sample_rate.to_le_bytes());
        bytes.extend_from_slice(&(sample_rate * 2).to_le_bytes());
        bytes.extend_from_slice(&2_u16.to_le_bytes());
        bytes.extend_from_slice(&16_u16.to_le_bytes());
        bytes.extend_from_slice(b"data");
        bytes.extend_from_slice(&(data_len as u32).to_le_bytes());
        for sample in samples {
            bytes.extend_from_slice(&sample.to_le_bytes());
        }
        bytes
    }

    fn wav_with_metadata_chunks(samples: &[i16]) -> Vec<u8> {
        let data_len = samples.len() * 2;
        let mut bytes = Vec::new();
        bytes.extend_from_slice(b"RIFF");
        bytes.extend_from_slice(&0_u32.to_le_bytes());
        bytes.extend_from_slice(b"WAVE");

        bytes.extend_from_slice(b"fmt ");
        bytes.extend_from_slice(&16_u32.to_le_bytes());
        bytes.extend_from_slice(&1_u16.to_le_bytes());
        bytes.extend_from_slice(&1_u16.to_le_bytes());
        bytes.extend_from_slice(&MASTER_SAMPLE_RATE.to_le_bytes());
        bytes.extend_from_slice(&(MASTER_SAMPLE_RATE * 2).to_le_bytes());
        bytes.extend_from_slice(&2_u16.to_le_bytes());
        bytes.extend_from_slice(&16_u16.to_le_bytes());

        bytes.extend_from_slice(b"LIST");
        bytes.extend_from_slice(&3_u32.to_le_bytes());
        bytes.extend_from_slice(b"abc\0");
        bytes.extend_from_slice(b"fact");
        bytes.extend_from_slice(&4_u32.to_le_bytes());
        bytes.extend_from_slice(&(samples.len() as u32).to_le_bytes());
        bytes.extend_from_slice(b"data");
        bytes.extend_from_slice(&(data_len as u32).to_le_bytes());
        for sample in samples {
            bytes.extend_from_slice(&sample.to_le_bytes());
        }

        let riff_size = (bytes.len() - 8) as u32;
        bytes[4..8].copy_from_slice(&riff_size.to_le_bytes());
        bytes
    }

    fn master_samples(wav: &[u8]) -> Vec<i16> {
        assert_eq!(&wav[0..4], b"RIFF");
        assert_eq!(&wav[8..12], b"WAVE");
        assert_eq!(&wav[12..16], b"fmt ");
        assert_eq!(&wav[36..40], b"data");
        wav[44..]
            .chunks_exact(2)
            .map(|sample| i16::from_le_bytes([sample[0], sample[1]]))
            .collect()
    }

    fn non_silence(samples: &[i16]) -> (i16, usize, f64) {
        let peak = samples
            .iter()
            .map(|sample| sample.saturating_abs())
            .max()
            .unwrap_or(0);
        let non_zero = samples.iter().filter(|sample| **sample != 0).count();
        let rms = if samples.is_empty() {
            0.0
        } else {
            (samples
                .iter()
                .map(|sample| {
                    let value = f64::from(*sample);
                    value * value
                })
                .sum::<f64>()
                / samples.len() as f64)
                .sqrt()
        };
        (peak, non_zero, rms)
    }

    #[test]
    fn no_engine_yields_silent_wav() {
        let cfg = test_config();
        let (wav, engine) = synthesize_with(&[clip("sessiz", 0.0, 0.25)], &cfg, &[]).unwrap();

        assert_eq!(engine, TtsEngine::None);
        assert_eq!(&wav[0..4], b"RIFF");
        let samples = master_samples(&wav);
        assert_eq!(samples.len(), 11_025);
        assert!(samples.iter().all(|sample| *sample == 0));
    }

    #[test]
    fn piper_is_used_when_installed() {
        let cfg = installed_config();
        assert!(
            available_engines(&cfg).contains(&TtsEngine::Piper),
            "Piper must be installed by scripts/setup_piper.ps1 before this test"
        );

        let (wav, engine) = synthesize(
            &[clip(
                "Merhaba dünya. Bu, gerçek Türkçe seslendirme sınamasıdır.",
                0.0,
                4.0,
            )],
            &cfg,
        )
        .unwrap();

        assert_eq!(engine, TtsEngine::Piper);
        let (rate, samples) = parse_wav_pcm16_mono(&wav).unwrap();
        let (peak, non_zero, rms) = non_silence(&samples);
        eprintln!(
            "real Piper master: rate={rate} Hz, frames={}, peak={peak}, non-zero={non_zero} ({:.2}%), RMS={rms:.3}",
            samples.len(),
            100.0 * non_zero as f64 / samples.len() as f64
        );
        assert_eq!(rate, MASTER_SAMPLE_RATE);
        assert!(peak > 0);
        assert!(non_zero > 0);
        assert!(rms > 0.0);
    }

    #[test]
    fn sapi_is_used_when_piper_missing() {
        let cfg = Config {
            piper_dir: PathBuf::from("C:/yok"),
            ..test_config()
        };
        let result = synthesize(&[clip("Türkçe SAPI sınaması", 0.0, 3.0)], &cfg);

        if cfg!(windows) {
            let (wav, engine) = result.unwrap();
            assert_eq!(engine, TtsEngine::Sapi);
            let (rate, samples) = parse_wav_pcm16_mono(&wav).unwrap();
            let (peak, non_zero, rms) = non_silence(&samples);
            eprintln!(
                "real SAPI master: rate={rate} Hz, frames={}, peak={peak}, non-zero={non_zero}, RMS={rms:.3}",
                samples.len()
            );
            assert_eq!(rate, MASTER_SAMPLE_RATE);
            assert!(rms > 0.0);
        } else {
            assert!(matches!(result, Err(AudioError::NoEngine)));
        }
    }

    #[test]
    fn wav_header_is_valid() {
        let cfg = test_config();
        let (wav, _) = synthesize_with(&[clip("başlık", 0.0, 0.1)], &cfg, &[]).unwrap();

        assert_eq!(wav.len(), 44 + 4_410 * 2);
        assert_eq!(&wav[0..4], b"RIFF");
        assert_eq!(
            u32::from_le_bytes(wav[4..8].try_into().unwrap()),
            36 + 8_820
        );
        assert_eq!(&wav[8..12], b"WAVE");
        assert_eq!(&wav[12..16], b"fmt ");
        assert_eq!(u16::from_le_bytes(wav[20..22].try_into().unwrap()), 1);
        assert_eq!(u16::from_le_bytes(wav[22..24].try_into().unwrap()), 1);
        assert_eq!(u32::from_le_bytes(wav[24..28].try_into().unwrap()), 44_100);
        assert_eq!(u32::from_le_bytes(wav[28..32].try_into().unwrap()), 88_200);
        assert_eq!(u16::from_le_bytes(wav[32..34].try_into().unwrap()), 2);
        assert_eq!(u16::from_le_bytes(wav[34..36].try_into().unwrap()), 16);
        assert_eq!(&wav[36..40], b"data");
        assert_eq!(u32::from_le_bytes(wav[40..44].try_into().unwrap()), 8_820);
    }

    #[test]
    fn clips_are_placed_at_their_start_offsets() {
        let clips = [clip("first", 0.0, 0.5), clip("second", 1.0, 0.5)];
        let (wav, engine) = synthesize_using(&clips, &[TtsEngine::Piper], |_, item| {
            let sample = if item.text == "first" { 1_000 } else { 2_000 };
            Ok(wav_bytes(MASTER_SAMPLE_RATE, &vec![sample; 22_050]))
        })
        .unwrap();

        assert_eq!(engine, TtsEngine::Piper);
        let samples = master_samples(&wav);
        assert_eq!(samples.len(), 66_150);
        assert!(samples[..22_050].iter().all(|sample| *sample == 1_000));
        assert!(samples[22_050..44_100].iter().all(|sample| *sample == 0));
        assert!(samples[44_100..].iter().all(|sample| *sample == 2_000));
    }

    #[test]
    fn clip_longer_than_its_slot_is_truncated() {
        let clips = [clip("long", 0.0, 0.05), clip("next", 0.2, 0.1)];
        let (wav, _) = synthesize_using(&clips, &[TtsEngine::Piper], |_, item| {
            if item.text == "long" {
                Ok(wav_bytes(MASTER_SAMPLE_RATE, &vec![1_000; 30_000]))
            } else {
                Ok(wav_bytes(MASTER_SAMPLE_RATE, &vec![2_000; 4_410]))
            }
        })
        .unwrap();

        let samples = master_samples(&wav);
        assert_eq!(samples.len(), 13_230);
        assert!(samples[..2_205].iter().all(|sample| *sample == 1_000));
        assert!(samples[2_205..8_820].iter().all(|sample| *sample == 0));
        assert!(samples[8_820..].iter().all(|sample| *sample == 2_000));
    }

    #[test]
    fn tts_failed_is_reported_when_engine_fails() {
        let cfg = test_config();
        let result = synthesize_with(&[clip("başarısız", 0.0, 1.0)], &cfg, &[TtsEngine::Piper]);

        match result {
            Err(AudioError::TtsFailed { engine, detail }) => {
                assert_eq!(engine, TtsEngine::Piper);
                assert!(!detail.trim().is_empty());
            }
            other => panic!("expected Piper TtsFailed, got {other:?}"),
        }
    }

    #[test]
    fn no_engine_error_for_empty_clips() {
        let result = synthesize(&[], &test_config());
        assert!(matches!(result, Err(AudioError::NoEngine)));
    }

    #[test]
    fn available_engines_reports_piper_when_installed() {
        let engines = available_engines(&installed_config());
        assert_eq!(engines.first(), Some(&TtsEngine::Piper));
        assert!(!engines.contains(&TtsEngine::None));
    }

    #[test]
    fn tts_engine_display_names() {
        assert_eq!(TtsEngine::Piper.to_string(), "piper");
        assert_eq!(TtsEngine::Sapi.to_string(), "sapi");
        assert_eq!(TtsEngine::None.to_string(), "none");
    }

    #[test]
    fn empty_clip_list_produces_no_wav() {
        let result = synthesize_with(&[], &test_config(), &[]);
        assert!(matches!(result, Err(AudioError::NoEngine)));
    }

    #[test]
    fn clip_at_a_different_rate_is_resampled_without_drift() {
        let source: Vec<i16> = (0..11_025).map(|index| (index % 1_000) + 1).collect();
        let source_duration = source.len() as f64 / 22_050.0;
        let (wav, _) = synthesize_using(
            &[clip("resample", 0.0, 0.5)],
            &[TtsEngine::Piper],
            |_, _| Ok(wav_bytes(22_050, &source)),
        )
        .unwrap();

        let samples = master_samples(&wav);
        let master_duration = samples.len() as f64 / MASTER_SAMPLE_RATE as f64;
        let drift_samples = (master_duration - source_duration).abs() * MASTER_SAMPLE_RATE as f64;
        eprintln!(
            "resample drift: source_frames=11025 at 22050 Hz, master_frames={} at 44100 Hz, drift={drift_samples:.6} samples",
            samples.len()
        );
        assert_eq!(samples.len(), 22_050);
        assert!(drift_samples <= 0.5);
        assert_eq!(samples[0], 1);
        assert_eq!(samples[1], 2);
        assert!(samples.iter().any(|sample| *sample != 0));
    }

    #[test]
    fn piper_output_is_not_silent() {
        let result = synthesize_using(&[clip("silent", 0.0, 0.1)], &[TtsEngine::Piper], |_, _| {
            Ok(wav_bytes(22_050, &vec![0; 2_205]))
        });

        match result {
            Err(AudioError::TtsFailed { engine, detail }) => {
                assert_eq!(engine, TtsEngine::Piper);
                assert!(detail.to_lowercase().contains("silent"));
            }
            other => panic!("expected silent Piper output to fail, got {other:?}"),
        }
    }

    #[test]
    fn wav_parser_walks_list_and_fact_chunks() {
        let source = [111, 222, 333];
        let (wav, _) =
            synthesize_using(&[clip("metadata", 0.0, 0.5)], &[TtsEngine::Sapi], |_, _| {
                Ok(wav_with_metadata_chunks(&source))
            })
            .unwrap();

        let samples = master_samples(&wav);
        assert_eq!(&samples[..3], &source);
        assert!(samples[3..].iter().all(|sample| *sample == 0));
    }

    #[test]
    fn available_engines_in_lists_sapi_only_on_windows() {
        let unique = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!(
            "storyboard-audio-path-{}-{unique}",
            std::process::id()
        ));
        std::fs::create_dir(&dir).unwrap();
        let powershell = dir.join("powershell.exe");
        std::fs::write(&powershell, b"test").unwrap();
        let path = dir.to_string_lossy().into_owned();

        let windows = available_engines_in(&test_config(), Some(&path), true);
        let non_windows = available_engines_in(&test_config(), Some(&path), false);

        std::fs::remove_file(powershell).unwrap();
        std::fs::remove_dir(dir).unwrap();
        assert_eq!(windows, vec![TtsEngine::Sapi]);
        assert!(non_windows.is_empty());
    }

    #[test]
    fn silent_piper_falls_through_to_sapi() {
        let (wav, engine) = synthesize_using(
            &[clip("fallback", 0.0, 0.1)],
            &[TtsEngine::Piper, TtsEngine::Sapi],
            |engine, _| match engine {
                TtsEngine::Piper => Ok(wav_bytes(22_050, &vec![0; 2_205])),
                TtsEngine::Sapi => Ok(wav_bytes(MASTER_SAMPLE_RATE, &vec![700; 4_410])),
                TtsEngine::None => unreachable!(),
            },
        )
        .unwrap();

        assert_eq!(engine, TtsEngine::Sapi);
        assert!(master_samples(&wav).iter().all(|sample| *sample == 700));
    }

    #[test]
    fn explicit_empty_engine_list_is_deterministic() {
        let clips = [clip("determinism", 0.1, 0.2)];
        let first = synthesize_with(&clips, &test_config(), &[]).unwrap();
        let second = synthesize_with(&clips, &test_config(), &[]).unwrap();
        assert_eq!(first, second);
    }

    #[test]
    fn real_piper_wav_has_expected_format_and_non_silent_pcm() {
        let bytes = run_piper(
            &installed_config(),
            "Piper gerçek ses üretiyor mu? İstanbul, Ankara, İzmir.",
        )
        .unwrap();
        let (rate, samples) = parse_wav_pcm16_mono(&bytes).unwrap();
        let (peak, non_zero, rms) = non_silence(&samples);
        eprintln!(
            "real Piper source: rate={rate} Hz, frames={}, duration={:.6}s, peak={peak}, non-zero={non_zero} ({:.2}%), RMS={rms:.3}",
            samples.len(),
            samples.len() as f64 / rate as f64,
            100.0 * non_zero as f64 / samples.len() as f64
        );
        assert_eq!(rate, 22_050);
        assert!(peak > 0);
        assert!(non_zero > samples.len() / 2);
        assert!(rms > 0.0);
    }

    #[test]
    fn all_engine_failures_include_combined_diagnostics() {
        let result = synthesize_using(
            &[clip("diagnostics", 0.0, 0.1)],
            &[TtsEngine::Piper, TtsEngine::Sapi],
            |engine, _| Err(format!("{engine} diagnostic")),
        );

        match result {
            Err(AudioError::TtsFailed { engine, detail }) => {
                assert_eq!(engine, TtsEngine::Sapi);
                assert!(detail.contains("piper diagnostic"));
                assert!(detail.contains("sapi diagnostic"));
            }
            other => panic!("expected combined TtsFailed, got {other:?}"),
        }
    }
}
