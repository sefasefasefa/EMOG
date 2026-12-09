use std::fs;
use std::sync::Arc;

use crate::api::AppState;
use crate::audio::{synthesize, TtsClip};
use crate::config::Config;
use crate::encode::{encode_video, mux_audio};
use crate::job::JobStore;
use crate::render::{render_frame, RenderConfig};
use crate::schema::Storyboard;
use crate::timeline::build_timeline;

const MEASUREMENT_CAP_SECONDS: f32 = 120.0;

/// The storyboard's natural duration in seconds (sum of scene durations).
pub(crate) fn natural_seconds(storyboard: &Storyboard) -> f64 {
    storyboard
        .scenes
        .iter()
        .map(|scene| f64::from(scene.duration))
        .sum()
}

/// The authoritative frame count for a storyboard at a given fps.
pub(crate) fn total_frames(storyboard: &Storyboard, fps: u32) -> usize {
    (natural_seconds(storyboard) * f64::from(fps)).ceil() as usize
}

#[derive(Debug)]
pub struct NarrationPlan {
    pub clips: Vec<TtsClip>,
    pub measured_durations: Vec<f32>,
    pub truncated: bool,
}

struct WavData<'a> {
    sample_rate: u32,
    pcm: &'a [u8],
}

/// Measure speech by finding the last non-zero PCM sample in a RIFF/WAVE file.
pub fn measure_speech_seconds(wav: &[u8]) -> Result<f32, String> {
    let data = parse_wav_pcm16_mono(wav)?;
    let last_non_zero = data
        .pcm
        .chunks_exact(2)
        .rposition(|sample| sample != [0, 0]);
    Ok(last_non_zero.map_or(0.0, |index| (index + 1) as f32 / data.sample_rate as f32))
}

/// Measure and schedule all narration without modifying the TTS module.
///
/// Each clip is synthesized once with a generous cap for measurement. The
/// caller synthesizes the returned clips again to create the final master WAV.
pub fn prepare_narration(
    storyboard: &Storyboard,
    fps: u32,
    total_frames: usize,
    config: &Config,
) -> Result<Option<NarrationPlan>, String> {
    if !storyboard.audio.tts {
        return Ok(None);
    }
    if fps == 0 || total_frames == 0 {
        return Err("narration requires a non-zero frame rate and frame count".to_owned());
    }

    let slots = build_timeline(storyboard, fps, total_frames);
    let video_duration = total_frames as f64 / f64::from(fps);
    let mut clips = Vec::new();
    let mut measured_durations = Vec::new();
    let mut cursor = 0.0_f64;
    let mut truncated = false;

    for (scene_index, scene) in storyboard.scenes.iter().enumerate() {
        for (beat_index, beat) in scene.beats.iter().enumerate() {
            if !matches!(beat.kind.as_str(), "dialogue" | "narration")
                || beat.text.trim().is_empty()
            {
                continue;
            }
            let first_frame = slots
                .iter()
                .position(|slot| {
                    slot.scene_index == scene_index && slot.beat_index == Some(beat_index)
                })
                .ok_or_else(|| {
                    format!(
                        "narration beat scenes[{scene_index}].beats[{beat_index}] has no timeline frame; increase fps"
                    )
                })?;
            let timeline_start = first_frame as f64 / f64::from(fps);
            let start = seconds_at_least(timeline_start.max(cursor));

            let measurement_clip = TtsClip {
                text: beat.text.clone(),
                start: 0.0,
                duration: MEASUREMENT_CAP_SECONDS,
            };
            let (wav, _) = synthesize(&[measurement_clip], config).map_err(|error| {
                format!(
                    "narration measurement failed for scenes[{scene_index}].beats[{beat_index}]: {error}"
                )
            })?;
            let data = parse_wav_pcm16_mono(&wav)?;
            let speech_samples = data
                .pcm
                .chunks_exact(2)
                .rposition(|sample| sample != [0, 0])
                .map_or(0, |index| index + 1);
            let measured_seconds = speech_samples as f64 / f64::from(data.sample_rate);
            let duration = seconds_at_least(measured_seconds);
            let cap_samples =
                (f64::from(MEASUREMENT_CAP_SECONDS) * f64::from(data.sample_rate)) as usize;
            if speech_samples >= cap_samples {
                truncated = true;
            }
            if f64::from(start) + measured_seconds > video_duration {
                truncated = true;
            }

            clips.push(TtsClip {
                text: beat.text.clone(),
                start,
                duration,
            });
            measured_durations.push(measured_seconds as f32);
            cursor = f64::from(start) + f64::from(duration);
        }
    }

    if clips.is_empty() {
        return Ok(None);
    }

    // Extend only the silent tail of the final clip. This makes the master WAV
    // at least as long as the video, so mux_audio's -shortest cannot cut video.
    let last = clips.last_mut().expect("non-empty clips were checked");
    let last_end = f64::from(last.start) + f64::from(last.duration);
    if last_end < video_duration {
        last.duration = seconds_at_least(video_duration - f64::from(last.start));
    }

    Ok(Some(NarrationPlan {
        clips,
        measured_durations,
        truncated,
    }))
}

