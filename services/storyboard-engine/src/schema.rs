use serde::{Deserialize, Serialize};
use serde_json::Value;
use thiserror::Error;

pub const SILHOUETTES: [&str; 3] = ["adult", "child", "elder"];
pub const SCENE_TIMES: [&str; 5] = ["day", "dawn", "dusk", "night", "interior"];
pub const SCENE_SHOTS: [&str; 5] = ["establishing", "wide", "medium", "close", "over_shoulder"];
pub const BACKGROUND_KINDS: [&str; 7] = [
    "street",
    "shop",
    "interior",
    "abstract",
    "landscape",
    "city",
    "nature",
];
pub const CAMERA_MOVES: [&str; 5] = ["static", "pan_left", "pan_right", "zoom_in", "zoom_out"];
pub const BEAT_KINDS: [&str; 4] = ["action", "dialogue", "narration", "title"];

#[derive(Debug, Clone, PartialEq, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Storyboard {
    pub version: u32,
    pub title: String,
    pub logline: String,
    pub language: String,
    pub style: String,
    pub characters: Vec<Character>,
    pub scenes: Vec<Scene>,
    pub audio: AudioSpec,
}

#[derive(Debug, Clone, PartialEq, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Character {
    pub id: String,
    pub name: String,
    pub silhouette: String,
    pub palette: String,
}

#[derive(Debug, Clone, PartialEq, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Scene {
    pub id: String,
    pub location: String,
    pub time: String,
    pub mood: String,
    pub shot: String,
    pub duration: f32,
    pub background: Background,
    pub camera: Camera,
    pub beats: Vec<Beat>,
}

#[derive(Debug, Clone, PartialEq, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Background {
    pub kind: String,
    pub palette: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Camera {
    #[serde(rename = "move")]
    pub move_kind: String,
    pub intensity: f32,
}

#[derive(Debug, Clone, PartialEq, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Beat {
    pub kind: String,
    pub speaker: Option<String>,
    pub text: String,
    pub duration: f32,
}

#[derive(Debug, Clone, PartialEq, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct AudioSpec {
    pub tts: bool,
    pub voice: Option<String>,
    pub rate: f32,
    pub music: bool,
}

#[derive(Debug, Error)]
pub enum SchemaError {
    #[error("unknown field `{field}` at {path}")]
    UnknownField { path: String, field: String },
    #[error("invalid type at {path}: expected {expected}")]
    InvalidType { path: String, expected: String },
    #[error("invalid value at {path}: {message}")]
    InvalidValue { path: String, message: String },
    #[error("missing field at {path}")]
    MissingField { path: String },
}

pub fn parse_storyboard(json: &str) -> Result<Storyboard, SchemaError> {
    let storyboard = serde_json::from_str(json).map_err(|error| map_serde_error(json, error))?;
    validate_storyboard(&storyboard)?;
    Ok(storyboard)
}

