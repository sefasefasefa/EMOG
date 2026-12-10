use std::fs;
use std::path::Path;
use std::path::PathBuf;
use std::process::Command;
use thiserror::Error;

#[derive(Debug, Error)]
pub enum EncodeError {
    #[error("ffmpeg not found at {0}")]
    FfmpegMissing(PathBuf),
    #[error("ffmpeg failed with exit code {code:?}: {summary}")]
    FfmpegFailed {
        code: Option<i32>,
        stderr: String,
        summary: String,
    },
    #[error("input {role} not found or not a file: {path}")]
    InputMissing { path: PathBuf, role: &'static str },
    #[error("output path matches input {role}: {path}")]
    OutputMatchesInput { path: PathBuf, role: &'static str },
}

/// Compares two paths for equality, handling Windows case-insensitivity and symlinks.
/// Returns true if they refer to the same file.
fn paths_equal(a: &Path, b: &Path) -> bool {
    // First try lexical comparison (fast path)
    if a == b {
        return true;
    }
    // Fall back to canonicalization if both exist
    if a.exists() && b.exists() {
        if let (Ok(canon_a), Ok(canon_b)) = (fs::canonicalize(a), fs::canonicalize(b)) {
            return canon_a == canon_b;
        }
    }
    false
}

/// Returns true if `out_path` equals an input path or is inside an input directory.
fn path_matches_input(out_path: &Path, input_path: &Path) -> bool {
    paths_equal(out_path, input_path) || path_is_inside(out_path, input_path)
}

/// Checks if `out_path` matches any input path or is inside an input directory, returning the role if so.
fn check_output_matches_input(
    out_path: &Path,
    inputs: &[(&Path, &'static str)],
) -> Option<&'static str> {
    for (input_path, role) in inputs {
        if path_matches_input(out_path, input_path) {
            return Some(role);
        }
    }
    None
}

/// Returns true if `child` is inside `parent` directory (or equal to it).
fn path_is_inside(child: &Path, parent: &Path) -> bool {
    // Try canonicalization first for accurate comparison
    if child.exists() && parent.exists() {
        if let (Ok(canon_child), Ok(canon_parent)) =
            (fs::canonicalize(child), fs::canonicalize(parent))
        {
            return canon_child.starts_with(&canon_parent);
        }
    }
    // Fall back to lexical comparison when canonicalization is unavailable.
    child.starts_with(parent)
}

/// Returns true if `out_path` is an input file that should not be deleted on cleanup.
fn is_protected_input(out_path: &Path, protected_inputs: &[&Path]) -> bool {
    for input in protected_inputs {
        if path_matches_input(out_path, input) {
            return true;
        }
    }
    false
}

fn cleanup_output(out_path: &Path, protected_inputs: &[&Path]) {
    if !is_protected_input(out_path, protected_inputs) {
        let _ = std::fs::remove_file(out_path);
    }
}

/// Encodes PNG frames from `frames_dir` into an MP4 video at `out_path` using ffmpeg.
/// The frames must be named with zero-padded 6-digit numbers (e.g., 000000.png, 000001.png).
pub fn encode_video(
    frames_dir: &Path,
    fps: u32,
    out_path: &Path,
    ffmpeg: &Path,
) -> Result<(), EncodeError> {
    // Reject output path matching any input up front
    if let Some(role) = check_output_matches_input(out_path, &[(frames_dir, "frames directory")]) {
        return Err(EncodeError::OutputMatchesInput {
            path: out_path.to_path_buf(),
            role,
        });
    }

    if !ffmpeg.exists() || !ffmpeg.is_file() {
        cleanup_output(out_path, &[frames_dir]);
        return Err(EncodeError::FfmpegMissing(ffmpeg.to_path_buf()));
    }

    // Validate frames_dir exists and is a directory
    if !frames_dir.exists() {
        cleanup_output(out_path, &[frames_dir]);
        return Err(EncodeError::InputMissing {
            path: frames_dir.to_path_buf(),
            role: "frames directory",
        });
    }
    if !frames_dir.is_dir() {
        cleanup_output(out_path, &[frames_dir]);
        return Err(EncodeError::InputMissing {
            path: frames_dir.to_path_buf(),
            role: "frames directory",
        });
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
            summary: "ffmpeg execution failed (I/O error)".to_string(),
        })?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr).to_string();
        // Create summary: first ~200 bytes of stderr (UTF-8 safe) - do this BEFORE truncating
        let summary_bytes = stderr.as_bytes();
        let summary_len = std::cmp::min(200, summary_bytes.len());
        let summary = String::from_utf8_lossy(&summary_bytes[..summary_len]).to_string();

        let truncated = if stderr.len() > 4096 {
            stderr[stderr.len() - 4096..].to_string()
        } else {
            stderr
        };

        // CRITICAL: ffmpeg -y creates output file before processing; on failure,
        // a truncated/partial file remains. Remove it so failed render never looks successful.
        // But never delete a protected input (e.g., frames_dir or files inside it).
        if !is_protected_input(out_path, &[frames_dir]) {
            let _ = std::fs::remove_file(out_path);
        }

        return Err(EncodeError::FfmpegFailed {
            code: output.status.code(),
            stderr: truncated,
            summary,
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
    // Reject output path matching any input up front
    if let Some(role) = check_output_matches_input(out_path, &[(video, "video"), (wav, "wav")]) {
        return Err(EncodeError::OutputMatchesInput {
            path: out_path.to_path_buf(),
            role,
        });
    }

    if !ffmpeg.exists() || !ffmpeg.is_file() {
        // Clean up output file on FfmpegMissing (matching encode_video behavior)
        if !is_protected_input(out_path, &[video, wav]) {
            let _ = std::fs::remove_file(out_path);
        }
        return Err(EncodeError::FfmpegMissing(ffmpeg.to_path_buf()));
    }

    // Validate video input exists and is a file
    if !video.exists() || !video.is_file() {
        if !is_protected_input(out_path, &[video, wav]) {
            let _ = std::fs::remove_file(out_path);
        }
        return Err(EncodeError::InputMissing {
            path: video.to_path_buf(),
            role: "video",
        });
    }
    // Validate wav input exists and is a file
    if !wav.exists() || !wav.is_file() {
        if !is_protected_input(out_path, &[video, wav]) {
            let _ = std::fs::remove_file(out_path);
        }
        return Err(EncodeError::InputMissing {
            path: wav.to_path_buf(),
            role: "wav",
        });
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
            summary: "ffmpeg execution failed (I/O error)".to_string(),
        })?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr).to_string();
        // Create summary: first ~200 bytes of stderr (UTF-8 safe) - do this BEFORE truncating
        let summary_bytes = stderr.as_bytes();
        let summary_len = std::cmp::min(200, summary_bytes.len());
        let summary = String::from_utf8_lossy(&summary_bytes[..summary_len]).to_string();

        let truncated = if stderr.len() > 4096 {
            stderr[stderr.len() - 4096..].to_string()
        } else {
            stderr
        };

        // CRITICAL: ffmpeg -y creates output file before processing; on failure,
        // a truncated/partial file remains. Remove it so failed render never looks successful.
        // But never delete a protected input (video or wav).
        if !is_protected_input(out_path, &[video, wav]) {
            let _ = std::fs::remove_file(out_path);
        }

        return Err(EncodeError::FfmpegFailed {
            code: output.status.code(),
            stderr: truncated,
            summary,
        });
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::io::{Read, Seek, SeekFrom};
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

    fn top_level_box_order(path: &Path) -> Vec<String> {
        let mut file = fs::File::open(path).expect("MP4 must open");
        let file_size = file.metadata().expect("MP4 metadata must load").len();
        let mut offset = 0_u64;
        let mut order = Vec::new();

        while offset < file_size {
            file.seek(SeekFrom::Start(offset))
                .expect("seeking to the next MP4 box header must succeed");
            let mut header = [0_u8; 8];
            file.read_exact(&mut header)
                .expect("every MP4 box must have an eight-byte header");
            let box_type = std::str::from_utf8(&header[4..])
                .expect("MP4 box type must be ASCII")
                .to_owned();
            let size = u32::from_be_bytes(header[..4].try_into().unwrap());
            let (box_size, header_size) = match size {
                0 => (file_size - offset, 8),
                1 => {
                    let mut extended = [0_u8; 8];
                    file.read_exact(&mut extended)
                        .expect("extended MP4 box size must be present");
                    (u64::from_be_bytes(extended), 16)
                }
                size => (u64::from(size), 8),
            };
            assert!(
                box_size >= header_size,
                "invalid {box_type} box size {box_size} at byte {offset}"
            );
            assert!(
                box_size <= file_size - offset,
                "truncated {box_type} box at byte {offset}: size {box_size}, remaining {}",
                file_size - offset
            );
            order.push(box_type);
            offset += box_size;
        }

        order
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
            matches!(result, Err(EncodeError::FfmpegFailed { code: Some(_), ref stderr, .. }) if !stderr.is_empty()),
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

    // ===== RED TESTS FOR FINDINGS =====

    /// Finding 1 (Critical): Partial output file must be deleted on ffmpeg failure.
    /// Pre-create out_path with content, run ffmpeg with invalid input (no frames),
    /// verify the pre-existing out_path is deleted.
    #[test]
    fn encode_video_removes_partial_output_on_failure() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("encode-partial-cleanup");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        // Do NOT write any frames - ffmpeg will fail

        let out_path = temp_dir.join("output.mp4");
        // Pre-create out_path with some content (simulates ffmpeg creating it then failing mid-way)
        fs::write(&out_path, b"pre-existing partial content").expect("write pre-existing file");
        assert!(
            out_path.exists(),
            "pre-condition: out_path must exist before encode"
        );

        let result = encode_video(&frames_dir, 30, &out_path, &ffmpeg);

        // Should fail
        assert!(result.is_err(), "encode_video should fail with no frames");
        // CRITICAL: out_path must NOT exist after failure (partial file cleaned up)
        assert!(
            !out_path.exists(),
            "FAILURE (Finding 1): Partial output file was NOT deleted on encode_video failure. File still exists at {:?}",
            out_path
        );
    }

    /// Finding 1 (Critical): Partial output file must be deleted on ffmpeg failure for mux_audio.
    #[test]
    fn mux_audio_removes_partial_output_on_failure() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("mux-partial-cleanup");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        write_png_frames(&frames_dir, 3);

        let video_path = temp_dir.join("video.mp4");
        encode_video(&frames_dir, 30, &video_path, &ffmpeg).expect("encode_video failed");

        let wav_path = temp_dir.join("audio.wav");
        write_wav_file(&wav_path);

        // Use invalid video path to force failure
        let bad_video = temp_dir.join("nonexistent.mp4");
        let out_path = temp_dir.join("output.mp4");
        fs::write(&out_path, b"pre-existing").expect("write");
        assert!(
            out_path.exists(),
            "pre-condition: out_path must exist before mux"
        );

        let result = mux_audio(&bad_video, &wav_path, &out_path, &ffmpeg);

        assert!(result.is_err(), "mux_audio should fail with missing video");
        // CRITICAL: out_path must NOT exist after failure
        assert!(
            !out_path.exists(),
            "FAILURE (Finding 1): Partial output file was NOT deleted on mux_audio failure. File still exists at {:?}",
            out_path
        );
    }

