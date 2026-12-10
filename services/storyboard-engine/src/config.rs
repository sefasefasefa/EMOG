use std::net::SocketAddr;
use std::path::PathBuf;

// PUBLIC PATH-SCAN HELPER: checks PATH entries for ffmpeg/ffmpeg.exe without spawning a process.
// Used by Config::ffmpeg_path() in step 2 of the resolution order.
/// Returns the full path if found, None otherwise.
pub(crate) fn ffmpeg_on_path() -> Option<PathBuf> {
    ffmpeg_on_path_in(&std::env::var("PATH").ok()?)
}

fn ffmpeg_on_path_in(path_var: &str) -> Option<PathBuf> {
    // On Windows PATH separator is ";", on Unix it is ":"
    let sep = if cfg!(windows) { ";" } else { ":" };
    for dir in path_var.split(sep) {
        let dir_path = std::path::Path::new(dir);
        let exe = dir_path.join("ffmpeg");
        if exe.exists() && exe.is_file() {
            // On Windows, also check .exe extension explicitly
            let exe_xt = exe.with_extension("exe");
            if exe_xt.exists() && exe_xt.is_file() {
                return Some(exe_xt);
            }
            return Some(exe);
        }
        let exe_exe = dir_path.join("ffmpeg.exe");
        if exe_exe.exists() && exe_exe.is_file() {
            return Some(exe_exe);
        }
    }
    None
}

impl Config {
    /// Reads config from environment variable lookup function.
    /// Use `from_env()` for the standard `std::env::var` lookup.
    pub fn from_env_with(lookup: impl Fn(&str) -> Option<String>) -> Self {
        let bind_str = lookup("EMOG_STORYBOARD_BIND").unwrap_or_else(|| "127.0.0.1:8791".into());
        let bind: SocketAddr = bind_str
            .parse()
            .expect("EMOG_STORYBOARD_BIND must be a valid SocketAddr");

        // Bos token = auth kapali (localhost). Set-ama-bos deger Some("") olarak
        // gelir; bunu None'a cevir ki Django client (bos tokenla header gondermez) 401 almasin.
        let token = lookup("EMOG_STORYBOARD_ENGINE_TOKEN")
            .filter(|t| !t.trim().is_empty());

        let font_str = lookup("EMOG_STORYBOARD_FONT");
        let font = font_str.map(PathBuf::from);

        let piper_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("vendor")
            .join("piper");

        let max_duration: u32 = lookup("EMOG_STORYBOARD_MAX_DURATION")
            .as_deref()
            .unwrap_or("300")
            .parse()
            .unwrap_or(300);

        let max_frames: u32 = lookup("EMOG_STORYBOARD_MAX_FRAMES")
            .as_deref()
            .unwrap_or("3600")
            .parse()
            .unwrap_or(3600);

        let ffmpeg = lookup("EMOG_STORYBOARD_FFMPEG").map(PathBuf::from);

        Self {
            bind,
            token,
            ffmpeg,
            font,
            piper_dir,
            max_duration,
            max_frames,
        }
    }

    pub fn from_env() -> Self {
        Self::from_env_with(|k| std::env::var(k).ok())
    }

    /// Path to the ffmpeg binary.
    ///
    /// An explicitly configured path is authoritative: an existing regular file is returned,
    /// while a missing or non-file path returns `None` without trying another binary.
    /// If no path is configured, detection checks in order:
    /// 1. `ffmpeg` or `ffmpeg.exe` on PATH (directory scan, no process spawn)
    /// 2. The derived crate-location path (.venv/imageio_ffmpeg)
    pub fn ffmpeg_path(&self) -> Option<PathBuf> {
        if let Some(ref path) = self.ffmpeg {
            if path.exists() && path.is_file() {
                return Some(path.clone());
            }
            return None;
        }

        // 1. `ffmpeg` found on PATH (directory scan, no process spawn)
        if let Some(path) = ffmpeg_on_path() {
            return Some(path);
        }

        // 2. Derived path from crate location
        let manifest_dir = std::env!("CARGO_MANIFEST_DIR");
        let binding = PathBuf::from(manifest_dir);
        let repo_root = binding.parent()?.parent()?;
        let path = repo_root
            .join(".venv")
            .join("Lib")
            .join("site-packages")
            .join("imageio_ffmpeg")
            .join("binaries")
            .join("ffmpeg-win-x86_64-v9.0.2.exe");
        if path.exists() && path.is_file() {
            return Some(path);
        }

        None
    }
}

/// The Config struct.
#[derive(Debug, Clone)]
pub struct Config {
    pub bind: SocketAddr,
    pub token: Option<String>,
    pub ffmpeg: Option<PathBuf>,
    pub font: Option<PathBuf>,
    pub piper_dir: PathBuf,
    pub max_duration: u32,
    pub max_frames: u32,
}

