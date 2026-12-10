use std::path::PathBuf;

mod background;
mod captions;
mod characters;
mod frame;
mod palette;

pub use frame::{find_font, render_frame};

#[derive(Debug, Clone)]
pub struct RenderConfig {
    pub width: u32,
    pub height: u32,
    pub fps: u32,
    pub font_path: Option<PathBuf>,
}

#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum RenderError {
    #[error("no usable storyboard font was found")]
    FontMissing,
    #[error("storyboard frame drawing failed")]
    DrawFailed,
}
