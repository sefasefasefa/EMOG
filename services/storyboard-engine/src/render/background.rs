use tiny_skia::{
    GradientStop, LinearGradient, Paint, PathBuilder, Pixmap, Point, Rect, Shader, SpreadMode,
    Transform,
};

use super::palette::{Rgb, ScenePalette};
use super::RenderError;
use crate::schema::Scene;

pub(super) fn scene_seed(scene: &Scene) -> u64 {
    let mut hash = 0xcbf29ce484222325_u64;
    for byte in scene
        .id
        .as_bytes()
        .iter()
        .chain(scene.location.as_bytes().iter())
    {
        hash ^= u64::from(*byte);
        hash = hash.wrapping_mul(0x100000001b3);
    }
    hash
}

pub(super) fn draw(
    pixmap: &mut Pixmap,
    scene: &Scene,
    seed: u64,
    progress: f32,
    transform: Transform,
) -> Result<(), RenderError> {
    let palette = ScenePalette::for_scene(scene)?;
    let width = pixmap.width() as f32;
    let height = pixmap.height() as f32;

    draw_sky(pixmap, width, height, &palette, seed, progress, transform)?;
    match scene.background.kind.as_str() {
        "street" | "city" => draw_buildings(pixmap, width, height, &palette, seed, transform)?,
        "shop" => draw_shop(pixmap, width, height, &palette, seed, transform)?,
        "landscape" | "nature" => draw_landscape(pixmap, width, height, &palette, seed, transform)?,
        "interior" => draw_interior(pixmap, width, height, &palette, transform)?,
        "abstract" => draw_abstract(pixmap, width, height, &palette, seed, transform)?,
        _ => return Err(RenderError::DrawFailed),
    }
    draw_ground(
        pixmap,
        width,
        height,
        &palette,
        scene.background.kind.as_str(),
        transform,
    )
}

fn draw_sky(
    pixmap: &mut Pixmap,
    width: f32,
    height: f32,
    palette: &ScenePalette,
    seed: u64,
    progress: f32,
    transform: Transform,
) -> Result<(), RenderError> {
    let mut paint = Paint::default();
    paint.shader = LinearGradient::new(
        Point::from_xy(0.0, -height * 0.3),
        Point::from_xy(0.0, height),
        vec![
            GradientStop::new(0.0, palette.sky_top.color()),
            GradientStop::new(1.0, palette.sky_bottom.color()),
        ],
        SpreadMode::Pad,
        Transform::identity(),
    )
    .ok_or(RenderError::DrawFailed)?;
    paint.anti_alias = true;
    let sky = rect(-width * 0.35, -height * 0.35, width * 1.7, height * 1.7)?;
    pixmap.fill_rect(sky, &paint, transform, None);

    // günes/ay beat progress ile gökyüzünde yay çizer (sahne hareketli görünür)
    let t = progress.clamp(0.0, 1.0);
    let light_x = width * (0.18 + ((seed >> 8) % 55) as f32 / 100.0) + t * width * 0.12;
    let light_y = height * (0.16 + ((seed >> 24) % 12) as f32 / 100.0)
        - (t * std::f32::consts::PI).sin() * height * 0.06;
    fill_circle(
        pixmap,
        light_x,
        light_y,
        height * 0.065,
        palette.light,
        transform,
    )?;
    fill_circle(
        pixmap,
        light_x + height * 0.018,
        light_y - height * 0.012,
        height * 0.043,
        palette.light.lighten(72),
        transform,
    )
}

