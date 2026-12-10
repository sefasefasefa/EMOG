use tiny_skia::{FillRule, Paint, PathBuilder, Pixmap, Rect, Shader, Transform};

use super::palette::{Rgb, ScenePalette};
use super::RenderError;
use crate::schema::{Character, Scene};
use crate::timeline::FrameSlot;

pub(super) fn draw(
    pixmap: &mut Pixmap,
    characters: &[Character],
    scene: &Scene,
    slot: &FrameSlot,
    transform: Transform,
) -> Result<(), RenderError> {
    let palette = ScenePalette::for_scene(scene)?;
    let width = pixmap.width() as f32;
    let height = pixmap.height() as f32;
    let count = characters.len();

    let beat = slot.beat_index.and_then(|i| scene.beats.get(i));
    let speaker_name = beat.and_then(|b| b.speaker.clone());
    let beat_kind = beat.map(|b| b.kind.as_str()).unwrap_or("narration");
    let t = slot.progress.clamp(0.0, 1.0);

    for (index, character) in characters.iter().enumerate() {
        let color = Rgb::parse(&character.palette).ok_or(RenderError::DrawFailed)?;
        let fraction = (index + 1) as f32 / (count + 1) as f32;
        let base_x = width * (0.20 + fraction * 0.60);
        let phase = index as f32 * 1.7;
        // herkes hafif idle salınım yapar (nefes/denge)
        let mut dx = (t * std::f32::consts::TAU + phase).sin() * width * 0.004;
        let mut dy = (t * std::f32::consts::TAU * 2.0 + phase).sin() * height * 0.0025;
        // mevcut beat'in konuşmacısı daha belirgin hareket eder
        if speaker_name.as_deref() == Some(character.name.as_str()) {
            match beat_kind {
                "action" => {
                    // beat boyunca sahne içinde yürür
                    dx += t * width * 0.10;
                    dy += (t * std::f32::consts::PI * 4.0).sin().abs() * height * 0.004;
                }
                "dialogue" => {
                    // konuşma: gövde/head hafif vuruş (bob)
                    dy += (t * std::f32::consts::TAU * 3.0).sin() * height * 0.006;
                }
                _ => {}
            }
        }
        draw_character(
            pixmap,
            character,
            base_x + dx,
            height * 0.84 + dy,
            height,
            color,
            palette.ground.darken(125),
            transform,
        )?;
    }
    Ok(())
}

#[allow(clippy::too_many_arguments)]
fn draw_character(
    pixmap: &mut Pixmap,
    character: &Character,
    x: f32,
    ground_y: f32,
    frame_height: f32,
    color: Rgb,
    shadow: Rgb,
    transform: Transform,
) -> Result<(), RenderError> {
    let body_height = frame_height
        * match character.silhouette.as_str() {
            "adult" => 0.32,
            "child" => 0.23,
            "elder" => 0.28,
            _ => return Err(RenderError::DrawFailed),
        };
    let head_radius = body_height * 0.13;
    let torso_top = ground_y - body_height * 0.70;
    let torso_bottom = ground_y - body_height * 0.27;
    let shoulder = body_height * 0.17;
    let waist = body_height * 0.13;

    let shadow_rect = Rect::from_xywh(
        x - body_height * 0.25,
        ground_y - body_height * 0.025,
        body_height * 0.50,
        body_height * 0.055,
    )
    .ok_or(RenderError::DrawFailed)?;
    let mut shadow_path = PathBuilder::new();
    shadow_path.push_oval(shadow_rect);
    fill_path(pixmap, shadow_path, shadow, transform)?;

    let mut torso = PathBuilder::new();
    torso.move_to(x - shoulder, torso_top);
    torso.line_to(x + shoulder, torso_top);
    torso.line_to(x + waist, torso_bottom);
    torso.line_to(x - waist, torso_bottom);
    torso.close();
    fill_path(pixmap, torso, color.lighten(14), transform)?;

    let leg_width = body_height * 0.085;
    for direction in [-1.0_f32, 1.0] {
        fill_rect(
            pixmap,
            x + direction * body_height * 0.075 - leg_width * 0.5,
            torso_bottom - body_height * 0.01,
            leg_width,
            body_height * 0.29,
            color.darken(208),
            transform,
        )?;

        let mut arm = PathBuilder::new();
        arm.move_to(
            x + direction * shoulder * 0.82,
            torso_top + body_height * 0.035,
        );
        arm.line_to(
            x + direction * shoulder * 1.15,
            torso_top + body_height * 0.06,
        );
        arm.line_to(
            x + direction * body_height * 0.25,
            torso_bottom - body_height * 0.04,
        );
        arm.line_to(
            x + direction * body_height * 0.20,
            torso_bottom - body_height * 0.015,
        );
        arm.close();
        fill_path(pixmap, arm, color, transform)?;
    }

    fill_circle(
        pixmap,
        x,
        torso_top - head_radius * 0.85,
        head_radius,
        color.lighten(34),
        transform,
    )?;

    if character.silhouette == "elder" {
        fill_rect(
            pixmap,
            x + body_height * 0.29,
            torso_top + body_height * 0.28,
            body_height * 0.025,
            body_height * 0.45,
            color.lighten(62),
            transform,
        )?;
        fill_circle(
            pixmap,
            x + body_height * 0.27,
            torso_top + body_height * 0.28,
            body_height * 0.05,
            color.lighten(62),
            transform,
        )?;
    }
    Ok(())
}

fn paint(color: Rgb) -> Paint<'static> {
    Paint {
        shader: Shader::SolidColor(color.color()),
        anti_alias: true,
        ..Paint::default()
    }
}

fn fill_rect(
    pixmap: &mut Pixmap,
    x: f32,
    y: f32,
    width: f32,
    height: f32,
    color: Rgb,
    transform: Transform,
) -> Result<(), RenderError> {
    let rectangle = Rect::from_xywh(x, y, width, height).ok_or(RenderError::DrawFailed)?;
    pixmap.fill_rect(rectangle, &paint(color), transform, None);
    Ok(())
}

fn fill_circle(
    pixmap: &mut Pixmap,
    x: f32,
    y: f32,
    radius: f32,
    color: Rgb,
    transform: Transform,
) -> Result<(), RenderError> {
    let mut path = PathBuilder::new();
    path.push_circle(x, y, radius);
    fill_path(pixmap, path, color, transform)
}

fn fill_path(
    pixmap: &mut Pixmap,
    builder: PathBuilder,
    color: Rgb,
    transform: Transform,
) -> Result<(), RenderError> {
    let path = builder.finish().ok_or(RenderError::DrawFailed)?;
    pixmap.fill_path(&path, &paint(color), FillRule::Winding, transform, None);
    Ok(())
}
