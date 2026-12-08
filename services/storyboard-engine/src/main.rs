use std::net::SocketAddr;

use axum::Router;
use tracing_subscriber::fmt;

use storyboard_engine::config::from_env;
use storyboard_engine::api::{router, set_config};

#[tokio::main]
async fn main() {
    // Initialize tracing
    fmt::init();

    let config = from_env();

    // Set the global config for API routes
    set_config(config.clone());

    let router = router();

    let bind_addr: SocketAddr = config.bind;

    tracing::info!("Starting storyboard-engine on {}", bind_addr);

    let listener = tokio::net::TcpListener::bind(bind_addr)
        .await
        .expect("Failed to bind to address");

    axum::serve(listener, router.into_make_service())
        .await
        .expect("Server error");
}