/// Run a render without holding a job-store lock across an await point.
///
/// The store is an explicit argument because the original `AppState` is kept
/// source-compatible with the existing binary's config-only constructor.
pub async fn run_render(
    state: AppState,
    jobs: Arc<JobStore>,
    job_id: String,
    storyboard: Storyboard,
    fps: u32,
    width: u32,
    height: u32,
) {
    let blocking_id = job_id.clone();
    let blocking_jobs = jobs.clone();
    let result = tokio::task::spawn_blocking(move || {
        render_blocking(
            &state,
            &blocking_jobs,
            &blocking_id,
            storyboard,
            fps,
            width,
            height,
        )
    })
    .await;

    match result {
        Ok(Ok(())) => {}
        Ok(Err(message)) => mark_failed(&jobs, &job_id, message),
        Err(error) => mark_failed(&jobs, &job_id, format!("render task failed: {error}")),
    }
}

fn mark_failed(jobs: &JobStore, job_id: &str, message: String) {
    let job_dir = std::env::temp_dir()
        .join("storyboard-engine-jobs")
        .join(job_id);
    let normalized_dir = job_dir
        .to_string_lossy()
        .replace('\\', "/")
        .to_ascii_lowercase();
    let normalized_message = message.replace('\\', "/").to_ascii_lowercase();
    let message = if normalized_message.contains(&normalized_dir) {
        tracing::warn!(job_id, details = %message, "render failed with filesystem details");
        "render failed while accessing the job output directory".to_owned()
    } else {
        message
    };
    jobs.update(job_id, |job| {
        job.status = "failed".to_owned();
        job.error = Some(message);
        job.output = None;
        job.manifest = None;
    });
}

fn render_blocking(
    state: &AppState,
    jobs: &JobStore,
    job_id: &str,
    storyboard: Storyboard,
    fps: u32,
    width: u32,
    height: u32,
) -> Result<(), String> {
    if !jobs.update(job_id, |job| {
        job.status = "running".to_owned();
        job.progress = 10;
        job.error = None;
    }) {
        return Err("render job disappeared before rendering started".to_owned());
    }

    let config = &state.config;
    let ffmpeg = config
        .ffmpeg_path()
        .ok_or_else(|| "ffmpeg not found; configure EMOG_STORYBOARD_FFMPEG".to_owned())?;
    let total_frames = total_frames(&storyboard, fps);
    if total_frames == 0 {
        return Err("render requires at least one frame".to_owned());
    }
    let slots = build_timeline(&storyboard, fps, total_frames);
    if slots.len() != total_frames {
        return Err("timeline did not produce the required frame count".to_owned());
    }

    let job_dir = std::env::temp_dir()
        .join("storyboard-engine-jobs")
        .join(job_id);
    let frames_dir = job_dir.join("frames");
    fs::create_dir_all(&frames_dir).map_err(|error| {
        format!(
            "could not create frame directory {}: {error}",
            frames_dir.display()
        )
    })?;

    // `Config.font` -> `RenderConfig.font_path`: the same concept has two names.
    // Task 6 recorded this mismatch as Minor; renaming either module is out of scope.
    let render_config = RenderConfig {
        width,
        height,
        fps,
        font_path: config.font.clone(),
    };
    for (index, slot) in slots.iter().enumerate() {
        let png = render_frame(&storyboard, slot, &render_config)
            .map_err(|error| format!("could not render frame {index}: {error}"))?;
        let path = frames_dir.join(format!("{index:06}.png"));
        fs::write(&path, png)
            .map_err(|error| format!("could not write frame {}: {error}", path.display()))?;
    }
    jobs.update(job_id, |job| job.progress = 60);

    let video_path = job_dir.join("silent-video.mp4");
    encode_video(&frames_dir, fps, &video_path, &ffmpeg)
        .map_err(|error| format!("video encoding failed: {error}"))?;

    let narration = prepare_narration(&storyboard, fps, total_frames, config)?;
    let (out_path, audio) = if let Some(plan) = narration {
        tracing::info!(
            job_id,
            measured_durations = ?plan.measured_durations,
            "narration measured before final synthesis"
        );
        let (wav, engine) = synthesize(&plan.clips, config)
            .map_err(|error| format!("final narration synthesis failed: {error}"))?;
        let wav_duration = wav_duration_seconds(&wav)?;
        let video_duration = total_frames as f64 / f64::from(fps);
        if wav_duration + f64::EPSILON < video_duration {
            return Err(format!(
                "master WAV is shorter than the video ({wav_duration:.6}s < {video_duration:.6}s)"
            ));
        }
        let wav_path = job_dir.join("narration.wav");
        fs::write(&wav_path, wav)
            .map_err(|error| format!("could not write narration WAV: {error}"))?;
        jobs.update(job_id, |job| job.progress = 85);

        let out_path = job_dir.join("output.mp4");
        mux_audio(&video_path, &wav_path, &out_path, &ffmpeg)
            .map_err(|error| format!("audio/video mux failed: {error}"))?;
        (
            out_path,
            serde_json::json!({
                "engine": engine.to_string(),
                "enabled": true,
                "truncated": plan.truncated,
            }),
        )
    } else {
        jobs.update(job_id, |job| job.progress = 85);
        (
            video_path,
            serde_json::json!({"engine": "none", "enabled": false, "truncated": false}),
        )
    };

    if !out_path.is_file() {
        return Err(format!(
            "render completed without creating the output file {}",
            out_path.display()
        ));
    }
    let manifest = serde_json::json!({
        "renderer": "storyboard-2d",
        "fps": fps,
        "frames": total_frames,
        "duration": total_frames as f64 / f64::from(fps),
        "audio": audio,
        "storyboard": serde_json::to_value(&storyboard)
            .map_err(|error| format!("could not serialize storyboard manifest: {error}"))?,
    });
    jobs.update(job_id, |job| {
        job.status = "completed".to_owned();
        job.progress = 100;
        job.error = None;
        job.output = Some(out_path);
        job.manifest = Some(manifest);
    });
    Ok(())
}

