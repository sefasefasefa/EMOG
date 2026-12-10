use tiny_skia::Color;

use super::RenderError;
use crate::schema::Scene;

#[derive(Clone, Copy)]
pub(super) struct Rgb {
    red: u8,
    green: u8,
    blue: u8,
}

impl Rgb {
    const fn new(red: u8, green: u8, blue: u8) -> Self {
        Self { red, green, blue }
    }

    pub(super) fn parse(value: &str) -> Option<Self> {
        parse_hex_color(value)?;
        Some(Self {
            red: u8::from_str_radix(&value[1..3], 16).ok()?,
            green: u8::from_str_radix(&value[3..5], 16).ok()?,
            blue: u8::from_str_radix(&value[5..7], 16).ok()?,
        })
    }

    pub(super) fn color(self) -> Color {
        Color::from_rgba8(self.red, self.green, self.blue, 255)
    }

    pub(super) fn darken(self, numerator: u16) -> Self {
        self.scale(numerator)
    }

    pub(super) fn lighten(self, amount: u16) -> Self {
        self.mix(Self::new(255, 255, 255), amount)
    }

    fn scale(self, numerator: u16) -> Self {
        fn channel(value: u8, numerator: u16) -> u8 {
            ((u16::from(value) * numerator + 128) / 256) as u8
        }
        Self::new(
            channel(self.red, numerator),
            channel(self.green, numerator),
            channel(self.blue, numerator),
        )
    }

    fn mix(self, other: Self, other_weight: u16) -> Self {
        fn channel(a: u8, b: u8, weight: u16) -> u8 {
            let inverse = 256 - weight;
            ((u16::from(a) * inverse + u16::from(b) * weight + 128) / 256) as u8
        }
        Self::new(
            channel(self.red, other.red, other_weight),
            channel(self.green, other.green, other_weight),
            channel(self.blue, other.blue, other_weight),
        )
    }
}

pub(super) struct ScenePalette {
    pub sky_top: Rgb,
    pub sky_bottom: Rgb,
    pub distant: Rgb,
    pub ground: Rgb,
    pub near: Rgb,
    pub accent: Rgb,
    pub light: Rgb,
}

impl ScenePalette {
    pub(super) fn for_scene(scene: &Scene) -> Result<Self, RenderError> {
        let colors = scene
            .background
            .palette
            .iter()
            .map(|value| Rgb::parse(value).ok_or(RenderError::DrawFailed))
            .collect::<Result<Vec<_>, _>>()?;
        let first = *colors.first().ok_or(RenderError::DrawFailed)?;
        let second = colors.get(1).copied().unwrap_or(first.darken(150));

        let (time_top, time_bottom, light) = match scene.time.as_str() {
            "day" => (
                Rgb::new(90, 161, 207),
                Rgb::new(197, 224, 230),
                Rgb::new(255, 239, 174),
            ),
            "dawn" => (
                Rgb::new(48, 61, 96),
                Rgb::new(236, 151, 112),
                Rgb::new(255, 204, 128),
            ),
            "dusk" => (
                Rgb::new(55, 42, 80),
                Rgb::new(196, 105, 105),
                Rgb::new(247, 172, 114),
            ),
            "night" => (
                Rgb::new(7, 18, 38),
                Rgb::new(36, 55, 79),
                Rgb::new(215, 229, 239),
            ),
            "interior" => (
                Rgb::new(76, 66, 61),
                Rgb::new(157, 129, 101),
                Rgb::new(255, 220, 156),
            ),
            _ => return Err(RenderError::DrawFailed),
        };

        let mood = scene.mood.to_lowercase();
        let mood_scale = if mood.contains("gergin") || mood.contains("karanlık") {
            205
        } else if mood.contains("neşe") || mood.contains("dingin") || mood.contains("huzur") {
            246
        } else {
            230
        };

        let sky_top = time_top.mix(first, 58).scale(mood_scale);
        let sky_bottom = time_bottom.mix(second, 92).scale(mood_scale);
        Ok(Self {
            sky_top,
            sky_bottom,
            distant: sky_bottom.darken(137),
            ground: second.darken(116),
            near: first.darken(148),
            accent: first.lighten(42),
            light,
        })
    }
}

pub(super) fn parse_hex_color(value: &str) -> Option<Color> {
    let bytes = value.as_bytes();
    if bytes.len() != 7 || bytes[0] != b'#' || !bytes[1..].iter().all(u8::is_ascii_hexdigit) {
        return None;
    }
    Some(Color::from_rgba8(
        u8::from_str_radix(&value[1..3], 16).ok()?,
        u8::from_str_radix(&value[3..5], 16).ok()?,
        u8::from_str_radix(&value[5..7], 16).ok()?,
        255,
    ))
}