pub fn validate_storyboard(sb: &Storyboard) -> Result<(), SchemaError> {
    if sb.version != 1 {
        return Err(invalid_value("version", "unsupported version"));
    }

    require_non_empty("title", &sb.title)?;
    require_non_empty("logline", &sb.logline)?;
    require_non_empty("language", &sb.language)?;
    require_non_empty("style", &sb.style)?;

    if sb.scenes.is_empty() {
        return Err(invalid_value("scenes", "must contain at least one scene"));
    }

    for (index, character) in sb.characters.iter().enumerate() {
        require_non_empty(&format!("characters[{index}].id"), &character.id)?;
        require_non_empty(&format!("characters[{index}].name"), &character.name)?;
        require_allowed(
            &format!("characters[{index}].silhouette"),
            &character.silhouette,
            &SILHOUETTES,
        )?;
        require_palette(&format!("characters[{index}].palette"), &character.palette)?;
    }

    for (scene_index, scene) in sb.scenes.iter().enumerate() {
        let scene_path = format!("scenes[{scene_index}]");
        require_non_empty(&format!("{scene_path}.id"), &scene.id)?;
        require_non_empty(&format!("{scene_path}.location"), &scene.location)?;
        require_allowed(&format!("{scene_path}.time"), &scene.time, &SCENE_TIMES)?;
        require_non_empty(&format!("{scene_path}.mood"), &scene.mood)?;
        require_non_empty(&format!("{scene_path}.shot"), &scene.shot)?;
        require_allowed(&format!("{scene_path}.shot"), &scene.shot, &SCENE_SHOTS)?;
        require_range(&format!("{scene_path}.duration"), scene.duration, 1.0, 30.0)?;
        require_allowed(
            &format!("{scene_path}.background.kind"),
            &scene.background.kind,
            &BACKGROUND_KINDS,
        )?;
        if scene.background.palette.is_empty() {
            return Err(invalid_value(
                &format!("{scene_path}.background.palette"),
                "must contain at least one color",
            ));
        }
        for (palette_index, color) in scene.background.palette.iter().enumerate() {
            require_palette(
                &format!("{scene_path}.background.palette[{palette_index}]"),
                color,
            )?;
        }
        require_allowed(
            &format!("{scene_path}.camera.move"),
            &scene.camera.move_kind,
            &CAMERA_MOVES,
        )?;
        require_range(
            &format!("{scene_path}.camera.intensity"),
            scene.camera.intensity,
            0.0,
            1.0,
        )?;

        for (beat_index, beat) in scene.beats.iter().enumerate() {
            let beat_path = format!("{scene_path}.beats[{beat_index}]");
            require_allowed(&format!("{beat_path}.kind"), &beat.kind, &BEAT_KINDS)?;
            require_non_empty(&format!("{beat_path}.text"), &beat.text)?;
            require_range(&format!("{beat_path}.duration"), beat.duration, 0.2, 30.0)?;
        }
    }

    require_range("audio.rate", sb.audio.rate, 0.5, 2.0)?;
    Ok(())
}

fn invalid_value(path: &str, message: &str) -> SchemaError {
    SchemaError::InvalidValue {
        path: path.to_owned(),
        message: message.to_owned(),
    }
}

fn require_non_empty(path: &str, value: &str) -> Result<(), SchemaError> {
    if value.trim().is_empty() {
        return Err(invalid_value(path, "must not be empty"));
    }
    Ok(())
}

fn require_allowed(path: &str, value: &str, allowed: &[&str]) -> Result<(), SchemaError> {
    if !allowed.contains(&value) {
        return Err(invalid_value(
            path,
            &format!("must be one of: {}", allowed.join(", ")),
        ));
    }
    Ok(())
}

fn require_range(path: &str, value: f32, min: f32, max: f32) -> Result<(), SchemaError> {
    if !(min..=max).contains(&value) {
        return Err(invalid_value(
            path,
            &format!("must be between {min} and {max}"),
        ));
    }
    Ok(())
}

fn require_palette(path: &str, value: &str) -> Result<(), SchemaError> {
    let bytes = value.as_bytes();
    if bytes.len() != 7 || bytes[0] != b'#' || !bytes[1..].iter().all(u8::is_ascii_hexdigit) {
        return Err(invalid_value(path, "must use #rrggbb format"));
    }
    Ok(())
}

fn map_serde_error(json: &str, error: serde_json::Error) -> SchemaError {
    let mut message = error.to_string();
    let location = format!(" at line {} column {}", error.line(), error.column());
    if message.ends_with(&location) {
        message.truncate(message.len() - location.len());
    }

    let raw = serde_json::from_str::<Value>(json).ok();
    if let Some(field) = backticked_field(&message, "unknown field `") {
        let path = raw
            .as_ref()
            .and_then(|value| {
                locate_raw_error(
                    value,
                    RawKind::Storyboard,
                    "",
                    RawError::UnknownField(&field),
                )
            })
            .unwrap_or_else(|| field.clone());
        return SchemaError::UnknownField { path, field };
    }

    if let Some(field) = backticked_field(&message, "missing field `") {
        let path = raw
            .as_ref()
            .and_then(|value| {
                locate_raw_error(
                    value,
                    RawKind::Storyboard,
                    "",
                    RawError::MissingField(&field),
                )
            })
            .unwrap_or(field);
        return SchemaError::MissingField { path };
    }

    if message.starts_with("invalid type:") {
        let expected = message
            .split_once(", expected ")
            .map(|(_, expected)| expected.to_owned())
            .unwrap_or_else(|| "a valid schema type".to_owned());
        let path = raw
            .as_ref()
            .and_then(|value| {
                locate_raw_error(value, RawKind::Storyboard, "", RawError::InvalidType)
            })
            .unwrap_or_else(|| "$".to_owned());
        return SchemaError::InvalidType { path, expected };
    }

    invalid_value("$", &message)
}

