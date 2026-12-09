use std::collections::{BTreeSet, HashMap};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use serde_json::{json, Value};
use storyboard_engine::api::{router_with_job_store, AppState};
use storyboard_engine::audio::{available_engines, TtsEngine};
use storyboard_engine::config::Config;
use storyboard_engine::engine::{measure_speech_seconds, prepare_narration};
use storyboard_engine::job::{JobStore, RenderJob};
use storyboard_engine::schema::parse_storyboard;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::task::JoinHandle;

const FFMPEG: &str = r"C:\Users\Administrator\Desktop\emog\.venv\Lib\site-packages\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v9.0.2.exe";
const TOKEN: &str = "test-engine-token";

struct TestServer {
    address: std::net::SocketAddr,
    task: JoinHandle<()>,
}

impl Drop for TestServer {
    fn drop(&mut self) {
        self.task.abort();
    }
}

struct TestResponse {
    status: u16,
    headers: HashMap<String, String>,
    body: Vec<u8>,
}

impl TestResponse {
    fn json(&self) -> Value {
        serde_json::from_slice(&self.body).unwrap_or_else(|error| {
            panic!(
                "response was not JSON (status {}, body {:?}): {error}",
                self.status,
                String::from_utf8_lossy(&self.body)
            )
        })
    }

    fn content_type(&self) -> Option<&str> {
        self.headers.get("content-type").map(String::as_str)
    }
}

fn test_config() -> Config {
    test_config_with(None, 300, 3600)
}

fn test_config_with(token: Option<&str>, max_duration: u32, max_frames: u32) -> Config {
    assert!(
        PathBuf::from(FFMPEG).is_file(),
        "the real test ffmpeg is missing: {FFMPEG}"
    );
    let token = token.map(str::to_owned);
    let ffmpeg = FFMPEG.to_owned();
    Config::from_env_with(|key| match key {
        "EMOG_STORYBOARD_FFMPEG" => Some(ffmpeg.clone()),
        "EMOG_STORYBOARD_ENGINE_TOKEN" => token.clone(),
        "EMOG_STORYBOARD_FONT" => Some(r"C:\Windows\Fonts\segoeui.ttf".to_owned()),
        "EMOG_STORYBOARD_MAX_DURATION" => Some(max_duration.to_string()),
        "EMOG_STORYBOARD_MAX_FRAMES" => Some(max_frames.to_string()),
        _ => None,
    })
}

async fn spawn_server(config: Config) -> (TestServer, Arc<JobStore>) {
    let jobs = Arc::new(JobStore::new());
    let app = router_with_job_store(
        AppState {
            config: config.clone(),
        },
        jobs.clone(),
    );
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap();
    let task = tokio::spawn(async move {
        axum::serve(listener, app.into_make_service())
            .await
            .unwrap();
    });
    (TestServer { address, task }, jobs)
}

async fn request(
    address: std::net::SocketAddr,
    method: &str,
    path: &str,
    token: Option<&str>,
    content_type: Option<&str>,
    body: Vec<u8>,
) -> TestResponse {
    tokio::time::timeout(
        Duration::from_secs(15),
        request_inner(address, method, path, token, content_type, body),
    )
    .await
    .expect("HTTP request timed out")
}

async fn request_inner(
    address: std::net::SocketAddr,
    method: &str,
    path: &str,
    token: Option<&str>,
    content_type: Option<&str>,
    body: Vec<u8>,
) -> TestResponse {
    let mut stream = TcpStream::connect(address).await.unwrap();
    let mut request = format!(
        "{method} {path} HTTP/1.1\r\nHost: {address}\r\nConnection: close\r\nContent-Length: {}\r\n",
        body.len()
    );
    if let Some(token) = token {
        request.push_str(&format!("X-Engine-Token: {token}\r\n"));
    }
    if let Some(content_type) = content_type {
        request.push_str(&format!("Content-Type: {content_type}\r\n"));
    }
    request.push_str("\r\n");
    stream.write_all(request.as_bytes()).await.unwrap();
    stream.write_all(&body).await.unwrap();

    let mut bytes = Vec::new();
    tokio::time::timeout(Duration::from_secs(15), stream.read_to_end(&mut bytes))
        .await
        .expect("HTTP response timed out")
        .unwrap();
    parse_response(bytes)
}