fn draw_buildings(
    pixmap: &mut Pixmap,
    width: f32,
    height: f32,
    palette: &ScenePalette,
    seed: u64,
    transform: Transform,
) -> Result<(), RenderError> {
    let baseline = height * 0.75;
    for index in 0..9_u32 {
        let variation = seed.rotate_left(index * 7);
        let building_width = width * (0.105 + (variation % 5) as f32 * 0.012);
        let building_height = height * (0.20 + ((variation >> 12) % 28) as f32 / 100.0);
        let x = -width * 0.12 + index as f32 * width * 0.145;
        let y = baseline - building_height;
        fill_rect(
            pixmap,
            x,
            y,
            building_width,
            building_height,
            palette.distant,
            transform,
        )?;
        let roof = palette.distant.darken(205);
        fill_rect(
            pixmap,
            x - width * 0.006,
            y - height * 0.018,
            building_width + width * 0.012,
            height * 0.022,
            roof,
            transform,
        )?;

        for row in 0..3 {
            for column in 0..2 {
                let window_x = x + building_width * (0.18 + column as f32 * 0.44);
                let window_y = y + building_height * (0.16 + row as f32 * 0.23);
                fill_rect(
                    pixmap,
                    window_x,
                    window_y,
                    building_width * 0.19,
                    building_height * 0.10,
                    palette.light.darken(218),
                    transform,
                )?;
            }
        }
    }
    Ok(())
}

fn draw_shop(
    pixmap: &mut Pixmap,
    width: f32,
    height: f32,
    palette: &ScenePalette,
    seed: u64,
    transform: Transform,
) -> Result<(), RenderError> {
    draw_buildings(pixmap, width, height, palette, seed, transform)?;
    let facade = palette.near.lighten(28);
    fill_rect(
        pixmap,
        width * 0.15,
        height * 0.37,
        width * 0.70,
        height * 0.38,
        facade,
        transform,
    )?;
    fill_rect(
        pixmap,
        width * 0.19,
        height * 0.32,
        width * 0.62,
        height * 0.09,
        palette.distant,
        transform,
    )?;
    for stripe in 0..10 {
        let color = if stripe % 2 == 0 {
            palette.accent
        } else {
            palette.light
        };
        fill_rect(
            pixmap,
            width * (0.16 + stripe as f32 * 0.068),
            height * 0.46,
            width * 0.068,
            height * 0.065,
            color,
            transform,
        )?;
    }
    for window in 0..3 {
        fill_rect(
            pixmap,
            width * (0.21 + window as f32 * 0.20),
            height * 0.56,
            width * 0.15,
            height * 0.16,
            palette.sky_top.lighten(48),
            transform,
        )?;
    }
    Ok(())
}

fn draw_landscape(
    pixmap: &mut Pixmap,
    width: f32,
    height: f32,
    palette: &ScenePalette,
    seed: u64,
    transform: Transform,
) -> Result<(), RenderError> {
    for index in 0..5 {
        let variation = seed.rotate_left(index * 11);
        let center = width * (-0.05 + index as f32 * 0.28);
        let peak = height * (0.23 + ((variation >> 9) % 20) as f32 / 100.0);
        let half_width = width * (0.22 + (variation % 8) as f32 / 100.0);
        let mut path = PathBuilder::new();
        path.move_to(center - half_width, height * 0.76);
        path.line_to(center, peak);
        path.line_to(center + half_width, height * 0.76);
        path.close();
        fill_path(
            pixmap,
            path,
            if index % 2 == 0 {
                palette.distant
            } else {
                palette.distant.lighten(20)
            },
            transform,
        )?;
    }

    for index in 0..8 {
        let x = width * (-0.02 + index as f32 * 0.145);
        let tree_height = height * (0.13 + ((seed >> (index + 4)) % 8) as f32 / 100.0);
        fill_rect(
            pixmap,
            x - width * 0.008,
            height * 0.75 - tree_height * 0.28,
            width * 0.016,
            tree_height * 0.34,
            palette.near.darken(180),
            transform,
        )?;
        fill_circle(
            pixmap,
            x,
            height * 0.75 - tree_height * 0.60,
            tree_height * 0.40,
            palette.ground.lighten(34),
            transform,
        )?;
    }
    Ok(())
}