fn backticked_field(message: &str, prefix: &str) -> Option<String> {
    let rest = message.strip_prefix(prefix)?;
    let end = rest.find('`')?;
    Some(rest[..end].to_owned())
}

#[derive(Clone, Copy)]
enum RawKind {
    Storyboard,
    Character,
    Scene,
    Background,
    Camera,
    Beat,
    AudioSpec,
}

#[derive(Clone, Copy)]
enum RawType {
    String,
    NullableString,
    U32,
    F32,
    Boolean,
    StringArray,
    Object(RawKind),
    Array(RawKind),
}

struct RawField {
    name: &'static str,
    value_type: RawType,
    required: bool,
}

const fn required(name: &'static str, value_type: RawType) -> RawField {
    RawField {
        name,
        value_type,
        required: true,
    }
}

const fn optional(name: &'static str, value_type: RawType) -> RawField {
    RawField {
        name,
        value_type,
        required: false,
    }
}

const STORYBOARD_FIELDS: &[RawField] = &[
    required("version", RawType::U32),
    required("title", RawType::String),
    required("logline", RawType::String),
    required("language", RawType::String),
    required("style", RawType::String),
    required("characters", RawType::Array(RawKind::Character)),
    required("scenes", RawType::Array(RawKind::Scene)),
    required("audio", RawType::Object(RawKind::AudioSpec)),
];
const CHARACTER_FIELDS: &[RawField] = &[
    required("id", RawType::String),
    required("name", RawType::String),
    required("silhouette", RawType::String),
    required("palette", RawType::String),
];
const SCENE_FIELDS: &[RawField] = &[
    required("id", RawType::String),
    required("location", RawType::String),
    required("time", RawType::String),
    required("mood", RawType::String),
    required("shot", RawType::String),
    required("duration", RawType::F32),
    required("background", RawType::Object(RawKind::Background)),
    required("camera", RawType::Object(RawKind::Camera)),
    required("beats", RawType::Array(RawKind::Beat)),
];
const BACKGROUND_FIELDS: &[RawField] = &[
    required("kind", RawType::String),
    required("palette", RawType::StringArray),
];
const CAMERA_FIELDS: &[RawField] = &[
    required("move", RawType::String),
    required("intensity", RawType::F32),
];
const BEAT_FIELDS: &[RawField] = &[
    required("kind", RawType::String),
    optional("speaker", RawType::NullableString),
    required("text", RawType::String),
    required("duration", RawType::F32),
];
const AUDIO_FIELDS: &[RawField] = &[
    required("tts", RawType::Boolean),
    optional("voice", RawType::NullableString),
    required("rate", RawType::F32),
    required("music", RawType::Boolean),
];

fn raw_fields(kind: RawKind) -> &'static [RawField] {
    match kind {
        RawKind::Storyboard => STORYBOARD_FIELDS,
        RawKind::Character => CHARACTER_FIELDS,
        RawKind::Scene => SCENE_FIELDS,
        RawKind::Background => BACKGROUND_FIELDS,
        RawKind::Camera => CAMERA_FIELDS,
        RawKind::Beat => BEAT_FIELDS,
        RawKind::AudioSpec => AUDIO_FIELDS,
    }
}

