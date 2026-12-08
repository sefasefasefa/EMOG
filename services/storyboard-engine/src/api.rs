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

/// Health check endpoint returning JSON.
/// Used by the axum router; the config is available via AppState.
pub async fn health_handler() -> Json<Value> {
    Json(serde_json::json!({
        "ok": true,
        "version": "0.1.0",
        "renderer": "storyboard-2d",
        "ffmpeg": false,
        "tts": [],
        "max_duration": 300,
    }))
}

/// Build the API router with the /v1/health endpoint.
/// Takes AppState which holds the config; the config is available via the route's state.
pub fn router(state: AppState) -> axum::Router {
    // Store the state; the handler can extract config from it via extract::State in later tasks.
    let _state = state;
    Router::new().route("/v1/health", get(health_handler))
}