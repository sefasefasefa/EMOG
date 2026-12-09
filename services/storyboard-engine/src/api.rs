use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use axum::body::Body;
use axum::extract::rejection::JsonRejection;
use axum::extract::{Path, State};
use axum::http::{header, Request, StatusCode};
use axum::middleware::{self, Next};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::Json;
use axum::Router;
use serde::Deserialize;
use serde_json::{json, Value};

use crate::audio::available_engines;
use crate::config::Config;
use crate::engine::{natural_seconds, run_render, total_frames};
use crate::job::{JobStore, RenderJob};
use crate::schema::parse_storyboard;

static JOB_COUNTER: AtomicU64 = AtomicU64::new(0);

// Keep the original config-only constructor source-compatible with src/main.rs.
// The job store belongs to the router, not to global process state.
#[derive(Clone)]
pub struct AppState {
    pub config: Config,
}

#[derive(Clone)]
struct RouterState {
    config: Config,
    jobs: Arc<JobStore>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct RenderRequest {
    storyboard: Value,
    fps: u32,
    width: u32,
    height: u32,
}

/// Build the health response from the active configuration.
pub fn health_response(config: &Config) -> Value {
    let engines = available_engines(config)
        .iter()
        .map(ToString::to_string)
        .collect::<Vec<_>>();
    json!({
        "ok": true,
        "version": crate::VERSION,
        "renderer": "storyboard-2d",
        "ffmpeg": config.ffmpeg_path().is_some(),
        "tts": engines,
        "max_duration": config.max_duration,
    })
}

async fn health_handler(State(state): State<RouterState>) -> Json<Value> {
    Json(health_response(&state.config))
}

/// Build the API router with an isolated job store.
pub fn router(state: AppState) -> axum::Router {
    router_with_job_store(state, Arc::new(JobStore::new()))
}

/// Build the API router with a caller-owned job store.
///
/// This is useful to embedders which need to inspect jobs without exposing the
/// server-side output path through the HTTP contract.
pub fn router_with_job_store(state: AppState, jobs: Arc<JobStore>) -> axum::Router {
    let state = RouterState {
        config: state.config,
        jobs,
    };
    let expected_token = state.config.token.clone();
    let protected = Router::new()
        .route("/v1/render", post(render_handler))
        .route("/v1/render/{id}", get(job_status_handler))
        .route("/v1/render/{id}/video", get(job_video_handler))
        .route("/v1/voices", get(voices_handler))
        .route_layer(middleware::from_fn(
            move |request: Request<Body>, next: Next| {
                let expected = expected_token.clone();
                async move {
                    if let Some(expected) = expected {
                        let supplied = request
                            .headers()
                            .get("X-Engine-Token")
                            .and_then(|value| value.to_str().ok());
                        if !supplied.is_some_and(|value| {
                            tokens_equal(expected.as_bytes(), value.as_bytes())
                        }) {
                            return error_response(
                                StatusCode::UNAUTHORIZED,
                                "missing or invalid X-Engine-Token",
                            );
                        }
                    }
                    next.run(request).await
                }
            },
        ));

    Router::new()
        .route("/v1/health", get(health_handler))
        .merge(protected)
        .with_state(state)
}

fn tokens_equal(expected: &[u8], supplied: &[u8]) -> bool {
    let mut difference = expected.len() ^ supplied.len();
    let length = expected.len().max(supplied.len());
    for index in 0..length {
        difference |= usize::from(
            expected.get(index).copied().unwrap_or(0) ^ supplied.get(index).copied().unwrap_or(0),
        );
    }
    difference == 0
}

async fn render_handler(
    State(state): State<RouterState>,
    payload: Result<Json<RenderRequest>, JsonRejection>,
) -> Response {
    let request = match payload {
        Ok(Json(request)) => request,
        Err(rejection) => {
            return error_response(
                StatusCode::BAD_REQUEST,
                format!("invalid JSON request body: {rejection}"),
            );
        }
    };
    let storyboard = match parse_storyboard(&request.storyboard.to_string()) {
        Ok(storyboard) => storyboard,
        Err(error) => return error_response(StatusCode::BAD_REQUEST, error.to_string()),
    };
    if let Err(message) = validate_render_limits(
        &storyboard,
        request.fps,
        request.width,
        request.height,
        &state.config,
    ) {
        return error_response(StatusCode::BAD_REQUEST, message);
    }

    let job_id = new_job_id();
    state.jobs.insert(RenderJob {
        id: job_id.clone(),
        status: "queued".to_owned(),
        progress: 0,
        error: None,
        output: None,
        manifest: None,
    });
    let engine_state = AppState {
        config: state.config.clone(),
    };
    let jobs = state.jobs.clone();
    let spawn_id = job_id.clone();
    tokio::spawn(run_render(
        engine_state,
        jobs,
        spawn_id,
        storyboard,
        request.fps,
        request.width,
        request.height,
    ));

    (StatusCode::ACCEPTED, Json(json!({"job_id": job_id}))).into_response()
}

fn validate_render_limits(
    storyboard: &crate::schema::Storyboard,
    fps: u32,
    width: u32,
    height: u32,
    config: &Config,
) -> Result<usize, String> {
    if !(1..=60).contains(&fps) {
        return Err("fps must be between 1 and 60".to_owned());
    }
    for (name, value) in [("width", width), ("height", height)] {
        if !(16..=3840).contains(&value) {
            return Err(format!("{name} must be between 16 and 3840"));
        }
        if value % 2 != 0 {
            return Err(format!("{name} must be even for libx264/yuv420p"));
        }
    }

    let natural_seconds = natural_seconds(storyboard);
    if natural_seconds > f64::from(config.max_duration) {
        return Err(format!(
            "storyboard duration {natural_seconds:.3}s exceeds the configured duration limit of {}s",
            config.max_duration
        ));
    }
    let total_frames = total_frames(storyboard, fps);
    // Validation compares in f64; rendering consumes the same count as usize.
    if (total_frames as f64) > f64::from(config.max_frames) {
        return Err(format!(
            "render requires {total_frames} frames, exceeding the configured frame limit of {}",
            config.max_frames
        ));
    }
    Ok(total_frames)
}

fn new_job_id() -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let counter = JOB_COUNTER.fetch_add(1, Ordering::Relaxed);
    format!("job-{nanos}-{counter}")
}

