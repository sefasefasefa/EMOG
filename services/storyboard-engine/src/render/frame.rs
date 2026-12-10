use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, OnceLock};

use ab_glyph::FontVec;
use tiny_skia::{Pixmap, Transform};

use super::{background, captions, characters, RenderConfig, RenderError};
use crate::schema::Storyboard;
use crate::timeline::{camera_at, FrameSlot};

static FONT_CACHE: OnceLock<Mutex<HashMap<PathBuf, Arc<FontVec>>>> = OnceLock::new();

pub fn find_font(configured: Option<&Path>) -> Option<PathBuf> {
    if let Some(path) = configured {
        return path.is_file().then(|| path.to_path_buf());
    }

    [
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\tahoma.ttf",
    ]
    .iter()
    .map(PathBuf::from)
    .find(|path| path.is_file())
}

pub fn render_frame(
    sb: &Storyboard,
    slot: &FrameSlot,
    cfg: &RenderConfig,
) -> Result<Vec<u8>, RenderError> {
    let mut pixmap = Pixmap::new(cfg.width, cfg.height).ok_or(RenderError::DrawFailed)?;
    let scene = sb
        .scenes
        .get(slot.scene_index)
        .ok_or(RenderError::DrawFailed)?;
    let beat = match slot.beat_index {
        Some(index) => Some(scene.beats.get(index).ok_or(RenderError::DrawFailed)?),
        None => None,
    };
    let font_path = find_font(cfg.font_path.as_deref()).ok_or(RenderError::FontMissing)?;
    let font = load_font(&font_path)?;
    let camera = camera_at(sb, slot.scene_index, slot.progress);
    if !camera.scale.is_finite()
        || camera.scale <= 0.0
        || !camera.offset_x.is_finite()
        || !camera.offset_y.is_finite()
    {
        return Err(RenderError::DrawFailed);
    }

    let width = cfg.width as f32;
    let height = cfg.height as f32;
    let translate_x = camera.offset_x * width + (1.0 - camera.scale) * width * 0.5;
    let translate_y = camera.offset_y * height + (1.0 - camera.scale) * height * 0.5;
    let camera_transform =
        Transform::from_scale(camera.scale, camera.scale).post_translate(translate_x, translate_y);

    background::draw(
        &mut pixmap,
        scene,
        background::scene_seed(scene),
        slot.progress,
        camera_transform,
    )?;
    characters::draw(&mut pixmap, &sb.characters, scene, slot, camera_transform)?;
    captions::draw(&mut pixmap, beat, &font)?;
    pixmap.encode_png().map_err(|_| RenderError::DrawFailed)
}

fn load_font(path: &Path) -> Result<Arc<FontVec>, RenderError> {
    let cache = FONT_CACHE.get_or_init(|| Mutex::new(HashMap::new()));
    let mut fonts = cache
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner());
    if let Some(font) = fonts.get(path) {
        return Ok(Arc::clone(font));
    }

    let bytes = std::fs::read(path).map_err(|_| RenderError::FontMissing)?;
    let font = Arc::new(FontVec::try_from_vec(bytes).map_err(|_| RenderError::DrawFailed)?);
    fonts.insert(path.to_path_buf(), Arc::clone(&font));
    Ok(font)
}

#[cfg(test)]
mod tests {
    use std::collections::HashSet;
    use std::path::{Path, PathBuf};
    use std::sync::Arc;

    use image::RgbaImage;

    use super::{find_font, load_font, render_frame};
    use crate::render::{RenderConfig, RenderError};
    use crate::schema::{parse_storyboard, Storyboard};
    use crate::timeline::FrameSlot;

    fn storyboard() -> Storyboard {
        parse_storyboard(include_str!("../../tests/fixtures/storyboard_valid.json"))
            .expect("the valid storyboard fixture must parse")
    }

    fn config() -> RenderConfig {
        RenderConfig {
            width: 640,
            height: 360,
            fps: 24,
            font_path: Some(PathBuf::from(r"C:\Windows\Fonts\segoeui.ttf")),
        }
    }

    fn slot(scene_index: usize, beat_index: Option<usize>) -> FrameSlot {
        FrameSlot {
            scene_index,
            beat_index,
            progress: 0.5,
        }
    }