fn parse_response(bytes: Vec<u8>) -> TestResponse {
    let header_end = bytes
        .windows(4)
        .position(|window| window == b"\r\n\r\n")
        .expect("HTTP response has no header terminator");
    let header = String::from_utf8(bytes[..header_end].to_vec()).unwrap();
    let mut lines = header.split("\r\n");
    let status = lines
        .next()
        .and_then(|line| line.split_whitespace().nth(1))
        .and_then(|status| status.parse::<u16>().ok())
        .expect("HTTP response has no numeric status");
    let headers = lines
        .filter_map(|line| line.split_once(':'))
        .map(|(name, value)| (name.to_ascii_lowercase(), value.trim().to_owned()))
        .collect::<HashMap<_, _>>();
    let body = &bytes[header_end + 4..];
    let body = if headers
        .get("transfer-encoding")
        .is_some_and(|value| value.eq_ignore_ascii_case("chunked"))
    {
        decode_chunked(body)
    } else {
        body.to_vec()
    };
    TestResponse {
        status,
        headers,
        body,
    }
}

fn decode_chunked(mut bytes: &[u8]) -> Vec<u8> {
    let mut decoded = Vec::new();
    loop {
        let line_end = bytes
            .windows(2)
            .position(|window| window == b"\r\n")
            .expect("chunk has no size terminator");
        let size = usize::from_str_radix(
            std::str::from_utf8(&bytes[..line_end])
                .unwrap()
                .split(';')
                .next()
                .unwrap(),
            16,
        )
        .unwrap();
        bytes = &bytes[line_end + 2..];
        if size == 0 {
            break;
        }
        decoded.extend_from_slice(&bytes[..size]);
        bytes = &bytes[size + 2..];
    }
    decoded
}

async fn get(server: &TestServer, path: &str, token: Option<&str>) -> TestResponse {
    request(server.address, "GET", path, token, None, Vec::new()).await
}

async fn post_json(
    server: &TestServer,
    path: &str,
    token: Option<&str>,
    body: &Value,
) -> TestResponse {
    request(
        server.address,
        "POST",
        path,
        token,
        Some("application/json"),
        serde_json::to_vec(body).unwrap(),
    )
    .await
}

fn storyboard(tts: bool) -> Value {
    json!({
        "version": 1,
        "title": "Kısa film",
        "logline": "Gerçek motor sınaması",
        "language": "tr",
        "style": "cinematic-2d",
        "characters": [],
        "scenes": [{
            "id": "scene-1",
            "location": "Bakkal",
            "time": "dawn",
            "mood": "dingin",
            "shot": "wide",
            "duration": 1.0,
            "background": {"kind": "shop", "palette": ["#f2c14e", "#3d405b"]},
            "camera": {"move": "static", "intensity": 0.0},
            "beats": [{
                "kind": "dialogue",
                "speaker": "Ali",
                "text": "Kısa bir seslendirme.",
                "duration": 1.0
            }]
        }],
        "audio": {"tts": tts, "voice": null, "rate": 1.0, "music": false}
    })
}

fn render_body(tts: bool) -> Value {
    json!({"storyboard": storyboard(tts), "fps": 2, "width": 64, "height": 64})
}

async fn submit_render(server: &TestServer, body: &Value) -> String {
    let response = post_json(server, "/v1/render", Some(TOKEN), body).await;
    assert_eq!(response.status, 202, "submit: {:?}", response.json());
    response.json()["job_id"]
        .as_str()
        .expect("202 response must contain a job_id")
        .to_owned()
}

