use ab_glyph::{Font, FontVec, OutlineCurve, Point as GlyphPoint, PxScale, ScaleFont};
use tiny_skia::{Color, FillRule, Paint, PathBuilder, Pixmap, Rect, Shader, Transform};

use super::RenderError;
use crate::schema::Beat;

pub(super) fn draw(
    pixmap: &mut Pixmap,
    beat: Option<&Beat>,
    font: &FontVec,
) -> Result<(), RenderError> {
    let Some(beat) = beat else {
        return Ok(());
    };
    let width = pixmap.width() as f32;
    let height = pixmap.height() as f32;

    match beat.kind.as_str() {
        "title" => {
            let band_height = height * 0.26;
            fill_band(
                pixmap,
                0.0,
                width,
                band_height,
                Color::from_rgba8(18, 27, 40, 255),
            )?;
            fill_band(
                pixmap,
                band_height - (height * 0.008).max(1.0),
                width,
                (height * 0.008).max(1.0),
                Color::from_rgba8(229, 174, 91, 255),
            )?;
            draw_text_centered(
                pixmap,
                font,
                &beat.text,
                height * 0.09,
                width * 0.88,
                band_height * 0.47,
                Color::from_rgba8(255, 244, 214, 255),
            )
        }
        "dialogue" | "narration" | "action" => {
            let band_height = height * 0.24;
            let band_y = height - band_height;
            fill_band(
                pixmap,
                band_y,
                width,
                band_height,
                Color::from_rgba8(15, 23, 32, 255),
            )?;
            fill_band(
                pixmap,
                band_y,
                width,
                (height * 0.007).max(1.0),
                Color::from_rgba8(211, 162, 87, 255),
            )?;
            let text = if beat.kind == "dialogue" {
                match beat.speaker.as_deref() {
                    Some(speaker) => format!("{speaker}: {}", beat.text),
                    None => beat.text.clone(),
                }
            } else {
                beat.text.clone()
            };
            draw_text_centered(
                pixmap,
                font,
                &text,
                height * 0.055,
                width * 0.90,
                band_y + band_height * 0.48,
                Color::from_rgba8(246, 241, 224, 255),
            )
        }
        _ => Err(RenderError::DrawFailed),
    }
}

fn fill_band(
    pixmap: &mut Pixmap,
    y: f32,
    width: f32,
    height: f32,
    color: Color,
) -> Result<(), RenderError> {
    let rectangle = Rect::from_xywh(0.0, y, width, height).ok_or(RenderError::DrawFailed)?;
    let paint = Paint {
        shader: Shader::SolidColor(color),
        anti_alias: true,
        ..Paint::default()
    };
    pixmap.fill_rect(rectangle, &paint, Transform::identity(), None);
    Ok(())
}

fn draw_text_centered(
    pixmap: &mut Pixmap,
    font: &FontVec,
    text: &str,
    preferred_size: f32,
    max_width: f32,
    vertical_center: f32,
    color: Color,
) -> Result<(), RenderError> {
    if text.is_empty() {
        return Ok(());
    }
    if !preferred_size.is_finite() || !max_width.is_finite() || preferred_size <= 0.0 {
        return Err(RenderError::DrawFailed);
    }

    let (size, fitted, text_width) = fit_text(font, text, preferred_size, max_width.max(1.0));
    let scaled = font.as_scaled(PxScale::from(size));
    let baseline = vertical_center + (scaled.ascent() + scaled.descent()) * 0.5;
    let mut pen_x = (pixmap.width() as f32 - text_width) * 0.5;
    let scale_factor = scaled.scale_factor();
    let paint = Paint {
        shader: Shader::SolidColor(color),
        anti_alias: true,
        ..Paint::default()
    };

    for character in fitted.chars() {
        let glyph_id = scaled.glyph_id(character);
        if let Some(outline) = font.outline(glyph_id) {
            let mut builder = PathBuilder::new();
            let mut current: Option<GlyphPoint> = None;
            for curve in outline.curves {
                let start = match &curve {
                    OutlineCurve::Line(start, _)
                    | OutlineCurve::Quad(start, _, _)
                    | OutlineCurve::Cubic(start, _, _, _) => *start,
                };
                if current != Some(start) {
                    if current.is_some() {
                        builder.close();
                    }
                    let (x, y) = glyph_point(start, pen_x, baseline, scale_factor);
                    builder.move_to(x, y);
                }

                match curve {
                    OutlineCurve::Line(_, end) => {
                        let (x, y) = glyph_point(end, pen_x, baseline, scale_factor);
                        builder.line_to(x, y);
                        current = Some(end);
                    }
                    OutlineCurve::Quad(_, control, end) => {
                        let (cx, cy) = glyph_point(control, pen_x, baseline, scale_factor);
                        let (x, y) = glyph_point(end, pen_x, baseline, scale_factor);
                        builder.quad_to(cx, cy, x, y);
                        current = Some(end);
                    }
                    OutlineCurve::Cubic(_, first, second, end) => {
                        let (x1, y1) = glyph_point(first, pen_x, baseline, scale_factor);
                        let (x2, y2) = glyph_point(second, pen_x, baseline, scale_factor);
                        let (x, y) = glyph_point(end, pen_x, baseline, scale_factor);
                        builder.cubic_to(x1, y1, x2, y2, x, y);
                        current = Some(end);
                    }
                }
            }
            if current.is_some() {
                builder.close();
            }
            if let Some(path) = builder.finish() {
                pixmap.fill_path(
                    &path,
                    &paint,
                    FillRule::Winding,
                    Transform::identity(),
                    None,
                );
            }
        }
        pen_x += scaled.h_advance(glyph_id);
    }
    Ok(())
}

fn glyph_point(
    point: GlyphPoint,
    pen_x: f32,
    baseline: f32,
    scale: ab_glyph::PxScaleFactor,
) -> (f32, f32) {
    (
        pen_x + point.x * scale.horizontal,
        baseline - point.y * scale.vertical,
    )
}

fn fit_text(font: &FontVec, text: &str, preferred_size: f32, max_width: f32) -> (f32, String, f32) {
    let mut size = preferred_size.max(1.0);
    let mut width = measure(font, text, size);
    while width > max_width && size > 8.0 {
        size = (size * 0.90).max(8.0);
        width = measure(font, text, size);
    }
    if width <= max_width {
        return (size, text.to_owned(), width);
    }

    let scaled = font.as_scaled(PxScale::from(size));
    let mut fitted = String::new();
    let mut fitted_width = 0.0;
    for character in text.chars() {
        let advance = scaled.h_advance(scaled.glyph_id(character));
        if !fitted.is_empty() && fitted_width + advance > max_width {
            break;
        }
        fitted.push(character);
        fitted_width += advance;
        if fitted_width >= max_width {
            break;
        }
    }
    (size, fitted, fitted_width)
}

fn measure(font: &FontVec, text: &str, size: f32) -> f32 {
    let scaled = font.as_scaled(PxScale::from(size));
    text.chars()
        .map(|character| {
            let glyph = scaled.glyph_id(character);
            scaled.h_advance(glyph)
        })
        .sum()
}