    fn rendered(sb: &Storyboard, slot: &FrameSlot, cfg: &RenderConfig) -> Vec<u8> {
        render_frame(sb, slot, cfg).expect("the storyboard frame must render")
    }

    fn decoded(png: &[u8]) -> RgbaImage {
        assert!(!png.is_empty(), "the renderer returned no PNG bytes");
        image::load_from_memory(png)
            .expect("the renderer must return a valid PNG")
            .to_rgba8()
    }

    fn changed_pixels(left: &RgbaImage, right: &RgbaImage) -> usize {
        left.pixels()
            .zip(right.pixels())
            .filter(|(a, b)| a != b)
            .count()
    }

    #[test]
    fn render_is_deterministic() {
        let sb = storyboard();
        let slot = slot(0, Some(1));
        let cfg = config();

        let first = rendered(&sb, &slot, &cfg);
        let second = rendered(&sb, &slot, &cfg);

        assert_eq!(first, second);
    }

    #[test]
    fn frame_is_not_flat_color() {
        let image = decoded(&rendered(&storyboard(), &slot(0, Some(1)), &config()));
        let colors: HashSet<[u8; 4]> = image.pixels().map(|pixel| pixel.0).collect();

        assert!(
            colors.len() >= 8,
            "expected a content-bearing frame, found only {} colors",
            colors.len()
        );
    }

    #[test]
    fn static_camera_still_animates_with_progress() {
        // Kullanici videolari planner'dan hep "static" kamera ile geliyor;
        // kamera durdugunda bile karakterler/arkaplan beat progress ile hareket etmeli.
        let mut sb = storyboard();
        for scene in sb.scenes.iter_mut() {
            scene.camera.move_kind = "static".to_owned();
            scene.camera.intensity = 0.0;
        }
        let cfg = config();
        let early = FrameSlot {
            scene_index: 0,
            beat_index: Some(0),
            progress: 0.05,
        };
        let late = FrameSlot {
            scene_index: 0,
            beat_index: Some(0),
            progress: 0.95,
        };
        let a = decoded(&rendered(&sb, &early, &cfg));
        let b = decoded(&rendered(&sb, &late, &cfg));
        let changed = changed_pixels(&a, &b);
        assert!(
            changed > 500,
            "static kamera bile animasyon içermeli (karakter/arkaplan); değişen piksel: {changed}"
        );
    }

    #[test]
    fn turkish_caption_changes_pixels() {
        let original = storyboard();
        let mut turkish = original.clone();
        turkish.scenes[0].beats[1].text = "ĞÜŞİÖÇ".to_owned();

        let before = decoded(&rendered(&original, &slot(0, Some(1)), &config()));
        let after = decoded(&rendered(&turkish, &slot(0, Some(1)), &config()));

        assert!(changed_pixels(&before, &after) > 0);
    }

    #[test]
    fn missing_font_is_an_error() {
        let missing = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("target")
            .join(format!("missing-render-font-{}.ttf", std::process::id()));
        assert!(!missing.exists());
        let cfg = RenderConfig {
            font_path: Some(missing.clone()),
            ..config()
        };

        assert_eq!(find_font(Some(&missing)), None);
        assert_eq!(
            render_frame(&storyboard(), &slot(0, Some(1)), &cfg),
            Err(RenderError::FontMissing)
        );
    }

    #[test]
    fn different_scenes_render_differently() {
        let mut sb = storyboard();
        for scene in &mut sb.scenes {
            scene.camera.move_kind = "static".to_owned();
        }

        let first = rendered(&sb, &slot(0, Some(0)), &config());
        let second = rendered(&sb, &slot(1, Some(0)), &config());

        assert_ne!(first, second);
    }

    #[test]
    fn camera_motion_changes_pixels() {
        let sb = storyboard();
        let mut start = slot(0, Some(1));
        start.progress = 0.1;
        let mut end = start;
        end.progress = 0.9;

        let before = decoded(&rendered(&sb, &start, &config()));
        let after = decoded(&rendered(&sb, &end, &config()));

        assert!(changed_pixels(&before, &after) > 0);
    }

