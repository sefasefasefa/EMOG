use std::path::Path;
use std::process::Command;
use thiserror::Error;

#[derive(Debug, Error)]
pub enum EncodeError {
    #[error("ffmpeg not found at {0}")]
    FfmpegMissing(PathBuf),
    #[error("ffmpeg failed with exit code {code:?}: {stderr}")]
    FfmpegFailed { code: Option<i32>, stderr: String },
}

use std::path::PathBuf;

/// Encodes PNG frames from `frames_dir` into an MP4 video at `out_path` using ffmpeg.
/// The frames must be named with zero-padded 6-digit numbers (e.g., 000000.png, 000001.png).
pub fn encode_video(
    frames_dir: &Path,
    fps: u32,
    out_path: &Path,
    ffmpeg: &Path,
) -> Result<(), EncodeError> {
    if !ffmpeg.exists() || !ffmpeg.is_file() {
        return Err(EncodeError::FfmpegMissing(ffmpeg.to_path_buf()));
    }

    let input_pattern = frames_dir.join("%06d.png");
    let output = Command::new(ffmpeg)
        .args([
            "-y",
            "-framerate",
            &fps.to_string(),
            "-i",
            input_pattern.to_str().unwrap(),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            out_path.to_str().unwrap(),
        ])
        .output()
        .map_err(|e| EncodeError::FfmpegFailed {
            code: None,
            stderr: e.to_string(),
        })?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr).to_string();
        let truncated = if stderr.len() > 4096 {
            stderr[stderr.len() - 4096..].to_string()
        } else {
            stderr
        };
        return Err(EncodeError::FfmpegFailed {
            code: output.status.code(),
            stderr: truncated,
        });
    }

    Ok(())
}