/// Convert a measured duration to f32 without rounding below the measurement.
///
/// `ceil()` is insufficient: it rounds in f64, and the subsequent f32 cast can
/// still round down. The audio builder truncates `(duration * sample_rate)` to
/// a sample count, so such a downward conversion can lose the final sample and
/// cut off the end of a sentence. Advancing by one f32 ULP when the cast rounds
/// down keeps the declared duration at or above the measured duration and its
/// sample count intact. A cast beyond the f32 range can produce infinity, so
/// clamp that case and never advance f32::MAX to a non-finite value.
fn seconds_at_least(seconds: f64) -> f32 {
    if !seconds.is_finite() || seconds <= 0.0 {
        return 0.0;
    }
    let value = seconds as f32;
    if !value.is_finite() {
        return f32::MAX;
    }
    if f64::from(value) < seconds {
        let next = f32::from_bits(value.to_bits() + 1);
        if next.is_finite() {
            next
        } else {
            value
        }
    } else {
        value
    }
}

fn wav_duration_seconds(wav: &[u8]) -> Result<f64, String> {
    let data = parse_wav_pcm16_mono(wav)?;
    Ok((data.pcm.len() / 2) as f64 / f64::from(data.sample_rate))
}

// `audio::parse_wav_pcm16_mono` is private (audio.rs:291) and `audio.rs` must not
// be modified by this task, so the parser is mirrored here. Keep the validation
// strictness identical to audio.rs:325-335 (byte_rate / block_align consistency);
// otherwise measurement would accept a WAV that the final synthesis rejects.
fn parse_wav_pcm16_mono(bytes: &[u8]) -> Result<WavData<'_>, String> {
    if bytes.len() < 12 || &bytes[..4] != b"RIFF" || &bytes[8..12] != b"WAVE" {
        return Err("invalid RIFF/WAVE header".to_owned());
    }
    let mut offset = 12_usize;
    let mut format = None;
    let mut data = None;
    while offset.checked_add(8).is_some_and(|end| end <= bytes.len()) {
        let chunk_id = &bytes[offset..offset + 4];
        let chunk_size =
            u32::from_le_bytes(bytes[offset + 4..offset + 8].try_into().unwrap()) as usize;
        let start = offset + 8;
        let end = start
            .checked_add(chunk_size)
            .ok_or_else(|| "WAV chunk size overflow".to_owned())?;
        if end > bytes.len() {
            return Err("truncated WAV chunk".to_owned());
        }
        match chunk_id {
            b"fmt " if chunk_size >= 16 => {
                let audio_format = u16::from_le_bytes(bytes[start..start + 2].try_into().unwrap());
                let channels = u16::from_le_bytes(bytes[start + 2..start + 4].try_into().unwrap());
                let sample_rate =
                    u32::from_le_bytes(bytes[start + 4..start + 8].try_into().unwrap());
                let byte_rate =
                    u32::from_le_bytes(bytes[start + 8..start + 12].try_into().unwrap());
                let block_align =
                    u16::from_le_bytes(bytes[start + 12..start + 14].try_into().unwrap());
                let bits_per_sample =
                    u16::from_le_bytes(bytes[start + 14..start + 16].try_into().unwrap());
                if audio_format != 1 || channels != 1 || bits_per_sample != 16 || sample_rate == 0 {
                    return Err(
                        "WAV must be mono 16-bit PCM with a non-zero sample rate".to_owned()
                    );
                }
                // Match audio.rs:325-335: reject internally inconsistent fmt chunks.
                let expected_byte_rate = sample_rate
                    .checked_mul(channels as u32)
                    .and_then(|value| value.checked_mul(bits_per_sample as u32))
                    .and_then(|value| value.checked_div(8))
                    .ok_or_else(|| "WAV fmt chunk overflows".to_owned())?;
                let expected_block_align = channels
                    .checked_mul(bits_per_sample)
                    .and_then(|value| value.checked_div(8))
                    .ok_or_else(|| "WAV fmt chunk overflows".to_owned())?;
                if byte_rate != expected_byte_rate || block_align != expected_block_align {
                    return Err("WAV format is internally inconsistent".to_owned());
                }
                format = Some(sample_rate);
            }
            b"fmt " => return Err("truncated WAV fmt chunk".to_owned()),
            b"data" if data.is_some() => {
                return Err("WAV contains multiple data chunks".to_owned());
            }
            b"data" => data = Some(&bytes[start..end]),
            _ => {}
        }
        offset = end
            .checked_add(chunk_size & 1)
            .ok_or_else(|| "WAV padding overflow".to_owned())?;
    }
    let sample_rate = format.ok_or_else(|| "WAV fmt chunk is missing".to_owned())?;
    let pcm = data.ok_or_else(|| "WAV data chunk is missing".to_owned())?;
    if pcm.len() % 2 != 0 {
        return Err("WAV PCM data has an odd byte count".to_owned());
    }
    Ok(WavData { sample_rate, pcm })
}