    #[test]
    fn title_beat_renders_large_centered_title() {
        let mut titled = storyboard();
        titled.scenes[0].beats[0].kind = "title".to_owned();
        titled.scenes[0].beats[0].text = "MERKEZ".to_owned();
        let mut blank = titled.clone();
        blank.scenes[0].beats[0].text.clear();
        let cfg = config();

        let title = decoded(&rendered(&titled, &slot(0, Some(0)), &cfg));
        let blank = decoded(&rendered(&blank, &slot(0, Some(0)), &cfg));
        let mut bounds: Option<(u32, u32, u32, u32)> = None;
        for y in 0..cfg.height / 4 {
            for x in 0..cfg.width {
                if title.get_pixel(x, y) != blank.get_pixel(x, y) {
                    bounds = Some(match bounds {
                        None => (x, y, x, y),
                        Some((min_x, min_y, max_x, max_y)) => {
                            (min_x.min(x), min_y.min(y), max_x.max(x), max_y.max(y))
                        }
                    });
                }
            }
        }

        let (min_x, _, max_x, max_y) = bounds.expect("title text must affect the top band");
        assert!(max_y < cfg.height / 4, "title must remain in the top band");
        assert!(max_x - min_x + 1 > 60, "title text must use a large font");
        let title_center = f64::from(min_x + max_x) / 2.0;
        let frame_center = f64::from(cfg.width - 1) / 2.0;
        assert!(
            (title_center - frame_center).abs() <= 12.0,
            "title center {title_center} was not centered in {frame_center}"
        );
    }

    #[test]
    fn dialogue_caption_includes_speaker_name() {
        let sb = storyboard();
        let mut explicitly_composed = sb.clone();
        let beat = &mut explicitly_composed.scenes[0].beats[1];
        beat.text = format!("Ali: {}", beat.text);
        beat.speaker = None;

        let with_speaker = rendered(&sb, &slot(0, Some(1)), &config());
        let composed_text = rendered(&explicitly_composed, &slot(0, Some(1)), &config());

        assert_eq!(with_speaker, composed_text);
    }

    #[test]
    fn render_is_deterministic_across_calls() {
        let sb = storyboard();
        let first = rendered(&sb, &slot(1, Some(1)), &config());
        let second = rendered(&sb, &slot(1, Some(1)), &config());

        assert_eq!(first, second);
    }

    #[test]
    fn zero_sized_frame_is_an_error() {
        let cfg = RenderConfig {
            width: 0,
            ..config()
        };

        assert_eq!(
            render_frame(&storyboard(), &slot(0, Some(1)), &cfg),
            Err(RenderError::DrawFailed)
        );
    }

    #[test]
    fn out_of_range_scene_is_an_error() {
        assert_eq!(
            render_frame(&storyboard(), &slot(999, None), &config()),
            Err(RenderError::DrawFailed)
        );
    }

    #[test]
    fn font_cache_serves_second_load_without_disk() {
        let source = config().font_path.expect("test font path");
        let directory = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("target")
            .join(format!("render-font-cache-{}", std::process::id()));
        std::fs::create_dir_all(&directory).expect("font cache test directory");
        let cached_path = directory.join("cached.ttf");
        std::fs::copy(&source, &cached_path).expect("copy test font");

        let first = load_font(&cached_path).expect("first font load must read the file");
        std::fs::remove_file(&cached_path).expect("remove the source after the first load");
        let second = load_font(&cached_path)
            .expect("second font load must succeed without the file on disk");

        assert!(Arc::ptr_eq(&first, &second));
        std::fs::remove_dir(directory).expect("clean font cache test directory");
    }

    #[test]
    fn malformed_color_is_an_error() {
        let mut sb = storyboard();
        sb.scenes[0].background.palette[0] = "not-a-color".to_owned();

        assert_eq!(
            render_frame(&sb, &slot(0, Some(1)), &config()),
            Err(RenderError::DrawFailed)
        );
    }

    #[test]
    fn camera_motion_does_not_move_caption_band() {
        let sb = storyboard();
        let cfg = config();
        let mut start = slot(0, Some(1));
        start.progress = 0.1;
        let mut end = start;
        end.progress = 0.9;
        let before = decoded(&rendered(&sb, &start, &cfg));
        let after = decoded(&rendered(&sb, &end, &cfg));
        let caption_y = cfg.height * 85 / 100;
        let changes = (caption_y..cfg.height)
            .flat_map(|y| (0..cfg.width).map(move |x| (x, y)))
            .filter(|(x, y)| before.get_pixel(*x, *y) != after.get_pixel(*x, *y))
            .count();

        assert_eq!(changes, 0, "the fixed caption band moved with the camera");
    }