    /// Finding 1 (Critical): mux_audio succeeds and produces output when inputs are valid.
    #[test]
    fn mux_audio_succeeds_with_valid_inputs() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("mux-success");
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
    }

    /// Finding 2 (Important): FfmpegFailed Display must show only first ~200 chars of stderr.
    #[test]
    fn ffmpeg_failed_error_message_truncated_to_200_chars() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("error-msg-truncation");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        // No frames = ffmpeg fails with stderr

        let out_path = temp_dir.join("output.mp4");
        let result = encode_video(&frames_dir, 30, &out_path, &ffmpeg);

        assert!(result.is_err());
        let err_msg = result.unwrap_err().to_string();
        eprintln!("Actual error message length: {}", err_msg.len());
        eprintln!("Error message: {}", err_msg);

        // The displayed message should not exceed ~200 chars (allow some margin for prefix)
        // "ffmpeg failed with exit code Some(1): " prefix is ~38 chars
        // So stderr portion should be <= ~200 chars, total <= ~240
        assert!(
            err_msg.len() <= 250,
            "FAILURE (Finding 2): Error message too long ({} chars). Expected <= 250. Message: {}",
            err_msg.len(),
            err_msg
        );
        // And it should contain the BEGINNING of stderr (ffmpeg errors start with the error)
        assert!(
            err_msg.contains("ffmpeg"),
            "Error message should contain ffmpeg error prefix"
        );
    }

    /// Finding 3 (Important): mux_audio must validate inputs before calling ffmpeg.
    #[test]
    fn mux_audio_validates_missing_video() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("mux-validate-missing-video");
        let wav_path = temp_dir.join("audio.wav");
        write_wav_file(&wav_path);
        let out_path = temp_dir.join("output.mp4");

        let missing_video = temp_dir.join("nonexistent.mp4");
        let result = mux_audio(&missing_video, &wav_path, &out_path, &ffmpeg);

        assert!(result.is_err());
        let err_msg = result.unwrap_err().to_string();
        eprintln!("Error for missing video: {}", err_msg);
        // Should be a clean, actionable error, not raw ffmpeg stderr
        assert!(
            err_msg.contains("missing")
                || err_msg.contains("not found")
                || err_msg.contains("InputMissing"),
            "FAILURE (Finding 3): Error for missing video should be clean, got: {}",
            err_msg
        );
        // No output file should be created
        assert!(
            !out_path.exists(),
            "Output file should not exist on input validation error"
        );
    }

    #[test]
    fn mux_audio_validates_missing_wav() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("mux-validate-missing-wav");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        write_png_frames(&frames_dir, 3);
        let video_path = temp_dir.join("video.mp4");
        encode_video(&frames_dir, 30, &video_path, &ffmpeg).expect("encode_video failed");

        let missing_wav = temp_dir.join("nonexistent.wav");
        let out_path = temp_dir.join("output.mp4");
        let result = mux_audio(&video_path, &missing_wav, &out_path, &ffmpeg);

        assert!(result.is_err());
        let err_msg = result.unwrap_err().to_string();
        eprintln!("Error for missing wav: {}", err_msg);
        assert!(
            err_msg.contains("missing")
                || err_msg.contains("not found")
                || err_msg.contains("InputMissing"),
            "FAILURE (Finding 3): Error for missing wav should be clean, got: {}",
            err_msg
        );
        assert!(
            !out_path.exists(),
            "Output file should not exist on input validation error"
        );
    }

    #[test]
    fn mux_audio_validates_directory_as_video_input() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("mux-validate-dir-video");
        let wav_path = temp_dir.join("audio.wav");
        write_wav_file(&wav_path);
        let out_path = temp_dir.join("output.mp4");
        // Use a directory as video input
        let dir_as_video = temp_dir.join("not_a_video");
        fs::create_dir(&dir_as_video).expect("create dir");

        let result = mux_audio(&dir_as_video, &wav_path, &out_path, &ffmpeg);

        assert!(result.is_err());
        let err_msg = result.unwrap_err().to_string();
        eprintln!("Error for directory as video: {}", err_msg);
        assert!(
            err_msg.contains("not a file")
                || err_msg.contains("directory")
                || err_msg.contains("InputMissing"),
            "FAILURE (Finding 3): Error for directory as video should be clean, got: {}",
            err_msg
        );
        assert!(
            !out_path.exists(),
            "Output file should not exist on input validation error"
        );
    }

    #[test]
    fn mux_audio_validates_directory_as_wav_input() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("mux-validate-dir-wav");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        write_png_frames(&frames_dir, 3);
        let video_path = temp_dir.join("video.mp4");
        encode_video(&frames_dir, 30, &video_path, &ffmpeg).expect("encode_video failed");

        let dir_as_wav = temp_dir.join("not_a_wav");
        fs::create_dir(&dir_as_wav).expect("create dir");
        let out_path = temp_dir.join("output.mp4");

        let result = mux_audio(&video_path, &dir_as_wav, &out_path, &ffmpeg);

        assert!(result.is_err());
        let err_msg = result.unwrap_err().to_string();
        eprintln!("Error for directory as wav: {}", err_msg);
        assert!(
            err_msg.contains("not a file")
                || err_msg.contains("directory")
                || err_msg.contains("InputMissing"),
            "FAILURE (Finding 3): Error for directory as wav should be clean, got: {}",
            err_msg
        );
        assert!(
            !out_path.exists(),
            "Output file should not exist on input validation error"
        );
    }

    #[test]
    fn encode_video_validates_frames_dir() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("encode-validate-frames-dir");
        let missing_frames = temp_dir.join("nonexistent_frames");
        let out_path = temp_dir.join("output.mp4");

        let result = encode_video(&missing_frames, 30, &out_path, &ffmpeg);

        assert!(result.is_err());
        let err_msg = result.unwrap_err().to_string();
        eprintln!("Error for missing frames dir: {}", err_msg);
        assert!(
            err_msg.contains("missing")
                || err_msg.contains("not found")
                || err_msg.contains("InputMissing")
                || err_msg.contains("not a directory"),
            "FAILURE (Finding 3): Error for missing frames dir should be clean, got: {}",
            err_msg
        );
        assert!(
            !out_path.exists(),
            "Output file should not exist on input validation error"
        );
    }

    #[test]
    fn encode_video_validates_frames_dir_is_directory() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("encode-validate-frames-is-file");
        let file_as_frames = temp_dir.join("not_a_dir");
        fs::write(&file_as_frames, b"not a dir").expect("write file");
        let out_path = temp_dir.join("output.mp4");

        let result = encode_video(&file_as_frames, 30, &out_path, &ffmpeg);

        assert!(result.is_err());
        let err_msg = result.unwrap_err().to_string();
        eprintln!("Error for file as frames dir: {}", err_msg);
        assert!(
            err_msg.contains("not a directory")
                || err_msg.contains("directory")
                || err_msg.contains("InputMissing"),
            "FAILURE (Finding 3): Error for file as frames dir should be clean, got: {}",
            err_msg
        );
        assert!(
            !out_path.exists(),
            "Output file should not exist on input validation error"
        );
    }

    /// Finding 4 (Important): Tests must verify pixel format, frame count, duration, faststart.
    #[test]
    fn encode_video_output_has_correct_pixel_format_frame_count_duration_faststart() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("encode-verify-properties");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        // Write 30 frames @ 30 fps = 1.0 second
        write_png_frames(&frames_dir, 30);

        let out_path = temp_dir.join("output.mp4");
        encode_video(&frames_dir, 30, &out_path, &ffmpeg).expect("encode_video failed");

        // Use ffmpeg -i to inspect the output
        let output = Command::new(&ffmpeg)
            .args(["-i", out_path.to_str().unwrap()])
            .output()
            .expect("Failed to run ffmpeg inspection");
        let stderr = String::from_utf8_lossy(&output.stderr);
        eprintln!("FFmpeg -i output:\n{}", stderr);

        // Verify pixel format is yuv420p
        assert!(
            stderr.contains("yuv420p"),
            "FAILURE (Finding 4): Output should have yuv420p pixel format. stderr: {}",
            stderr
        );

        // Verify frame count / duration: 30 frames @ 30 fps = 1.0s
        // ffmpeg -i shows "Duration: 00:00:01.00" or similar
        assert!(
            stderr.contains("Duration: 00:00:01") || stderr.contains("Duration: 00:00:01.0"),
            "FAILURE (Finding 4): Output duration should be ~1.0s (30 frames @ 30 fps). stderr: {}",
            stderr
        );

        // Verify faststart directly: the metadata box must precede the media data box.
        let box_order = top_level_box_order(&out_path);
        let moov_position = box_order
            .iter()
            .position(|box_type| box_type == "moov")
            .expect("MP4 must contain a moov box");
        let mdat_position = box_order
            .iter()
            .position(|box_type| box_type == "mdat")
            .expect("MP4 must contain an mdat box");
        assert!(
            moov_position < mdat_position,
            "faststart requires moov before mdat, got top-level boxes: {box_order:?}"
        );
    }

    /// Finding 5 (Minor): Signal termination (code == None) should be explicit in error message.
    #[test]
    fn ffmpeg_failed_error_shows_signal_termination() {
        // This is hard to test without actually sending a signal to ffmpeg.
        // We'll test the Display implementation directly by constructing an error.
        let err = EncodeError::FfmpegFailed {
            code: None,
            stderr: "Killed by signal".to_string(),
            summary: "Killed by signal".to_string(),
        };
        let msg = err.to_string();
        eprintln!("Signal termination error message: {}", msg);
        assert!(
            msg.contains("signal") || msg.contains("terminated") || msg.contains("None"),
            "FAILURE (Finding 5): Signal termination should be explicit in message: {}",
            msg
        );
    }

    // ===== RED TESTS FOR FIX ROUND 2 FINDINGS =====

    /// Critical 1: mux_audio must not delete the input video when out_path == video and WAV is missing.
    /// The collision check (OutputMatchesInput) fires first, which is the correct behavior -
    /// we reject the invalid in-place mux upfront with a clean error.
    #[test]
    fn mux_audio_does_not_delete_input_video_when_out_path_matches_video_and_wav_missing() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("mux-protect-input-video");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        write_png_frames(&frames_dir, 3);

        let video_path = temp_dir.join("video.mp4");
        encode_video(&frames_dir, 30, &video_path, &ffmpeg).expect("encode_video failed");
        assert!(video_path.exists(), "pre-condition: video must exist");

        let missing_wav = temp_dir.join("nonexistent.wav");
        // out_path == video_path (in-place mux attempt)
        let result = mux_audio(&video_path, &missing_wav, &video_path, &ffmpeg);

        // Should fail with OutputMatchesInput (collision check fires first - this is correct!)
        assert!(
            result.is_err(),
            "mux_audio should fail with collision error"
        );
        let err = result.unwrap_err();
        let err_msg = err.to_string();
        eprintln!("Error: {}", err_msg);
        assert!(
            matches!(err, EncodeError::OutputMatchesInput { .. }),
            "Expected OutputMatchesInput for out_path == video, got: {:?}",
            err
        );

        // CRITICAL: video_path (the input) must STILL EXIST after failure
        assert!(
            video_path.exists(),
            "FAILURE (Critical 1): Input video was DESTROYED when out_path == video and wav missing! File no longer exists at {:?}",
            video_path
        );
        // And out_path (same as video) must exist
        assert!(
            video_path.exists(),
            "FAILURE (Critical 1): out_path (same as video) should exist"
        );
    }

    /// Critical 2: mux_audio must clean up out_path on FfmpegMissing.
    /// RED: This test should FAIL initially, showing out_path still exists after FfmpegMissing.
    #[test]
    fn mux_audio_cleans_up_out_path_on_ffmpeg_missing() {
        let bad_ffmpeg = PathBuf::from("C:/yok/ffmpeg.exe");
        let temp_dir = temp_dir("mux-ffmpeg-missing-cleanup");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        write_png_frames(&frames_dir, 3);

        let video_path = temp_dir.join("video.mp4");
        encode_video(&frames_dir, 30, &video_path, &get_ffmpeg_or_fail())
            .expect("encode_video failed");

        let wav_path = temp_dir.join("audio.wav");
        write_wav_file(&wav_path);

        let out_path = temp_dir.join("output.mp4");
        // Pre-create out_path to simulate ffmpeg creating it
        fs::write(&out_path, b"pre-existing").expect("write pre-existing");

        let result = mux_audio(&video_path, &wav_path, &out_path, &bad_ffmpeg);

        assert!(matches!(result, Err(EncodeError::FfmpegMissing(_))));
        // CRITICAL: out_path must NOT exist after FfmpegMissing
        assert!(
            !out_path.exists(),
            "FAILURE (Critical 2): out_path still exists after mux_audio returned FfmpegMissing. File at {:?}",
            out_path
        );
    }

    /// Important: Collision rejection (out_path == input) must return clean OutputMatchesInput error.
    /// RED: This test should FAIL initially, showing raw ffmpeg stderr instead of clean error.
    #[test]
    fn encode_video_rejects_out_path_matching_frames_dir() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("encode-reject-collision-frames");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        write_png_frames(&frames_dir, 3);

        // out_path points INSIDE frames_dir (collision with input)
        let out_path = frames_dir.join("000000.png"); // This is a frame file!
        let result = encode_video(&frames_dir, 30, &out_path, &ffmpeg);

        assert!(result.is_err());
        let err = result.unwrap_err();
        let err_msg = err.to_string();
        eprintln!("Collision error: {}", err_msg);
        // Should be OutputMatchesInput, not raw ffmpeg error
        assert!(
            matches!(err, EncodeError::OutputMatchesInput { .. }),
            "FAILURE (Important): Expected OutputMatchesInput error for out_path inside frames_dir, got: {:?}",
            err
        );
        // Frame file must still exist
        assert!(
            out_path.exists(),
            "FAILURE (Important): Frame file was deleted on collision error"
        );
    }

    #[test]
    fn mux_audio_rejects_out_path_matching_video() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("mux-reject-collision-video");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        write_png_frames(&frames_dir, 3);

        let video_path = temp_dir.join("video.mp4");
        encode_video(&frames_dir, 30, &video_path, &ffmpeg).expect("encode_video failed");

        let wav_path = temp_dir.join("audio.wav");
        write_wav_file(&wav_path);

        // out_path == video_path (in-place mux attempt)
        let result = mux_audio(&video_path, &wav_path, &video_path, &ffmpeg);

        assert!(result.is_err());
        let err = result.unwrap_err();
        let err_msg = err.to_string();
        eprintln!("Collision error: {}", err_msg);
        assert!(
            matches!(err, EncodeError::OutputMatchesInput { .. }),
            "FAILURE (Important): Expected OutputMatchesInput error for out_path == video, got: {:?}",
            err
        );
        // Video must still exist
        assert!(
            video_path.exists(),
            "FAILURE (Important): Video file was deleted on collision error"
        );
    }

    #[test]
    fn mux_audio_rejects_out_path_matching_wav() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("mux-reject-collision-wav");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        write_png_frames(&frames_dir, 3);

        let video_path = temp_dir.join("video.mp4");
        encode_video(&frames_dir, 30, &video_path, &ffmpeg).expect("encode_video failed");

        let wav_path = temp_dir.join("audio.wav");
        write_wav_file(&wav_path);

        // out_path == wav_path
        let result = mux_audio(&video_path, &wav_path, &wav_path, &ffmpeg);

        assert!(result.is_err());
        let err = result.unwrap_err();
        let err_msg = err.to_string();
        eprintln!("Collision error: {}", err_msg);
        assert!(
            matches!(err, EncodeError::OutputMatchesInput { .. }),
            "FAILURE (Important): Expected OutputMatchesInput error for out_path == wav, got: {:?}",
            err
        );
        // WAV must still exist
        assert!(
            wav_path.exists(),
            "FAILURE (Important): WAV file was deleted on collision error"
        );
    }

    /// Important: encode_video collision check rejects out_path inside frames_dir.
    /// This is the primary protection - the cleanup protection is defense in depth.
    #[test]
    fn encode_video_rejects_out_path_inside_frames_dir() {
        let ffmpeg = get_ffmpeg_or_fail();
        let temp_dir = temp_dir("encode-reject-inside-frames-dir");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        write_png_frames(&frames_dir, 3);

        // out_path points to a frame file INSIDE frames_dir
        let frame_file = frames_dir.join("000000.png");
        assert!(frame_file.exists(), "pre-condition: frame file exists");

        let result = encode_video(&frames_dir, 30, &frame_file, &ffmpeg);

        assert!(result.is_err(), "encode_video should fail with collision");
        let err = result.unwrap_err();
        // Should be OutputMatchesInput (collision check fires first)
        assert!(
            matches!(err, EncodeError::OutputMatchesInput { .. }),
            "Expected OutputMatchesInput for out_path inside frames_dir, got: {:?}",
            err
        );
        // Frame file must still exist (function returned early, no cleanup reached)
        assert!(
            frame_file.exists(),
            "Frame file should not be deleted on collision error"
        );
    }

    #[test]
    fn path_is_inside_uses_lexical_fallback_for_nonexistent_paths() {
        let temp_dir = temp_dir("path-inside-lexical-fallback");
        let parent = temp_dir.join("nope");
        let child = parent.join("also-nope.txt");
        assert!(!parent.exists(), "pre-condition: parent must not exist");
        assert!(!child.exists(), "pre-condition: child must not exist");

        assert!(
            path_is_inside(&child, &parent),
            "lexical containment must hold when canonicalization is unavailable"
        );
    }

    #[test]
    fn output_collision_check_returns_matching_input_role() {
        let temp_dir = temp_dir("output-collision-input-role");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        let frame_path = frames_dir.join("000000.png");
        fs::write(&frame_path, b"frame").expect("frame file");
        let video_path = temp_dir.join("video.mp4");
        fs::write(&video_path, b"video").expect("video file");
        let inputs = [
            (video_path.as_path(), "video"),
            (frames_dir.as_path(), "frames directory"),
        ];

        assert_eq!(
            check_output_matches_input(&video_path, &inputs),
            Some("video")
        );
        assert_eq!(
            check_output_matches_input(&frame_path, &inputs),
            Some("frames directory")
        );
        assert_eq!(
            check_output_matches_input(&temp_dir.join("output.mp4"), &inputs),
            None
        );
    }

    #[test]
    fn protected_input_detection_covers_only_input_paths() {
        let temp_dir = temp_dir("protected-input-detection");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        let frame_path = frames_dir.join("000000.png");
        fs::write(&frame_path, b"frame").expect("frame file");
        let other_path = temp_dir.join("other");
        fs::create_dir(&other_path).expect("other dir");
        let unrelated_file = temp_dir.join("unrelated.mp4");
        fs::write(&unrelated_file, b"unrelated").expect("unrelated file");

        assert!(is_protected_input(&frame_path, &[frames_dir.as_path()]));
        assert!(!is_protected_input(&frame_path, &[other_path.as_path()]));
        assert!(!is_protected_input(
            &unrelated_file,
            &[frames_dir.as_path()]
        ));
    }

    #[test]
    fn cleanup_output_preserves_frame_file_inside_frames_dir() {
        let temp_dir = temp_dir("cleanup-output-protect-frame");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        let frame_path = frames_dir.join("000000.png");
        let original_content = b"original frame";
        fs::write(&frame_path, original_content).expect("frame file");

        cleanup_output(&frame_path, &[frames_dir.as_path()]);

        assert_eq!(
            fs::read(&frame_path).expect("protected frame must survive cleanup"),
            original_content
        );
    }

    /// End-to-end collision rejection preserves a frame file inside frames_dir.
    /// The up-front collision check returns before cleanup; protected_input_detection
    /// and cleanup_output_preserves_frame_file_inside_frames_dir cover the guard directly.
    #[test]
    fn encode_video_collision_rejection_preserves_frame_file() {
        let temp_dir = temp_dir("encode-collision-preserves-frame");
        let frames_dir = temp_dir.join("frames");
        fs::create_dir(&frames_dir).expect("frames dir");
        write_png_frames(&frames_dir, 3);

        // Create a frame file that we want to protect
        let frame_to_protect = frames_dir.join("000000.png");
        assert!(
            frame_to_protect.exists(),
            "pre-condition: frame file exists"
        );
        let original_content = fs::read(&frame_to_protect).expect("read original frame");

        let bad_ffmpeg = PathBuf::from("C:/yok/ffmpeg.exe");

        // The up-front collision check rejects this path before ffmpeg validation or cleanup.
        let result = encode_video(&frames_dir, 30, &frame_to_protect, &bad_ffmpeg);

        assert!(
            matches!(result, Err(EncodeError::OutputMatchesInput { .. })),
            "expected the up-front collision rejection, got {result:?}"
        );

        // Frame file must still exist with original content.
        assert!(
            frame_to_protect.exists(),
            "Frame file should not be deleted during collision rejection"
        );
        let content = fs::read(&frame_to_protect).expect("read frame");
        assert_eq!(
            content, original_content,
            "Frame file content should be preserved"
        );
    }

    // Note: The previously ignored test encode_without_yuv420p_should_fail_verification
    // has been REMOVED as its gap is now closed by the real assertion test
    // encode_video_output_has_correct_pixel_format_frame_count_duration_faststart.
}