#[cfg(test)]
mod tests {
    use super::{mark_failed, seconds_at_least};
    use crate::job::{JobStore, RenderJob};

    #[test]
    fn seconds_at_least_preserves_samples_and_stays_finite() {
        for seconds in [
            f64::MIN_POSITIVE,
            0.1,
            1.0,
            1.000_000_000_000_000_2,
            16_777_217.0,
            f64::from(f32::MAX),
        ] {
            let rounded = seconds_at_least(seconds);
            assert!(
                f64::from(rounded) >= seconds,
                "{rounded:?} must not be below {seconds:?}"
            );
        }

        let sample_rate = 48_000_f64;
        let speech_samples = 12_345_usize;
        let measured = speech_samples as f64 / sample_rate;
        let duration = seconds_at_least(measured);
        assert!((f64::from(duration) * sample_rate) as usize >= speech_samples);

        let extreme = seconds_at_least(f64::MAX);
        assert!(
            extreme.is_finite(),
            "seconds_at_least(f64::MAX) produced {extreme}"
        );
        assert_eq!(extreme, f32::MAX);
    }

    #[test]
    fn seconds_at_least_maps_invalid_inputs_to_zero() {
        for seconds in [f64::INFINITY, f64::NEG_INFINITY, f64::NAN, 0.0, -1.0] {
            assert_eq!(seconds_at_least(seconds), 0.0, "input: {seconds}");
        }
    }

    #[test]
    fn failed_job_errors_never_expose_the_output_path() {
        let jobs = JobStore::new();
        let job_id = "path-redaction-test";
        jobs.insert(RenderJob {
            id: job_id.to_owned(),
            status: "running".to_owned(),
            progress: 60,
            error: None,
            output: None,
            manifest: None,
        });
        let job_dir = std::env::temp_dir()
            .join("storyboard-engine-jobs")
            .join(job_id);
        let output = job_dir.join("output.mp4");

        mark_failed(
            &jobs,
            job_id,
            format!("video encoding failed: {}", output.display()),
        );

        let job = jobs.get(job_id).unwrap();
        let error = job.error.unwrap();
        assert!(!error.contains(job_dir.to_string_lossy().as_ref()));
        assert!(!error.contains(output.to_string_lossy().as_ref()));
        assert!(!error.trim().is_empty());
        assert_eq!(job.status, "failed");
    }
}