/// Muxes an audio WAV file into an existing video MP4, producing a new MP4 at `out_path`.
/// Uses `-c:v copy` to avoid re-encoding the video stream.
pub fn mux_audio(
    video: &Path,
    wav: &Path,
    out_path: &Path,
    ffmpeg: &Path,
) -> Result<(), EncodeError> {
    if !ffmpeg.exists() || !ffmpeg.is_file() {
        return Err(EncodeError::FfmpegMissing(ffmpeg.to_path_buf()));
    }

    let output = Command::new(ffmpeg)
        .args([
            "-y",
            "-i",
            video.to_str().unwrap(),
            "-i",
            wav.to_str().unwrap(),
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-shortest",
            out_path.to_str().unwrap(),
        ])
        .output()
        .map_err(|e| EncodeError::FfmpegFailed {
            code: None,
            stderr: e.to_string(),
        })?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr).to_string();
        let truncated = if stderr.len() > 4096 {
            stderr[stderr.len() - 4096..].to_string()
        } else {
            stderr
        };
        return Err(EncodeError::FfmpegFailed {
            code: output.status.code(),
            stderr: truncated,
        });
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::path::PathBuf;

    fn temp_dir(test_name: &str) -> PathBuf {
        let unique = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .expect("system clock must be after the Unix epoch")
            .as_nanos();
        let dir = std::env::temp_dir().join(format!(
            "storyboard-engine-{test_name}-{}-{unique}",
            std::process::id()
        ));
        fs::create_dir(&dir).expect("test temp directory must be created");
        dir
    }

    /// Helper to resolve ffmpeg path following the same priority as production:
    /// 1. EMOG_STORYBOARD_FFMPEG env var (authoritative: if set and missing -> None, no fallback)
    /// 2. Config::ffmpeg_path()
    /// 3. Known packaged binary location
    fn resolve_ffmpeg_for_test() -> Option<PathBuf> {
        // Step 1: Check EMOG_STORYBOARD_FFMPEG (authoritative)
        if let Ok(env_path) = std::env::var("EMOG_STORYBOARD_FFMPEG") {
            let path = PathBuf::from(&env_path);
            if path.exists() && path.is_file() {
                return Some(path);
            } else {
                eprintln!(
                    "EMOG_STORYBOARD_FFMPEG is set to '{}' but file does not exist or is not a file. \
                    Per authoritative-path rule, no fallback to PATH or derived paths.",
                    env_path
                );
                return None;
            }
        }

        // Step 2: Config::ffmpeg_path()
        let config = crate::config::Config::from_env();
        if let Some(path) = config.ffmpeg_path() {
            return Some(path);
        }

        // Step 3: Known packaged binary
        let packaged = PathBuf::from(
            r"C:\Users\Administrator\Desktop\emog\.venv\Lib\site-packages\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v9.0.2.exe",
        );
        if packaged.exists() && packaged.is_file() {
            return Some(packaged);
        }

        None
    }

    /// Test helper that returns ffmpeg path or fails the test with a clear message.
    fn get_ffmpeg_or_fail() -> PathBuf {
        match resolve_ffmpeg_for_test() {
            Some(path) => path,
            None => {
                let searched = vec![
                    "1. EMOG_STORYBOARD_FFMPEG environment variable (authoritative)",
                    "2. Config::ffmpeg_path() (PATH scan + derived crate-location path)",
                    r#"3. Packaged binary: C:\Users\Administrator\Desktop\emog\.venv\Lib\site-packages\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v9.0.2.exe"#,
                ];
                eprintln!("ffmpeg not found. Searched paths:\n{}", searched.join("\n"));
                eprintln!("To provide ffmpeg, either:");
                eprintln!("  - Set EMOG_STORYBOARD_FFMPEG to a valid ffmpeg executable path");
                eprintln!("  - Ensure ffmpeg is on PATH");
                eprintln!("  - Install the imageio_ffmpeg Python package in the expected location");
                panic!("ffmpeg not found - test cannot run (this is a hard failure, not a skip)");
            }
        }
    }

    fn write_png_frames(dir: &Path, count: usize) {
        use image::{ImageBuffer, Rgb};
        for i in 0..count {
            let frame_path = dir.join(format!("{:06}.png", i));
            // Create a valid 2x2 PNG using the image crate (even dimensions for libx264)
            let mut img: ImageBuffer<Rgb<u8>, Vec<u8>> = ImageBuffer::new(2, 2);
            // Fill with a color that varies per frame so they're not identical
            let color_val = (i * 50) as u8;
            for pixel in img.pixels_mut() {
                *pixel = Rgb([color_val, 0, 255 - color_val]);
            }
            img.save(&frame_path).expect("Failed to write PNG frame");
        }
    }

    fn write_wav_file(path: &Path) {
        // Write a minimal valid WAV file: 44-byte RIFF/WAVE header + a few 16-bit PCM samples at 44.1 kHz mono
        let sample_rate: u32 = 44100;
        let channels: u16 = 1;
        let bits_per_sample: u16 = 16;
        let byte_rate = sample_rate * channels as u32 * bits_per_sample as u32 / 8;
        let block_align = channels * bits_per_sample / 8;
        let num_samples: u32 = 4410; // 0.1 seconds
        let data_size = num_samples * channels as u32 * bits_per_sample as u32 / 8;
        let file_size = 36 + data_size;

        let mut wav = Vec::with_capacity(44 + data_size as usize);
        // RIFF header
        wav.extend_from_slice(b"RIFF");
        wav.extend_from_slice(&file_size.to_le_bytes());
        wav.extend_from_slice(b"WAVE");
        // fmt chunk
        wav.extend_from_slice(b"fmt ");
        wav.extend_from_slice(&16u32.to_le_bytes()); // chunk size
        wav.extend_from_slice(&1u16.to_le_bytes()); // PCM format
        wav.extend_from_slice(&channels.to_le_bytes());
        wav.extend_from_slice(&sample_rate.to_le_bytes());
        wav.extend_from_slice(&byte_rate.to_le_bytes());
        wav.extend_from_slice(&block_align.to_le_bytes());
        wav.extend_from_slice(&bits_per_sample.to_le_bytes());
        // data chunk
        wav.extend_from_slice(b"data");
        wav.extend_from_slice(&data_size.to_le_bytes());
        // PCM samples (silence = zeros)
        wav.extend(vec![0u8; data_size as usize]);

        fs::write(path, &wav).expect("Failed to write WAV file");
    }

    fn verify_mp4_playable(ffmpeg: &Path, mp4_path: &Path) -> bool {
        let output = Command::new(ffmpeg)
            .args([
                "-v",
                "error",
                "-i",
                mp4_path.to_str().unwrap(),
                "-f",
                "null",
                "-",
            ])
            .output()
            .expect("Failed to run ffmpeg verification");
        output.status.success()
    }

    fn get_mp4_streams(ffmpeg: &Path, mp4_path: &Path) -> Vec<String> {
        // This ffmpeg build doesn't support -show_entries, so parse stderr from -i
        // Don't use -v error as it suppresses stream info
        let output = Command::new(ffmpeg)
            .args(["-i", mp4_path.to_str().unwrap()])
            .output()
            .expect("Failed to run ffmpeg stream inspection");
        let stderr = String::from_utf8_lossy(&output.stderr);
        stderr
            .lines()
            .filter_map(|line| {
                let line = line.trim();
                if line.starts_with("Stream #") && line.contains(": Video:") {
                    Some("video".to_string())
                } else if line.starts_with("Stream #") && line.contains(": Audio:") {
                    Some("audio".to_string())
                } else {
                    None
                }
            })
            .collect()
    }

    #[test]
    fn encode_writes_playable_mp4() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("encode-writes-playable-mp4");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");

        // Write more frames for a longer video (at least 1 second = 30 frames)
        write_png_frames(&frames_dir, 30);

        let out_path = temp_dir.join("output.mp4");
        let result = encode_video(&frames_dir, 30, &out_path, &ffmpeg);
        assert!(result.is_ok(), "encode_video failed: {:?}", result.err());

        // Verify output exists and is > 1000 bytes
        let metadata = fs::metadata(&out_path).expect("output file should exist");
        assert!(
            metadata.len() > 1000,
            "output mp4 should be > 1000 bytes, got {}",
            metadata.len()
        );

        // Verify playable with ffmpeg
        assert!(
            verify_mp4_playable(&ffmpeg, &out_path),
            "output mp4 is not playable"
        );

        // Verify streams
        let streams = get_mp4_streams(&ffmpeg, &out_path);
        assert!(
            streams.contains(&"video".to_string()),
            "video stream missing, streams: {:?}",
            streams
        );
    }

    #[test]
    fn missing_ffmpeg_is_reported() {
        let bad_ffmpeg = PathBuf::from("C:/yok/ffmpeg.exe");
        let temp_dir = temp_dir("missing-ffmpeg-reported");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        write_png_frames(&frames_dir, 1);

        let out_path = temp_dir.join("output.mp4");
        let result = encode_video(&frames_dir, 30, &out_path, &bad_ffmpeg);

        assert!(
            matches!(result, Err(EncodeError::FfmpegMissing(_))),
            "Expected FfmpegMissing, got {:?}",
            result
        );
    }

    #[test]
    fn missing_ffmpeg_does_not_write_output() {
        let bad_ffmpeg = PathBuf::from("C:/yok/ffmpeg.exe");
        let temp_dir = temp_dir("missing-ffmpeg-no-output");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        write_png_frames(&frames_dir, 1);

        let out_path = temp_dir.join("output.mp4");
        let result = encode_video(&frames_dir, 30, &out_path, &bad_ffmpeg);

        assert!(matches!(result, Err(EncodeError::FfmpegMissing(_))));
        assert!(
            !out_path.exists(),
            "output file must not exist on FfmpegMissing"
        );
    }

    #[test]
    fn encode_failure_reports_ffmpeg_stderr() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("encode-failure-stderr");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        // Don't write any frames - ffmpeg should fail

        let out_path = temp_dir.join("output.mp4");
        let result = encode_video(&frames_dir, 30, &out_path, &ffmpeg);

        assert!(
            matches!(result, Err(EncodeError::FfmpegFailed { code: Some(_), ref stderr }) if !stderr.is_empty()),
            "Expected FfmpegFailed with non-empty stderr, got {:?}",
            result
        );
    }

    #[test]
    fn mux_audio_writes_playable_mp4() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("mux-audio-playable");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        write_png_frames(&frames_dir, 3);

        let video_path = temp_dir.join("video.mp4");
        encode_video(&frames_dir, 30, &video_path, &ffmpeg).expect("encode_video failed");

        let wav_path = temp_dir.join("audio.wav");
        write_wav_file(&wav_path);

        let out_path = temp_dir.join("output_with_audio.mp4");
        let result = mux_audio(&video_path, &wav_path, &out_path, &ffmpeg);
        assert!(result.is_ok(), "mux_audio failed: {:?}", result.err());

        // Verify output exists
        assert!(out_path.exists(), "output mp4 should exist");

        // Verify playable
        assert!(
            verify_mp4_playable(&ffmpeg, &out_path),
            "output mp4 is not playable"
        );

        // Verify both video and audio streams present
        let streams = get_mp4_streams(&ffmpeg, &out_path);
        assert!(
            streams.contains(&"video".to_string()),
            "video stream missing, streams: {:?}",
            streams
        );
        assert!(
            streams.contains(&"audio".to_string()),
            "audio stream missing, streams: {:?}",
            streams
        );
    }

    #[test]
    fn encode_uses_six_digit_frame_names() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir_a = temp_dir("encode-six-digit-names");
        let frames_dir = temp_dir_a.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");

        // Write frames with correct 6-digit names
        write_png_frames(&frames_dir, 3);

        // Verify the files exist with correct names
        for i in 0..3 {
            let frame_path = frames_dir.join(format!("{:06}.png", i));
            assert!(frame_path.exists(), "frame {:06}.png should exist", i);
        }

        let out_path = temp_dir_a.join("output.mp4");
        let result = encode_video(&frames_dir, 30, &out_path, &ffmpeg);
        assert!(
            result.is_ok(),
            "encode_video with 6-digit names failed: {:?}",
            result.err()
        );

        // Now test that 1-based naming (1.png, 2.png, 3.png) would fail
        let temp_dir_b = temp_dir("encode-one-based-names");
        let frames_dir2 = temp_dir_b.join("frames");
        fs::create_dir(&frames_dir2).expect("frames dir 2");

        // Write frames with 1-based names (no zero padding)
        use image::{ImageBuffer, Rgb};
        for i in 1..=3 {
            let frame_path = frames_dir2.join(format!("{}.png", i));
            let mut img: ImageBuffer<Rgb<u8>, Vec<u8>> = ImageBuffer::new(2, 2);
            let color_val = (i * 50) as u8;
            for pixel in img.pixels_mut() {
                *pixel = Rgb([color_val, 0, 255 - color_val]);
            }
            img.save(&frame_path).expect("Failed to write PNG frame");
        }

        let out_path2 = temp_dir_b.join("output.mp4");
        let result2 = encode_video(&frames_dir2, 30, &out_path2, &ffmpeg);
        // Should fail because ffmpeg expects %06d.png pattern
        assert!(
            result2.is_err(),
            "encode_video with 1-based names should fail, but succeeded"
        );
    }
}