/// Test config helper - used by later tasks.
// Available only in test builds; later Rust tasks import it as `crate::config::test_config()`.
#[cfg(test)]
pub(crate) fn test_config() -> Config {
    Config {
        bind: "127.0.0.1:0"
            .parse()
            .expect("test_config bind must be a valid SocketAddr"),
        token: None,
        ffmpeg: None,
        font: None,
        piper_dir: PathBuf::from("C:/yok"),
        max_duration: 300,
        max_frames: 3600,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(test_name: &str) -> PathBuf {
        let unique = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .expect("system clock must be after the Unix epoch")
            .as_nanos();
        let dir = std::env::temp_dir().join(format!(
            "storyboard-engine-{test_name}-{}-{unique}",
            std::process::id()
        ));
        std::fs::create_dir(&dir).expect("test temp directory must be created");
        dir
    }

    #[test]
    fn empty_token_is_treated_as_no_auth() {
        // .env'de "EMOG_STORYBOARD_ENGINE_TOKEN=" (set ama bos)auth'u kapatmalı;
        // aksi halde Django client bos tokenla header gondermedigi icin 401 alır.
        let cfg = Config::from_env_with(|k| match k {
            "EMOG_STORYBOARD_ENGINE_TOKEN" => Some(String::new()),
            _ => None,
        });
        assert_eq!(cfg.token, None);

        let cfg = Config::from_env_with(|k| match k {
            "EMOG_STORYBOARD_ENGINE_TOKEN" => Some("  ".into()),
            _ => None,
        });
        assert_eq!(cfg.token, None);

        let cfg = Config::from_env_with(|k| match k {
            "EMOG_STORYBOARD_ENGINE_TOKEN" => Some("secret".into()),
            _ => None,
        });
        assert_eq!(cfg.token.as_deref(), Some("secret"));
    }

    #[test]
    fn config_reads_bind_and_limits_from_env() {
        let cfg = Config::from_env_with(|k| match k {
            "EMOG_STORYBOARD_BIND" => Some("127.0.0.1:9999".into()),
            "EMOG_STORYBOARD_MAX_DURATION" => Some("42".into()),
            _ => None,
        });
        assert_eq!(cfg.bind.port(), 9999);
        assert_eq!(cfg.max_duration, 42);
    }

    #[test]
    fn ffmpeg_path_returns_existing_file() {
        // When EMOG_STORYBOARD_FFMPEG is set to an existing file, ffmpeg_path returns it.
        // Create a temp file so the path exists.
        use std::io::Write;
        let temp_dir = std::env::temp_dir();
        let temp_file = temp_dir.join("test_ffmpeg_exists.exe");
        let mut fs = std::fs::File::create(&temp_file).unwrap();
        writeln!(fs, "test").ok();
        let path_str = temp_file.to_string_lossy().into_owned();

        let cfg = Config::from_env_with(|k| match k {
            "EMOG_STORYBOARD_FFMPEG" => Some(path_str.clone()),
            _ => None,
        });
        let path = cfg.ffmpeg_path();
        assert!(
            path.is_some(),
            "ffmpeg_path should return Some when explicit path exists"
        );
        assert_eq!(
            path,
            Some(PathBuf::from(path_str)),
            "ffmpeg_path should return the explicitly set existing path"
        );

        // Clean up
        let _ = std::fs::remove_file(&temp_file);
    }

    #[test]
    fn ffmpeg_path_skips_missing_file() {
        let cfg = Config::from_env_with(|k| match k {
            "EMOG_STORYBOARD_FFMPEG" => Some("C:/nonexistent/ffmpeg.exe".into()),
            _ => None,
        });

        // The configured path is authoritative: a missing file means ffmpeg is unavailable.
        assert_eq!(cfg.ffmpeg_path(), None);
    }

    #[test]
    fn unconfigured_ffmpeg_uses_path_scan_fallback() {
        let cfg = Config::from_env_with(|_| None);
        assert_eq!(cfg.ffmpeg, None);

        // Exercise the PATH fallback with a synthetic PATH instead of the process-global env.
        let dir = temp_dir("unconfigured-path-with-ffmpeg");
        let ffmpeg = dir.join("ffmpeg.exe");
        std::fs::write(&ffmpeg, b"test").expect("test ffmpeg file must be created");
        let path_var = dir.to_string_lossy().into_owned();

        let found = ffmpeg_on_path_in(&path_var);

        std::fs::remove_file(&ffmpeg).unwrap();
        std::fs::remove_dir(dir).unwrap();
        assert_eq!(found, Some(ffmpeg));
    }

    #[test]
    fn ffmpeg_on_path_in_finds_ffmpeg_exe() {
        let dir = temp_dir("path-with-ffmpeg");
        let ffmpeg = dir.join("ffmpeg.exe");
        std::fs::write(&ffmpeg, b"test").expect("test ffmpeg file must be created");
        let path_var = dir.to_string_lossy().into_owned();

        let found = ffmpeg_on_path_in(&path_var);

        std::fs::remove_file(&ffmpeg).unwrap();
        std::fs::remove_dir(dir).unwrap();
        assert_eq!(found, Some(ffmpeg));
    }

    #[test]
    fn ffmpeg_on_path_in_returns_none_without_ffmpeg() {
        let dir = temp_dir("path-without-ffmpeg");
        let path_var = dir.to_string_lossy().into_owned();

        let found = ffmpeg_on_path_in(&path_var);

        std::fs::remove_dir(dir).unwrap();
        assert_eq!(found, None);
    }
}