fn draw_interior(
    pixmap: &mut Pixmap,
    width: f32,
    height: f32,
    palette: &ScenePalette,
    transform: Transform,
) -> Result<(), RenderError> {
    fill_rect(
        pixmap,
        width * 0.10,
        height * 0.18,
        width * 0.34,
        height * 0.39,
        palette.distant,
        transform,
    )?;
    fill_rect(
        pixmap,
        width * 0.12,
        height * 0.20,
        width * 0.30,
        height * 0.35,
        palette.sky_top.lighten(62),
        transform,
    )?;
    fill_rect(
        pixmap,
        width * 0.265,
        height * 0.20,
        width * 0.012,
        height * 0.35,
        palette.near,
        transform,
    )?;
    fill_rect(
        pixmap,
        width * 0.12,
        height * 0.365,
        width * 0.30,
        height * 0.012,
        palette.near,
        transform,
    )?;
    for shelf in 0..3 {
        let y = height * (0.27 + shelf as f32 * 0.14);
        fill_rect(
            pixmap,
            width * 0.59,
            y,
            width * 0.27,
            height * 0.025,
            palette.near,
            transform,
        )?;
        for item in 0..4 {
            fill_rect(
                pixmap,
                width * (0.61 + item as f32 * 0.06),
                y - height * 0.065,
                width * 0.035,
                height * 0.06,
                palette.accent.darken(210 + item * 10),
                transform,
            )?;
        }
    }
    Ok(())
}

fn draw_abstract(
    pixmap: &mut Pixmap,
    width: f32,
    height: f32,
    palette: &ScenePalette,
    seed: u64,
    transform: Transform,
) -> Result<(), RenderError> {
    for index in 0..9_u32 {
        let variation = seed.rotate_left(index * 9);
        let x = width * ((variation % 100) as f32 / 100.0);
        let y = height * (0.12 + ((variation >> 16) % 52) as f32 / 100.0);
        let radius = height * (0.035 + ((variation >> 28) % 9) as f32 / 100.0);
        fill_circle(
            pixmap,
            x,
            y,
            radius,
            if index % 2 == 0 {
                palette.accent
            } else {
                palette.distant.lighten(45)
            },
            transform,
        )?;
    }
    Ok(())
}

fn draw_ground(
    pixmap: &mut Pixmap,
    width: f32,
    height: f32,
    palette: &ScenePalette,
    kind: &str,
    transform: Transform,
) -> Result<(), RenderError> {
    fill_rect(
        pixmap,
        -width * 0.35,
        height * 0.74,
        width * 1.7,
        height * 0.65,
        palette.ground,
        transform,
    )?;
    fill_rect(
        pixmap,
        -width * 0.35,
        height * 0.74,
        width * 1.7,
        height * 0.025,
        palette.near.lighten(24),
        transform,
    )?;

    if matches!(kind, "street" | "city" | "shop") {
        for marker in 0..8 {
            fill_rect(
                pixmap,
                -width * 0.1 + marker as f32 * width * 0.18,
                height * 0.91,
                width * 0.095,
                height * 0.012,
                palette.light.darken(190),
                transform,
            )?;
        }
    } else if matches!(kind, "landscape" | "nature") {
        for blade in 0..18 {
            let x = blade as f32 * width * 0.065 - width * 0.1;
            let mut path = PathBuilder::new();
            path.move_to(x, height * 0.79);
            path.line_to(x + width * 0.012, height * 0.745);
            path.line_to(x + width * 0.018, height * 0.79);
            path.close();
            fill_path(pixmap, path, palette.near.lighten(35), transform)?;
        }
    } else {
        for plank in 0..7 {
            fill_rect(
                pixmap,
                -width * 0.2,
                height * (0.78 + plank as f32 * 0.04),
                width * 1.4,
                height * 0.006,
                palette.near.darken(195),
                transform,
            )?;
        }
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

fn rect(x: f32, y: f32, width: f32, height: f32) -> Result<Rect, RenderError> {
    Rect::from_xywh(x, y, width, height).ok_or(RenderError::DrawFailed)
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
    let rectangle = rect(x, y, width, height)?;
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
    pixmap.fill_path(
        &path,
        &paint(color),
        tiny_skia::FillRule::Winding,
        transform,
        None,
    );
    Ok(())
}