async fn job_status_handler(State(state): State<RouterState>, Path(id): Path<String>) -> Response {
    let Some(job) = state.jobs.get(&id) else {
        return error_response(StatusCode::NOT_FOUND, "render job not found");
    };
    Json(json!({
        "status": job.status,
        "progress": job.progress,
        "error": job.error,
        "manifest": job.manifest,
    }))
    .into_response()
}

async fn job_video_handler(State(state): State<RouterState>, Path(id): Path<String>) -> Response {
    let Some(job) = state.jobs.get(&id) else {
        return error_response(StatusCode::NOT_FOUND, "render job not found");
    };
    match job.status.as_str() {
        "failed" => error_response(
            StatusCode::CONFLICT,
            job.error
                .unwrap_or_else(|| "render job failed without an error message".to_owned()),
        ),
        "completed" => {
            let Some(path) = job.output.filter(|path| path.is_file()) else {
                return error_response(
                    StatusCode::INTERNAL_SERVER_ERROR,
                    "job is completed but its output file is missing",
                );
            };
            match tokio::fs::read(path).await {
                Ok(bytes) => ([(header::CONTENT_TYPE, "video/mp4")], bytes).into_response(),
                Err(error) => error_response(
                    StatusCode::INTERNAL_SERVER_ERROR,
                    format!("could not read completed video: {error}"),
                ),
            }
        }
        _ => error_response(StatusCode::CONFLICT, "video is not ready yet"),
    }
}

async fn voices_handler(State(state): State<RouterState>) -> Json<Value> {
    let engines = available_engines(&state.config);
    let engine_names = engines.iter().map(ToString::to_string).collect::<Vec<_>>();
    let mut voices = Vec::new();
    if engines.contains(&crate::audio::TtsEngine::Piper)
        && state
            .config
            .piper_dir
            .join("models/tr_TR-dfki-medium.onnx")
            .is_file()
    {
        voices.push(json!({"id": "tr_TR-dfki-medium", "engine": "piper"}));
    }
    Json(json!({"engines": engine_names, "voices": voices}))
}

fn error_response(status: StatusCode, message: impl Into<String>) -> Response {
    (status, Json(json!({"error": message.into()}))).into_response()
}

#[cfg(test)]
mod tests {
    use super::{health_response, validate_render_limits};
    use crate::config::test_config;
    use crate::engine::{natural_seconds, total_frames};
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
    fn validation_uses_the_shared_frame_budget() {
        let scenes = [1.25, 2.5]
            .iter()
            .enumerate()
            .map(|(index, duration)| {
                json!({
                    "id": format!("scene-{index}"),
                    "location": "Bakkal",
                    "time": "dawn",
                    "mood": "dingin",
                    "shot": "wide",
                    "duration": duration,
                    "background": {"kind": "shop", "palette": ["#f2c14e"]},
                    "camera": {"move": "static", "intensity": 0.0},
                    "beats": []
                })
            })
            .collect::<Vec<_>>();
        let input = json!({
            "version": 1,
            "title": "Frame budget",
            "logline": "Validation and rendering must agree",
            "language": "tr",
            "style": "cinematic-2d",
            "characters": [],
            "scenes": scenes,
            "audio": {"tts": false, "voice": null, "rate": 1.0, "music": false}
        });
        let storyboard = crate::schema::parse_storyboard(&input.to_string()).unwrap();
        let mut config = test_config();
        config.max_duration = 4;
        config.max_frames = 8;

        assert_eq!(natural_seconds(&storyboard), 3.75);
        assert_eq!(total_frames(&storyboard, 2), 8);
        assert_eq!(
            validate_render_limits(&storyboard, 2, 64, 64, &config),
            Ok(8)
        );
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
        let config = test_config();
        let expected = crate::audio::available_engines(&config)
            .iter()
            .map(ToString::to_string)
            .collect::<Vec<_>>();
        let response = health_response(&config);

        assert_eq!(response["tts"], json!(expected));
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
