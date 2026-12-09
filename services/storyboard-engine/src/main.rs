use std::net::SocketAddr;

use tracing_subscriber::fmt;

use storyboard_engine::api::{router, AppState};
use storyboard_engine::config::Config;

#[tokio::main]
async fn main() {
    // Initialize tracing
    fmt::init();

    let config = Config::from_env();
    let state = AppState {
        config: config.clone(),
    };

    let router = router(state);

    let bind_addr: SocketAddr = config.bind;

    tracing::info!("Starting storyboard-engine on {}", bind_addr);

    let listener = tokio::net::TcpListener::bind(bind_addr)
        .await
        .expect("Failed to bind to address");

    axum::serve(listener, router.into_make_service())
        .await
        .expect("Server error");
}
