use axum::routing::get;
use axum::Router;
use axum::Json;
use serde_json::Value;

use crate::config::Config;

/// Global config for API routes.
static CONFIG: std::sync::OnceLock<Config> = std::sync::OnceLock::new();

/// Set the global config for the API routes.
/// Called from main.rs before the server starts.
pub fn set_config(config: Config) {
    CONFIG.set(config).expect("Config already set");
}

/// Health check endpoint that returns service status honestly as JSON.
pub async fn health_response() -> Json<Value> {
    let config = CONFIG.get().expect("Config not set");
    Json(serde_json::json!({
        "ok": true,
        "version": "0.1.0",
        "renderer": "storyboard-2d",
        "ffmpeg": config.ffmpeg_path().is_some(),
        "tts": [],
        "max_duration": config.max_duration,
    }))
}

/// Build the API router with the /v1/health endpoint.
pub fn router() -> axum::Router {
    let health = health_response;
    Router::new().route("/v1/health", get(health))
}