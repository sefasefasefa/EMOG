use crate::schema::Storyboard;

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct FrameSlot {
    pub scene_index: usize,
    pub beat_index: Option<usize>,
    pub progress: f32,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ScenePlan {
    pub scene_index: usize,
    pub start_frame: usize,
    pub end_frame: usize,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CameraState {
    pub scale: f32,
    pub offset_x: f32,
    pub offset_y: f32,
}

const NEUTRAL_CAMERA: CameraState = CameraState {
    scale: 1.0,
    offset_x: 0.0,
    offset_y: 0.0,
};

struct BeatPlan {
    scene_index: usize,
    beat_index: usize,
    start_frame: usize,
    end_frame: usize,
}

pub fn build_timeline(sb: &Storyboard, fps: u32, total_frames: usize) -> Vec<FrameSlot> {
    if fps == 0 || total_frames == 0 {
        return Vec::new();
    }

    // With no beats, None explicitly marks every budgeted frame as beat-less.
    let mut slots = vec![
        FrameSlot {
            scene_index: 0,
            beat_index: None,
            progress: 1.0,
        };
        total_frames
    ];

    for plan in beat_plans(sb, fps, total_frames) {
        let beat_frame_count = plan.end_frame - plan.start_frame;
        for (offset, slot) in slots[plan.start_frame..plan.end_frame]
            .iter_mut()
            .enumerate()
        {
            *slot = FrameSlot {
                scene_index: plan.scene_index,
                beat_index: Some(plan.beat_index),
                progress: (offset + 1) as f32 / beat_frame_count as f32,
            };
        }
    }

    slots
}

pub fn scene_plans(sb: &Storyboard, fps: u32, total_frames: usize) -> Vec<ScenePlan> {
    let beats = beat_plans(sb, fps, total_frames);
    let mut scenes = Vec::with_capacity(sb.scenes.len());
    let mut beat_index = 0;
    let mut frame_cursor = 0;

    for scene_index in 0..sb.scenes.len() {
        let start_frame = frame_cursor;
        while beat_index < beats.len() && beats[beat_index].scene_index == scene_index {
            frame_cursor = beats[beat_index].end_frame;
            beat_index += 1;
        }
        scenes.push(ScenePlan {
            scene_index,
            start_frame,
            end_frame: frame_cursor,
        });
    }

    scenes
}

/// Returns the neutral camera when `scene_index` is out of range.
pub fn camera_at(sb: &Storyboard, scene_index: usize, progress: f32) -> CameraState {
    let Some(scene) = sb.scenes.get(scene_index) else {
        return NEUTRAL_CAMERA;
    };

    let intensity = scene.camera.intensity;
    let mut camera = NEUTRAL_CAMERA;
    match scene.camera.move_kind.as_str() {
        "pan_left" => camera.offset_x = -intensity * 0.25 * progress,
        "pan_right" => camera.offset_x = intensity * 0.25 * progress,
        "zoom_in" => camera.scale = 1.0 + intensity * 0.3 * progress,
        "zoom_out" => camera.scale = (1.0 - intensity * 0.2 * progress).max(0.8),
        _ => {}
    }
    camera
}

fn beat_plans(sb: &Storyboard, fps: u32, total_frames: usize) -> Vec<BeatPlan> {
    if fps == 0 || total_frames == 0 {
        return Vec::new();
    }

    let natural_seconds: f32 = sb
        .scenes
        .iter()
        .flat_map(|scene| &scene.beats)
        .map(|beat| beat.duration)
        .sum();
    if natural_seconds <= 0.0 {
        return Vec::new();
    }

    let budget_seconds = total_frames as f32 / fps as f32;
    let scale = if natural_seconds > budget_seconds {
        budget_seconds / natural_seconds
    } else {
        1.0
    };
    let total_beats: usize = sb.scenes.iter().map(|scene| scene.beats.len()).sum();
    let mut plans = Vec::with_capacity(total_beats);
    let mut cumulative_seconds = 0.0;
    let mut start_frame = 0;
    let mut beat_position = 0;

    for (scene_index, scene) in sb.scenes.iter().enumerate() {
        for (beat_index, beat) in scene.beats.iter().enumerate() {
            cumulative_seconds += beat.duration * scale;
            beat_position += 1;
            let end_frame = if beat_position == total_beats {
                total_frames
            } else {
                ((cumulative_seconds * fps as f32).round() as usize)
                    .clamp(start_frame, total_frames)
            };
            plans.push(BeatPlan {
                scene_index,
                beat_index,
                start_frame,
                end_frame,
            });
            start_frame = end_frame;
        }
    }

    plans
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::schema::parse_storyboard;

    fn slot_runs(slots: &[FrameSlot]) -> Vec<((usize, Option<usize>), usize)> {
        let mut runs = Vec::new();
        for slot in slots {
            let key = (slot.scene_index, slot.beat_index);
            match runs.last_mut() {
                Some((last_key, count)) if *last_key == key => *count += 1,
                _ => runs.push((key, 1)),
            }
        }
        runs
    }

    #[test]
    fn timeline_covers_every_frame() {
        let sb = parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        let slots = build_timeline(&sb, 24, 240);
        assert_eq!(slots.len(), 240);
    }

    #[test]
    fn beats_are_mapped_to_frames_in_order() {
        let sb = parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        let slots = build_timeline(&sb, 24, 240);
        let order: Vec<_> = slot_runs(&slots).into_iter().map(|(key, _)| key).collect();
        assert_eq!(
            order,
            vec![
                (0, Some(0)),
                (0, Some(1)),
                (0, Some(2)),
                (1, Some(0)),
                (1, Some(1)),
            ]
        );
    }

    #[test]
    fn camera_pan_changes_offset_over_progress() {
        let sb = parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        let start = camera_at(&sb, 0, 0.0);
        let end = camera_at(&sb, 0, 1.0);
        assert!(start.offset_x < end.offset_x);
        assert_eq!(end.offset_x, 0.3 * 0.25);
        assert_eq!(end.scale, 1.0);
        assert_eq!(end.offset_y, 0.0);
    }

    #[test]
    fn zoom_in_increases_scale() {
        let sb = parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        let start = camera_at(&sb, 1, 0.0);
        let end = camera_at(&sb, 1, 1.0);
        assert!(end.scale > start.scale);
        assert_eq!(end.scale, 1.0 + 0.4 * 0.3);
        assert_eq!(end.offset_x, 0.0);
        assert_eq!(end.offset_y, 0.0);
    }

    #[test]
    fn timeline_length_is_exact_for_odd_budgets() {
        let sb = parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        for total_frames in [240, 241, 7, 1] {
            let slots = build_timeline(&sb, 24, total_frames);
            assert_eq!(slots.len(), total_frames, "budget {total_frames}");

            let runs = slot_runs(&slots);
            let covered_frames: usize = runs.iter().map(|(_, count)| count).sum();
            assert_eq!(covered_frames, total_frames, "budget {total_frames}");

            let mut earlier_runs = Vec::new();
            for (key, _) in runs {
                assert!(
                    !earlier_runs.contains(&key),
                    "beat {key:?} is not contiguous at budget {total_frames}"
                );
                earlier_runs.push(key);
            }
        }
    }

    #[test]
    fn beat_progress_reaches_one_on_the_last_frame() {
        let sb = parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        let slots = build_timeline(&sb, 24, 240);
        for (scene_index, beat_index) in [(0, 0), (0, 1), (0, 2), (1, 0), (1, 1)] {
            let last = slots
                .iter()
                .filter(|slot| {
                    slot.scene_index == scene_index && slot.beat_index == Some(beat_index)
                })
                .last()
                .unwrap();
            assert_eq!(last.progress, 1.0, "scene {scene_index}, beat {beat_index}");
        }

        let mut single_beat = sb;
        single_beat.scenes.truncate(1);
        single_beat.scenes[0].beats.truncate(1);
        let slots = build_timeline(&single_beat, 24, 1);
        assert_eq!(slots.len(), 1);
        assert_eq!(slots[0].progress, 1.0);
    }

    #[test]
    fn scene_plans_cover_all_scenes() {
        let sb = parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        let total_frames = 240;
        let plans = scene_plans(&sb, 24, total_frames);
        let slots = build_timeline(&sb, 24, total_frames);
        assert_eq!(plans.len(), sb.scenes.len());

        let mut expected_start = 0;
        for (scene_index, plan) in plans.iter().enumerate() {
            assert_eq!(plan.scene_index, scene_index);
            assert_eq!(plan.start_frame, expected_start);
            assert!(plan.end_frame >= plan.start_frame);
            for slot in &slots[plan.start_frame..plan.end_frame] {
                assert_eq!(slot.scene_index, scene_index);
            }
            expected_start = plan.end_frame;
        }
        assert_eq!(expected_start, total_frames);
    }

    #[test]
    fn camera_static_is_neutral() {
        let mut sb =
            parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        sb.scenes[0].camera.move_kind = "static".to_owned();
        for progress in [0.0, 1.0] {
            let camera = camera_at(&sb, 0, progress);
            assert_eq!(camera.scale, 1.0);
            assert_eq!(camera.offset_x, 0.0);
            assert_eq!(camera.offset_y, 0.0);
        }
    }

    #[test]
    fn camera_at_rejects_unknown_scene() {
        let sb = parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        let camera = camera_at(&sb, 999, 0.5);
        assert_eq!(camera.scale, 1.0);
        assert_eq!(camera.offset_x, 0.0);
        assert_eq!(camera.offset_y, 0.0);
    }

    #[test]
    fn zero_fps_and_zero_frames_yield_no_slots() {
        let sb = parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        assert!(build_timeline(&sb, 0, 240).is_empty());
        assert!(build_timeline(&sb, 24, 0).is_empty());
    }

    #[test]
    fn over_budget_beats_are_scaled_proportionally() {
        let sb = parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        let slots = build_timeline(&sb, 24, 240);
        assert_eq!(
            slot_runs(&slots),
            vec![
                ((0, Some(0)), 44),
                ((0, Some(1)), 43),
                ((0, Some(2)), 44),
                ((1, Some(0)), 54),
                ((1, Some(1)), 55),
            ]
        );
    }

    #[test]
    fn leftover_frames_belong_to_the_last_beat() {
        let sb = parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        let slots = build_timeline(&sb, 24, 300);
        assert_eq!(
            slot_runs(&slots),
            vec![
                ((0, Some(0)), 48),
                ((0, Some(1)), 48),
                ((0, Some(2)), 48),
                ((1, Some(0)), 60),
                ((1, Some(1)), 96),
            ]
        );
    }

    #[test]
    fn empty_beat_lists_consume_no_frames() {
        let mut sb =
            parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        sb.scenes[0].beats.clear();
        let plans = scene_plans(&sb, 24, 240);
        let slots = build_timeline(&sb, 24, 240);

        assert_eq!(plans.len(), 2);
        assert_eq!(plans[0].start_frame, 0);
        assert_eq!(plans[0].end_frame, 0);
        assert_eq!(plans[1].start_frame, 0);
        assert_eq!(plans[1].end_frame, 240);
        assert_eq!(slots.len(), 240);
        assert!(slots.iter().all(|slot| slot.scene_index == 1));
    }

    #[test]
    fn camera_pan_left_and_zoom_out() {
        let mut sb =
            parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        sb.scenes[0].camera.move_kind = "pan_left".to_owned();
        sb.scenes[1].camera.move_kind = "zoom_out".to_owned();

        let pan = camera_at(&sb, 0, 1.0);
        assert_eq!(pan.offset_x, -0.3 * 0.25);
        assert_eq!(pan.scale, 1.0);
        assert_eq!(pan.offset_y, 0.0);

        let zoom = camera_at(&sb, 1, 1.0);
        assert_eq!(zoom.scale, 1.0 - 0.4 * 0.2);
        assert_eq!(zoom.offset_x, 0.0);
        assert_eq!(zoom.offset_y, 0.0);
    }
}