#[derive(Clone, Copy)]
enum RawError<'a> {
    UnknownField(&'a str),
    MissingField(&'a str),
    InvalidType,
}

// serde_json data errors do not include a JSON path. This schema-aware walk is
// used only after deserialization fails, to attach the offending value's path.
fn locate_raw_error(
    value: &Value,
    kind: RawKind,
    path: &str,
    query: RawError<'_>,
) -> Option<String> {
    let Some(object) = value.as_object() else {
        return match query {
            RawError::InvalidType => Some(if path.is_empty() { "$" } else { path }.to_owned()),
            _ => None,
        };
    };
    let fields = raw_fields(kind);

    match query {
        RawError::UnknownField(target) => {
            for key in object.keys() {
                if key == target && !fields.iter().any(|field| field.name == key) {
                    return Some(field_path(path, key));
                }
            }
        }
        RawError::MissingField(target) => {
            for field in fields {
                if field.required && field.name == target && !object.contains_key(field.name) {
                    return Some(field_path(path, field.name));
                }
            }
        }
        RawError::InvalidType => {}
    }

    for field in fields {
        let Some(child) = object.get(field.name) else {
            continue;
        };
        let child_path = field_path(path, field.name);
        match field.value_type {
            RawType::Object(child_kind) => {
                if let Some(found) = locate_raw_error(child, child_kind, &child_path, query) {
                    return Some(found);
                }
            }
            RawType::Array(child_kind) => {
                if matches!(query, RawError::InvalidType) && !child.is_array() {
                    return Some(child_path);
                }
                if let Some(items) = child.as_array() {
                    for (index, item) in items.iter().enumerate() {
                        let item_path = format!("{child_path}[{index}]");
                        if let Some(found) = locate_raw_error(item, child_kind, &item_path, query) {
                            return Some(found);
                        }
                    }
                }
            }
            RawType::StringArray => {
                if matches!(query, RawError::InvalidType) {
                    let Some(items) = child.as_array() else {
                        return Some(child_path);
                    };
                    for (index, item) in items.iter().enumerate() {
                        if !item.is_string() {
                            return Some(format!("{child_path}[{index}]"));
                        }
                    }
                }
            }
            primitive => {
                if matches!(query, RawError::InvalidType) && !matches_raw_type(child, primitive) {
                    return Some(child_path);
                }
            }
        }
    }
    None
}

fn matches_raw_type(value: &Value, value_type: RawType) -> bool {
    match value_type {
        RawType::String => value.is_string(),
        RawType::NullableString => value.is_null() || value.is_string(),
        RawType::U32 => value
            .as_u64()
            .is_some_and(|number| number <= u64::from(u32::MAX)),
        RawType::F32 => value.is_number(),
        RawType::Boolean => value.is_boolean(),
        RawType::StringArray | RawType::Object(_) | RawType::Array(_) => true,
    }
}

fn field_path(parent: &str, field: &str) -> String {
    if parent.is_empty() {
        field.to_owned()
    } else {
        format!("{parent}.{field}")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn valid_fixture_parses() {
        let sb = parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        assert_eq!(sb.version, 1);
        assert_eq!(sb.scenes.len(), 2);
        assert_eq!(
            sb.scenes[0].beats[1].text,
            "Sabah şafağı, Ali tezgâhı siliyor."
        );
    }

    #[test]
    fn unknown_field_is_rejected() {
        let err = parse_storyboard(include_str!(
            "../tests/fixtures/storyboard_invalid_unknown_field.json"
        ))
        .unwrap_err();
        assert!(matches!(err, SchemaError::UnknownField { .. }));
    }

    #[test]
    fn bad_enum_is_rejected() {
        let mut v: serde_json::Value =
            serde_json::from_str(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        v["scenes"][0]["time"] = serde_json::Value::String("noontime".into());
        assert!(matches!(
            parse_storyboard(&v.to_string()),
            Err(SchemaError::InvalidValue { .. })
        ));
    }

    #[test]
    fn empty_scenes_is_rejected() {
        let mut v: serde_json::Value =
            serde_json::from_str(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        v["scenes"] = serde_json::Value::Array(Vec::new());
        assert!(matches!(
            parse_storyboard(&v.to_string()),
            Err(SchemaError::InvalidValue { .. })
        ));
    }

    #[test]
    fn character_id_must_not_be_empty() {
        let mut v: serde_json::Value =
            serde_json::from_str(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        v["characters"][0]["id"] = serde_json::Value::String(String::new());
        assert!(matches!(
            parse_storyboard(&v.to_string()),
            Err(SchemaError::InvalidValue { .. })
        ));
    }

    #[test]
    fn scene_id_must_not_be_empty() {
        let mut v: serde_json::Value =
            serde_json::from_str(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        v["scenes"][0]["id"] = serde_json::Value::String(String::new());
        assert!(matches!(
            parse_storyboard(&v.to_string()),
            Err(SchemaError::InvalidValue { .. })
        ));
    }

    #[test]
    fn background_palette_must_not_be_empty() {
        let mut v: serde_json::Value =
            serde_json::from_str(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        v["scenes"][0]["background"]["palette"] = serde_json::Value::Array(Vec::new());
        assert!(matches!(
            parse_storyboard(&v.to_string()),
            Err(SchemaError::InvalidValue { .. })
        ));
    }

    #[test]
    fn storyboard_can_be_cloned_and_compared() {
        let original =
            parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        let parsed_again =
            parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        assert_eq!(original, parsed_again);
        assert_eq!(original.clone(), original);
    }
}