async fn wait_for_terminal(server: &TestServer, job_id: &str) -> Value {
    let deadline = tokio::time::Instant::now() + Duration::from_secs(60);
    loop {
        let response = get(server, &format!("/v1/render/{job_id}"), Some(TOKEN)).await;
        assert_eq!(response.status, 200);
        let status = response.json();
        match status["status"].as_str() {
            Some("completed" | "failed") => return status,
            Some("queued" | "running") => {}
            other => panic!("invalid job status {other:?}: {status}"),
        }
        assert!(
            tokio::time::Instant::now() < deadline,
            "job timed out: {status}"
        );
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
}

async fn render_completed(server: &TestServer, body: &Value) -> (String, Value) {
    let job_id = submit_render(server, body).await;
    let status = wait_for_terminal(server, &job_id).await;
    assert_eq!(status["status"], "completed", "render failed: {status}");
    (job_id, status)
}

fn manual_job(id: &str, status: &str) -> RenderJob {
    RenderJob {
        id: id.to_owned(),
        status: status.to_owned(),
        progress: if status == "completed" { 100 } else { 0 },
        error: None,
        output: None,
        manifest: None,
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn render_endpoint_returns_job_and_video() {
    let (server, jobs) = spawn_server(test_config_with(Some(TOKEN), 300, 3600)).await;
    let (job_id, status) = render_completed(&server, &render_body(true)).await;
    assert_eq!(status["progress"], 100);
    assert_eq!(status["error"], Value::Null);
    assert_eq!(status["manifest"]["renderer"], "storyboard-2d");
    assert_eq!(status["manifest"]["frames"], 2);
    assert_eq!(status["manifest"]["duration"], 1.0);
    println!("TASK9_REAL_MANIFEST={}", status["manifest"]);

    let job = jobs.get(&job_id).expect("completed job must be stored");
    assert!(job.output.as_ref().is_some_and(|path| path.is_file()));

    let response = get(&server, &format!("/v1/render/{job_id}/video"), Some(TOKEN)).await;
    assert_eq!(response.status, 200, "video: {:?}", response.json());
    assert_eq!(response.content_type(), Some("video/mp4"));
    assert!(response.body.len() > 12);
    assert_eq!(&response.body[4..8], b"ftyp", "real MP4 magic is required");
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn wrong_token_is_rejected() {
    let (server, jobs) = spawn_server(test_config_with(Some(TOKEN), 300, 3600)).await;
    let response = post_json(&server, "/v1/render", Some("wrong"), &render_body(false)).await;
    assert_eq!(response.status, 401);
    assert!(response.json()["error"].is_string());
    assert_eq!(jobs.len(), 0);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn missing_token_is_rejected_when_configured() {
    let (server, _) = spawn_server(test_config_with(Some(TOKEN), 300, 3600)).await;
    for path in [
        "/v1/voices",
        "/v1/render/unknown",
        "/v1/render/unknown/video",
    ] {
        let response = get(&server, path, None).await;
        assert_eq!(response.status, 401, "path {path}");
        assert!(response.json()["error"].is_string());
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn invalid_storyboard_is_rejected() {
    let (server, jobs) = spawn_server(test_config()).await;
    let mut body = render_body(false);
    body["storyboard"]["unexpected"] = json!("closed schema");
    let response = post_json(&server, "/v1/render", None, &body).await;
    assert_eq!(response.status, 400);
    assert!(response.json()["error"]
        .as_str()
        .is_some_and(|message| message.contains("unexpected")));
    assert_eq!(jobs.len(), 0, "rejected input must not create a job");
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn unknown_job_returns_404() {
    let (server, _) = spawn_server(test_config()).await;
    for path in [
        "/v1/render/yok-boyle-bir-id",
        "/v1/render/yok-boyle-bir-id/video",
    ] {
        let response = get(&server, path, None).await;
        assert_eq!(response.status, 404);
        assert!(response.json()["error"].is_string());
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn video_is_not_ready_returns_409() {
    let (server, jobs) = spawn_server(test_config()).await;
    jobs.insert(manual_job("queued-job", "queued"));
    jobs.insert(manual_job("running-job", "running"));
    for id in ["queued-job", "running-job"] {
        let response = get(&server, &format!("/v1/render/{id}/video"), None).await;
        assert_eq!(response.status, 409);
        assert!(response.json()["error"].is_string());
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn odd_dimensions_are_rejected() {
    let (server, jobs) = spawn_server(test_config()).await;
    for (field, value) in [("width", 63), ("height", 63)] {
        let mut body = render_body(false);
        body[field] = json!(value);
        let response = post_json(&server, "/v1/render", None, &body).await;
        assert_eq!(response.status, 400, "{field} must be even");
        assert!(response.json()["error"]
            .as_str()
            .is_some_and(|message| message.contains("even")));
    }
    assert_eq!(jobs.len(), 0);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn frame_budget_over_limit_is_rejected() {
    let (server, jobs) = spawn_server(test_config_with(None, 300, 1)).await;
    let response = post_json(&server, "/v1/render", None, &render_body(false)).await;
    assert_eq!(response.status, 400);
    assert!(response.json()["error"]
        .as_str()
        .is_some_and(|message| message.contains("1")));
    assert_eq!(jobs.len(), 0);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn voices_endpoint_does_not_fabricate() {
    let config = test_config_with(Some(TOKEN), 300, 3600);
    let expected_engines = available_engines(&config)
        .iter()
        .map(ToString::to_string)
        .collect::<Vec<_>>();
    let model_exists = config
        .piper_dir
        .join("models/tr_TR-dfki-medium.onnx")
        .is_file();
    let (server, _) = spawn_server(config).await;
    let response = get(&server, "/v1/voices", Some(TOKEN)).await;
    assert_eq!(response.status, 200);
    let payload = response.json();
    assert_eq!(payload["engines"], json!(expected_engines));
    let voices = payload["voices"].as_array().unwrap();
    assert_eq!(voices.len(), usize::from(model_exists));
    if model_exists {
        assert_eq!(
            voices[0],
            json!({"id": "tr_TR-dfki-medium", "engine": "piper"})
        );
    }
    assert!(voices.iter().all(|voice| voice["engine"] != "sapi"));
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn health_lists_real_tts_engines() {
    let config = test_config_with(Some(TOKEN), 300, 3600);
    let expected = available_engines(&config)
        .iter()
        .map(ToString::to_string)
        .collect::<Vec<_>>();
    let (server, _) = spawn_server(config).await;
    let response = get(&server, "/v1/health", None).await;
    assert_eq!(response.status, 200, "health must not require a token");
    assert_eq!(response.json()["tts"], json!(expected));
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn malformed_json_body_returns_400() {
    let (server, jobs) = spawn_server(test_config()).await;
    let response = request(
        server.address,
        "POST",
        "/v1/render",
        None,
        Some("application/json"),
        b"{not-json".to_vec(),
    )
    .await;
    assert_eq!(response.status, 400);
    assert!(response.json()["error"].is_string());
    assert_eq!(jobs.len(), 0);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn unknown_body_field_is_rejected() {
    let (server, jobs) = spawn_server(test_config()).await;
    let mut body = render_body(false);
    body["unexpected"] = json!(true);
    let response = post_json(&server, "/v1/render", None, &body).await;
    assert_eq!(response.status, 400, "axum's default 422 must be mapped");
    assert!(response.json()["error"].is_string());
    assert_eq!(jobs.len(), 0);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn job_status_is_always_one_of_the_four_values() {
    let (server, _) = spawn_server(test_config()).await;
    let job_id = submit_render(&server, &render_body(false)).await;
    let deadline = tokio::time::Instant::now() + Duration::from_secs(60);
    let mut seen = std::collections::BTreeSet::new();
    loop {
        let payload = get(&server, &format!("/v1/render/{job_id}"), None)
            .await
            .json();
        let status = payload["status"].as_str().unwrap();
        assert!(["queued", "running", "completed", "failed"].contains(&status));
        seen.insert(status.to_owned());
        if status == "completed" {
            break;
        }
        assert_ne!(status, "failed", "render failed: {payload}");
        assert!(tokio::time::Instant::now() < deadline);
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    assert!(seen.contains("completed"));
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn manifest_reports_real_audio_engine() {
    let config = test_config();
    let engines = available_engines(&config);
    let (server, _) = spawn_server(config).await;
    let (_, status) = render_completed(&server, &render_body(true)).await;
    let audio = &status["manifest"]["audio"];
    assert_eq!(audio["enabled"], true);
    let reported = audio["engine"].as_str().unwrap();
    if engines.is_empty() {
        assert_eq!(reported, "none", "the none fallback must not be hidden");
    } else {
        assert!(engines.iter().any(|engine| engine.to_string() == reported));
    }
    assert!(audio["truncated"].is_boolean());
}

fn has_absolute_path_pattern(text: &str) -> bool {
    let bytes = text.as_bytes();
    let windows_drive = bytes.windows(3).any(|window| {
        window[0].is_ascii_alphabetic() && window[1] == b':' && matches!(window[2], b'\\' | b'/')
    });
    let posix_root = bytes.iter().enumerate().any(|(index, byte)| {
        *byte == b'/'
            && (index == 0
                || matches!(
                    bytes[index - 1],
                    b' ' | b'\t' | b'\r' | b'\n' | b'=' | b'(' | b'[' | b'{' | b'\'' | b'"'
                ))
            && bytes
                .get(index + 1)
                .is_some_and(|next| !next.is_ascii_whitespace())
    });
    windows_drive || posix_root || text.starts_with(r"\\")
}

fn find_path_leak(value: &Value, job_dir: &Path, output: &Path) -> Option<String> {
    fn normalize(text: &str) -> String {
        text.replace('\\', "/").to_ascii_lowercase()
    }

    fn inspect_text(text: &str, forbidden: &[String]) -> Option<String> {
        let normalized = normalize(text);
        if forbidden.iter().any(|part| normalized.contains(part)) || has_absolute_path_pattern(text)
        {
            Some(text.to_owned())
        } else {
            None
        }
    }

    fn scan(value: &Value, forbidden: &[String]) -> Option<String> {
        match value {
            Value::Object(object) => object.iter().find_map(|(key, value)| {
                inspect_text(key, forbidden).or_else(|| scan(value, forbidden))
            }),
            Value::Array(array) => array.iter().find_map(|value| scan(value, forbidden)),
            Value::String(text) => inspect_text(text, forbidden),
            _ => None,
        }
    }

    let mut forbidden = vec![
        normalize(&job_dir.to_string_lossy()),
        normalize(&output.to_string_lossy()),
    ];
    if let Some(file_name) = output.file_name() {
        forbidden.push(normalize(&file_name.to_string_lossy()));
    }
    scan(value, &forbidden)
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn manifest_never_exposes_output_path() {
    let (server, jobs) = spawn_server(test_config()).await;
    let job_dir = PathBuf::from(r"C:\secret");
    let output = job_dir.join("server-output.mp4");
    let mut job = manual_job("private-output", "running");
    job.output = Some(output.clone());
    job.manifest = Some(json!({
        "renderer": "storyboard-2d",
        "fps": 2,
        "frames": 2,
        "duration": 1.0,
        "audio": {"engine": "none", "enabled": false, "truncated": false},
        "storyboard": storyboard(false),
    }));
    jobs.insert(job);
    let response = get(&server, "/v1/render/private-output", None).await;
    assert_eq!(response.status, 200);
    let payload = response.json();
    let object = payload.as_object().unwrap();
    assert_eq!(
        object.keys().map(String::as_str).collect::<BTreeSet<_>>(),
        ["error", "manifest", "progress", "status"]
            .into_iter()
            .collect()
    );
    assert_eq!(
        payload["manifest"]
            .as_object()
            .unwrap()
            .keys()
            .map(String::as_str)
            .collect::<BTreeSet<_>>(),
        [
            "audio",
            "duration",
            "fps",
            "frames",
            "renderer",
            "storyboard"
        ]
        .into_iter()
        .collect()
    );
    assert!(payload["error"].is_null() || payload["error"].is_string());
    assert_eq!(find_path_leak(&payload, &job_dir, &output), None);

    assert!(find_path_leak(&json!({"error": "server-output.mp4"}), &job_dir, &output).is_some());
    assert!(find_path_leak(
        &json!({"manifest": {"nested": [{"detail": "write /var/private/other.bin"}]}}),
        &job_dir,
        &output
    )
    .is_some());
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn missing_content_type_and_wrong_body_types_return_400() {
    let (server, jobs) = spawn_server(test_config()).await;
    let body = serde_json::to_vec(&render_body(false)).unwrap();
    let missing_type = request(server.address, "POST", "/v1/render", None, None, body).await;
    assert_eq!(
        missing_type.status, 400,
        "axum's default 415 must be mapped"
    );

    let mut wrong_type = render_body(false);
    wrong_type["fps"] = json!("2");
    let wrong_type = post_json(&server, "/v1/render", None, &wrong_type).await;
    assert_eq!(wrong_type.status, 400, "axum's default 422 must be mapped");
    assert_eq!(jobs.len(), 0);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn render_parameter_limits_are_rejected_without_clamping() {
    let (server, jobs) = spawn_server(test_config()).await;
    for (field, value) in [
        ("fps", 0),
        ("fps", 61),
        ("width", 14),
        ("width", 3842),
        ("height", 14),
        ("height", 3842),
    ] {
        let mut body = render_body(false);
        body[field] = json!(value);
        let response = post_json(&server, "/v1/render", None, &body).await;
        assert_eq!(response.status, 400, "{field}={value}");
        assert!(response.json()["error"].is_string());
    }
    assert_eq!(jobs.len(), 0);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn duration_budget_over_limit_is_rejected() {
    let (server, jobs) = spawn_server(test_config_with(None, 0, 3600)).await;
    let response = post_json(&server, "/v1/render", None, &render_body(false)).await;
    assert_eq!(response.status, 400);
    assert!(response.json()["error"]
        .as_str()
        .is_some_and(|message| message.contains("duration")));
    assert_eq!(jobs.len(), 0);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn failed_job_has_consistent_video_response() {
    let (server, jobs) = spawn_server(test_config()).await;
    let mut job = manual_job("failed-job", "failed");
    job.error = Some("encoder exploded".to_owned());
    jobs.insert(job);
    let response = get(&server, "/v1/render/failed-job/video", None).await;
    assert_eq!(response.status, 409);
    assert!(response.json()["error"]
        .as_str()
        .is_some_and(|message| message.contains("encoder exploded")));
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn completed_job_with_missing_file_returns_500() {
    let (server, jobs) = spawn_server(test_config()).await;
    let mut job = manual_job("missing-file", "completed");
    job.output = Some(std::env::temp_dir().join("definitely-not-a-storyboard-output.mp4"));
    jobs.insert(job);
    let response = get(&server, "/v1/render/missing-file/video", None).await;
    assert_eq!(response.status, 500);
    assert!(response.json()["error"].is_string());
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn missing_ffmpeg_marks_job_failed_instead_of_running_forever() {
    let mut config = test_config();
    config.ffmpeg = Some(std::env::temp_dir().join("missing-storyboard-ffmpeg.exe"));
    let (server, jobs) = spawn_server(config).await;
    let job_id = submit_render(&server, &render_body(false)).await;
    let status = wait_for_terminal(&server, &job_id).await;
    assert_eq!(status["status"], "failed");
    assert_eq!(
        status["error"],
        "ffmpeg not found; configure EMOG_STORYBOARD_FFMPEG"
    );
    assert!(jobs.get(&job_id).unwrap().output.is_none());
    let video = get(&server, &format!("/v1/render/{job_id}/video"), None).await;
    assert_eq!(video.status, 409);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn tts_disabled_produces_video_only_mp4() {
    let config = test_config();
    let ffmpeg = config.ffmpeg_path().unwrap();
    let (server, jobs) = spawn_server(config).await;
    let (job_id, status) = render_completed(&server, &render_body(false)).await;
    assert_eq!(
        status["manifest"]["audio"],
        json!({"engine": "none", "enabled": false, "truncated": false})
    );
    let output = jobs.get(&job_id).unwrap().output.unwrap();
    let inspection = std::process::Command::new(ffmpeg)
        .arg("-i")
        .arg(output)
        .output()
        .unwrap();
    let stderr = String::from_utf8_lossy(&inspection.stderr);
    assert!(stderr.contains(": Video:"), "ffmpeg output: {stderr}");
    assert!(!stderr.contains(": Audio:"), "ffmpeg output: {stderr}");
}

#[test]
fn wav_measurement_walks_riff_chunks() {
    let samples = [0_i16, 1_000, 0, 2_000, 0];
    let mut wav = Vec::new();
    wav.extend_from_slice(b"RIFF");
    wav.extend_from_slice(&0_u32.to_le_bytes());
    wav.extend_from_slice(b"WAVE");
    wav.extend_from_slice(b"JUNK");
    wav.extend_from_slice(&3_u32.to_le_bytes());
    wav.extend_from_slice(b"abc\0");
    wav.extend_from_slice(b"fmt ");
    wav.extend_from_slice(&16_u32.to_le_bytes());
    wav.extend_from_slice(&1_u16.to_le_bytes());
    wav.extend_from_slice(&1_u16.to_le_bytes());
    wav.extend_from_slice(&44_100_u32.to_le_bytes());
    wav.extend_from_slice(&88_200_u32.to_le_bytes());
    wav.extend_from_slice(&2_u16.to_le_bytes());
    wav.extend_from_slice(&16_u16.to_le_bytes());
    wav.extend_from_slice(b"LIST");
    wav.extend_from_slice(&4_u32.to_le_bytes());
    wav.extend_from_slice(b"INFO");
    wav.extend_from_slice(b"data");
    wav.extend_from_slice(&10_u32.to_le_bytes());
    for sample in samples {
        wav.extend_from_slice(&sample.to_le_bytes());
    }
    let riff_size = (wav.len() - 8) as u32;
    wav[4..8].copy_from_slice(&riff_size.to_le_bytes());

    let measured = measure_speech_seconds(&wav).unwrap();
    assert!((measured - 4.0 / 44_100.0).abs() < 0.000_001);
}

#[test]
fn wav_measurement_rejects_inconsistent_byte_rate_and_block_align() {
    for (field, byte_rate, block_align) in [
        ("byte_rate", 44_100_u32, 2_u16),
        ("block_align", 88_200_u32, 1_u16),
    ] {
        let mut wav = Vec::new();
        wav.extend_from_slice(b"RIFF");
        wav.extend_from_slice(&0_u32.to_le_bytes());
        wav.extend_from_slice(b"WAVE");
        wav.extend_from_slice(b"fmt ");
        wav.extend_from_slice(&16_u32.to_le_bytes());
        wav.extend_from_slice(&1_u16.to_le_bytes());
        wav.extend_from_slice(&1_u16.to_le_bytes());
        wav.extend_from_slice(&44_100_u32.to_le_bytes());
        wav.extend_from_slice(&byte_rate.to_le_bytes());
        wav.extend_from_slice(&block_align.to_le_bytes());
        wav.extend_from_slice(&16_u16.to_le_bytes());
        wav.extend_from_slice(b"data");
        wav.extend_from_slice(&4_u32.to_le_bytes());
        wav.extend_from_slice(&1_000_i16.to_le_bytes());
        wav.extend_from_slice(&0_i16.to_le_bytes());
        let riff_size = (wav.len() - 8) as u32;
        wav[4..8].copy_from_slice(&riff_size.to_le_bytes());

        let error = match measure_speech_seconds(&wav) {
            Ok(measured) => {
                panic!("WAV with inconsistent {field} was accepted: measured {measured} seconds")
            }
            Err(error) => error,
        };
        assert_eq!(error, "WAV format is internally inconsistent");
    }
}

#[test]
fn narration_is_measured_shifted_and_padded_without_overlap() {
    let config = test_config();
    assert!(available_engines(&config).contains(&TtsEngine::Piper));
    let mut input = storyboard(true);
    input["scenes"][0]["beats"] = json!([
        {"kind": "dialogue", "speaker": "Ali", "text": "Bu ilk cümle zaman aralığından çok daha uzun sürecek biçimde kasıtlı olarak yazılmıştır.", "duration": 0.5},
        {"kind": "narration", "speaker": null, "text": "İkinci seslendirme.", "duration": 0.5}
    ]);
    let storyboard = parse_storyboard(&input.to_string()).unwrap();

    let plan = prepare_narration(&storyboard, 4, 4, &config)
        .unwrap()
        .expect("narration must be enabled");
    assert_eq!(plan.clips.len(), 2);
    assert_eq!(plan.measured_durations.len(), 2);
    assert_eq!(plan.clips[0].start, 0.0);
    // The measured 5.375 s narration leaves a 10x margin over this 0.5 s slot.
    assert!(plan.measured_durations[0] > 0.5, "test must force a shift");
    for (clip, measured) in plan.clips.iter().zip(&plan.measured_durations) {
        assert!(clip.duration + 0.000_01 >= *measured);
    }
    assert!(plan.clips[1].start + 0.000_01 >= plan.clips[0].start + plan.measured_durations[0]);
    let last = plan.clips.last().unwrap();
    assert!(
        last.start + last.duration >= 1.0,
        "master WAV must cover video"
    );
    assert!(
        plan.truncated,
        "speech exceeding one second must be reported"
    );
    println!(
        "TASK9_MEASURED_DURATIONS={:?}; FINAL_CLIPS={:?}",
        plan.measured_durations, plan.clips
    );
}

#[test]
fn only_nonempty_dialogue_and_narration_beats_are_synthesized() {
    let config = test_config();
    let mut input = storyboard(true);
    input["scenes"][0]["beats"] = json!([
        {"kind": "action", "speaker": null, "text": "Action is not speech.", "duration": 0.2},
        {"kind": "title", "speaker": null, "text": "A title is not speech.", "duration": 0.2},
        {"kind": "dialogue", "speaker": "Ali", "text": "Konuşma.", "duration": 0.3},
        {"kind": "narration", "speaker": null, "text": "Anlatım.", "duration": 0.3}
    ]);
    let mut storyboard = parse_storyboard(&input.to_string()).unwrap();
    storyboard.scenes[0].beats[0].text.clear();
    storyboard.scenes[0]
        .beats
        .push(storyboard_engine::schema::Beat {
            kind: "narration".to_owned(),
            speaker: None,
            text: String::new(),
            duration: 0.2,
        });

    let plan = prepare_narration(&storyboard, 10, 10, &config)
        .unwrap()
        .unwrap();
    assert_eq!(plan.clips.len(), 2);
    assert_eq!(plan.clips[0].text, "Konuşma.");
    assert_eq!(plan.clips[1].text, "Anlatım.");
}