    #[test]
    fn configured_font_path_does_not_fall_back_to_system_fonts() {
        let missing = Path::new(r"C:\Windows\Fonts\storyboard-font-that-does-not-exist.ttf");

        assert_eq!(find_font(Some(missing)), None);
    }

    // ==== Bulgu 1: Poison test - mutex recovery ====
    #[test]
    fn font_cache_recovers_from_poisoned_mutex() {
        // First, populate the cache with a valid font
        let source = config().font_path.expect("test font path");
        let _ = load_font(&source).expect("initial font load must succeed");

        // Now poison the mutex by panicking while holding the lock
        let cache = super::FONT_CACHE.get().expect("cache must be initialized");
        let poisoned = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _guard = cache.lock().expect("lock before panic");
            panic!("deliberate panic to poison the mutex");
        }));

        // Verify the panic actually occurred
        assert!(
            poisoned.is_err(),
            "panic must have been caught to poison the mutex"
        );

        // After poisoning, load_font should still work (recover from poison)
        let recovered = load_font(&source);
        assert!(
            recovered.is_ok(),
            "load_font must recover from poisoned mutex, got: {:?}",
            recovered
        );
    }

    // ==== Bulgu 2: NaN/infinity camera guard test ====
    #[test]
    fn nan_camera_progress_returns_draw_failed() {
        let sb = storyboard();
        let cfg = config();
        let nan_slot = FrameSlot {
            scene_index: 0,
            beat_index: Some(0),
            progress: f32::NAN,
        };

        let result = render_frame(&sb, &nan_slot, &cfg);
        assert_eq!(
            result,
            Err(RenderError::DrawFailed),
            "NaN progress must trigger DrawFailed guard"
        );
    }

    #[test]
    fn infinite_camera_progress_returns_draw_failed() {
        let sb = storyboard();
        let cfg = config();
        let inf_slot = FrameSlot {
            scene_index: 0,
            beat_index: Some(0),
            progress: f32::INFINITY,
        };

        let result = render_frame(&sb, &inf_slot, &cfg);
        assert_eq!(
            result,
            Err(RenderError::DrawFailed),
            "Infinite progress must trigger DrawFailed guard"
        );
    }

    #[test]
    fn negative_infinite_camera_progress_returns_draw_failed() {
        let sb = storyboard();
        let cfg = config();
        let neg_inf_slot = FrameSlot {
            scene_index: 0,
            beat_index: Some(0),
            progress: f32::NEG_INFINITY,
        };

        let result = render_frame(&sb, &neg_inf_slot, &cfg);
        assert_eq!(
            result,
            Err(RenderError::DrawFailed),
            "Negative infinite progress must trigger DrawFailed guard"
        );
    }

    // ==== Bulgu 3: Edge case tests ====
    #[test]
    fn empty_caption_text_renders_successfully() {
        let mut sb = storyboard();
        // Set beat text to empty
        sb.scenes[0].beats[1].text.clear();
        let cfg = config();
        let slot = FrameSlot {
            scene_index: 0,
            beat_index: Some(1),
            progress: 0.5,
        };

        // Should not panic, should render successfully
        let result = render_frame(&sb, &slot, &cfg);
        assert!(
            result.is_ok(),
            "empty caption text must render successfully"
        );
        let png = result.unwrap();
        assert!(!png.is_empty(), "rendered PNG must not be empty");
    }

    #[test]
    fn overlong_caption_text_renders_successfully() {
        let mut sb = storyboard();
        // Set beat text to a very long string that won't fit
        sb.scenes[0].beats[1].text = "A".repeat(500);
        let cfg = config();
        let slot = FrameSlot {
            scene_index: 0,
            beat_index: Some(1),
            progress: 0.5,
        };

        // Should not panic, should render successfully (text gets truncated)
        let result = render_frame(&sb, &slot, &cfg);
        assert!(
            result.is_ok(),
            "overlong caption text must render successfully (truncated)"
        );
        let png = result.unwrap();
        assert!(!png.is_empty(), "rendered PNG must not be empty");
    }
}
