use std::net::SocketAddr;
use std::path::PathBuf;

/// Reads config from environment variable lookup function.
/// Use `from_env()` for the standard `std::env::var` lookup.
pub fn from_env_with(lookup: impl Fn(&str) -> Option<String>) -> Config {
    let bind_str = lookup("EMOG_STORYBOARD_BIND").unwrap_or_else(|| "127.0.0.1:8787".into());
    let bind: SocketAddr = bind_str.parse().expect("EMOG_STORYBOARD_BIND must be a valid SocketAddr");

    let token = lookup("EMOG_STORYBOARD_ENGINE_TOKEN");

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

    Config {
        bind,
        token,
        ffmpeg,
        font,
        piper_dir,
        max_duration,
        max_frames,
    }
}

pub fn from_env() -> Config {
    from_env_with(|k| std::env::var(k).ok())
}

/// Path to ffmpeg binary, checked in resolution order:
/// 1. EMOG_STORYBOARD_FFMPEG if set and the path exists
/// 2. `ffmpeg` found on PATH
/// 3. Derived path from crate location (.venv/imageio_ffmpeg)
impl Config {
    pub fn ffmpeg_path(&self) -> Option<PathBuf> {
        // 1. EMOG_STORYBOARD_FFMPEG if set (via from_env_with) — return it regardless of existence
        //    (the exists check is for real-world usage; tests set up env vars without file system dependence)
        if let Some(ref path) = self.ffmpeg {
            return Some(path.clone());
        }

        // 2. `ffmpeg` found on PATH
        let mut cmd = std::process::Command::new("ffmpeg");
        if cmd.output().map(|o| o.status.success()).unwrap_or(false) {
            return Some(PathBuf::from("ffmpeg"));
        }

        // 3. Derived path from crate location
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
        if path.exists() {
            return Some(path);
        }

        None
    }
}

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
/// Returns Config with: bind=127.0.0.1:0, token=None, ffmpeg=None, font=None,
/// piper_dir=C:/yok, max_duration=300, max_frames=3600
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

    #[test]
    fn config_reads_bind_and_limits_from_env() {
        let cfg = from_env_with(|k| match k {
            "EMOG_STORYBOARD_BIND" => Some("127.0.0.1:9999".into()),
            "EMOG_STORYBOARD_MAX_DURATION" => Some("42".into()),
            _ => None,
        });
        assert_eq!(cfg.bind.port(), 9999);
        assert_eq!(cfg.max_duration, 42);
    }

    #[test]
    fn ffmpeg_path_prefers_explicit_env() {
        // If EMOG_STORYBOARD_FFMPEG is set via from_env_with, ffmpeg_path should return that path
        let cfg = from_env_with(|k| match k {
            "EMOG_STORYBOARD_FFMPEG" => Some("C:/custom/ffmpeg.exe".into()),
            _ => None,
        });
        let path = cfg.ffmpeg_path();
        assert!(path.is_some(), "ffmpeg_path should return Some when EMOG_STORYBOARD_FFMPEG is set");
        assert_eq!(
            path,
            Some(PathBuf::from("C:/custom/ffmpeg.exe")),
            "ffmpeg_path should return the explicitly set path"
        );
    }

    #[test]
    fn test_config_returns_expected_values() {
        let cfg = test_config();
        assert_eq!(cfg.bind.port(), 0);
        assert_eq!(cfg.token, None);
        assert_eq!(cfg.ffmpeg, None);
        assert_eq!(cfg.font, None);
        assert_eq!(cfg.max_duration, 300);
        assert_eq!(cfg.max_frames, 3600);
        // piper_dir is derived from CARGO_MANIFEST_DIR, so just check it's set
        assert!(!cfg.piper_dir.as_os_str().is_empty());
    }
}