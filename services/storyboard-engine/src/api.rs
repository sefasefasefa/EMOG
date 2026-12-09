use axum::extract::State;
use axum::routing::get;
use axum::Json;
use axum::Router;
use serde_json::Value;

use crate::config::Config;

// App state held by the Axum router.
#[derive(Clone)]
pub struct AppState {
    pub config: Config,
}

/// Build the health response from the active configuration.
pub fn health_response(config: &Config) -> Value {
    serde_json::json!({
        "ok": true,
        "version": crate::VERSION,
        "renderer": "storyboard-2d",
        "ffmpeg": config.ffmpeg_path().is_some(),
        "tts": [],
        "max_duration": config.max_duration,
    })
}

async fn health_handler(State(state): State<AppState>) -> Json<Value> {
    Json(health_response(&state.config))
}

/// Build the API router with the /v1/health endpoint.
pub fn router(state: AppState) -> axum::Router {
    Router::new()
        .route("/v1/health", get(health_handler))
        .with_state(state)
}

#[cfg(test)]
mod tests {
    use super::health_response;
    use crate::config::test_config;
    use serde_json::{json, Value};
    use std::fs;
    use std::path::PathBuf;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_dir(test_name: &str) -> PathBuf {
        let unique = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("system clock must be after the Unix epoch")
            .as_nanos();
        let dir = std::env::temp_dir().join(format!(
            "storyboard-engine-{test_name}-{}-{unique}",
            std::process::id()
        ));
        fs::create_dir(&dir).expect("test temp directory must be created");
        dir
    }

    #[test]
    fn health_response_reports_existing_ffmpeg() {
        let dir = temp_dir("health-existing-ffmpeg");
        let ffmpeg = dir.join("ffmpeg.exe");
        fs::write(&ffmpeg, b"test").expect("test ffmpeg file must be created");
        let mut config = test_config();
        config.ffmpeg = Some(ffmpeg);

        let response = health_response(&config);

        fs::remove_file(config.ffmpeg.as_ref().unwrap()).unwrap();
        fs::remove_dir(dir).unwrap();
        assert_eq!(response["ffmpeg"], Value::Bool(true));
    }

    #[test]
    fn health_response_reports_missing_ffmpeg() {
        let mut config = test_config();
        config.ffmpeg = Some(
            std::env::temp_dir()
                .join("storyboard-engine-health-missing-ffmpeg")
                .join("ffmpeg.exe"),
        );

        let response = health_response(&config);

        assert_eq!(response["ffmpeg"], Value::Bool(false));
    }

    #[test]
    fn health_response_uses_configured_max_duration() {
        let mut config = test_config();
        config.max_duration = 42;

        let response = health_response(&config);

        assert_eq!(response["max_duration"], json!(42));
    }

    #[test]
    fn health_response_does_not_fabricate_tts_engines() {
        let response = health_response(&test_config());

        assert_eq!(response["tts"], json!([]));
    }

    #[test]
    fn health_response_does_not_share_config_state() {
        let mut first = test_config();
        first.max_duration = 41;
        let mut second = test_config();
        second.max_duration = 42;

        let first_response = health_response(&first);
        let second_response = health_response(&second);

        assert_eq!(first_response["max_duration"], json!(41));
        assert_eq!(second_response["max_duration"], json!(42));
        assert_ne!(first_response, second_response);
    }
}
