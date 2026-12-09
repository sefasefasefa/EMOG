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

    let mut slots = vec![
        FrameSlot {
            scene_index: 0,
            beat_index: None,
            progress: 1.0,
        };
        total_frames
    ];

    let beats = beat_plans(sb, fps, total_frames);
    if !beats.is_empty() {
        for plan in beats {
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
    } else {
        for plan in scene_only_plans(sb, fps, total_frames) {
            for slot in &mut slots[plan.start_frame..plan.end_frame] {
                slot.scene_index = plan.scene_index;
            }
        }
    }

    slots
}

pub fn scene_plans(sb: &Storyboard, fps: u32, total_frames: usize) -> Vec<ScenePlan> {
    let beats = beat_plans(sb, fps, total_frames);
    if beats.is_empty() {
        return scene_only_plans(sb, fps, total_frames);
    }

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
        "static" => {}
        "pan_left" => camera.offset_x = -intensity * 0.25 * progress,
        "pan_right" => camera.offset_x = intensity * 0.25 * progress,
        "zoom_in" => camera.scale = 1.0 + intensity * 0.3 * progress,
        "zoom_out" => camera.scale = (1.0 - intensity * 0.2 * progress).max(0.8),
        unknown => {
            tracing::warn!(
                scene_index,
                camera_move = unknown,
                "unknown camera move; using neutral camera"
            );
        }
    }
    camera
}

fn beat_plans(sb: &Storyboard, fps: u32, total_frames: usize) -> Vec<BeatPlan> {
    if fps == 0 || total_frames == 0 {
        return Vec::new();
    }

    let natural_seconds: f64 = sb
        .scenes
        .iter()
        .flat_map(|scene| &scene.beats)
        .map(|beat| f64::from(beat.duration))
        .sum();
    if natural_seconds <= 0.0 {
        return Vec::new();
    }

    let budget_seconds = total_frames as f64 / f64::from(fps);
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
            cumulative_seconds += f64::from(beat.duration) * scale;
            beat_position += 1;
            let end_frame = if beat_position == total_beats {
                total_frames
            } else {
                rounded_intermediate_boundary(
                    cumulative_seconds,
                    fps,
                    total_frames,
                    start_frame,
                    beat_position,
                    total_beats,
                )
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

fn scene_only_plans(sb: &Storyboard, fps: u32, total_frames: usize) -> Vec<ScenePlan> {
    let total_scenes = sb.scenes.len();
    if total_scenes == 0 {
        return Vec::new();
    }
    if fps == 0 || total_frames == 0 {
        return (0..total_scenes)
            .map(|scene_index| ScenePlan {
                scene_index,
                start_frame: 0,
                end_frame: 0,
            })
            .collect();
    }

    let natural_seconds: f64 = sb
        .scenes
        .iter()
        .map(|scene| f64::from(scene.duration))
        .sum();
    let budget_seconds = total_frames as f64 / f64::from(fps);
    let equal_weights = natural_seconds <= 0.0;
    let allocation_seconds = if equal_weights {
        total_scenes as f64
    } else {
        natural_seconds
    };
    let scale = budget_seconds / allocation_seconds;
    let mut plans = Vec::with_capacity(total_scenes);
    let mut cumulative_seconds = 0.0;
    let mut start_frame = 0;

    for (scene_index, scene) in sb.scenes.iter().enumerate() {
        let effective_seconds = if equal_weights {
            1.0
        } else {
            f64::from(scene.duration)
        };
        cumulative_seconds += effective_seconds * scale;
        let scene_position = scene_index + 1;
        let end_frame = if scene_position == total_scenes {
            total_frames
        } else {
            rounded_intermediate_boundary(
                cumulative_seconds,
                fps,
                total_frames,
                start_frame,
                scene_position,
                total_scenes,
            )
        };
        plans.push(ScenePlan {
            scene_index,
            start_frame,
            end_frame,
        });
        start_frame = end_frame;
    }

    plans
}

fn rounded_intermediate_boundary(
    cumulative_seconds: f64,
    fps: u32,
    total_frames: usize,
    start_frame: usize,
    item_position: usize,
    total_items: usize,
) -> usize {
    let rounded = (cumulative_seconds * f64::from(fps)).round() as usize;
    // Give the current item a frame whenever budget remains. Only a budget
    // smaller than the item count permits later items to receive zero frames.
    let minimum_end = if start_frame < total_frames {
        start_frame + 1
    } else {
        start_frame
    };

    if total_frames >= total_items {
        let remaining_items = total_items - item_position;
        let latest_end = total_frames - remaining_items;
        rounded.clamp(minimum_end, latest_end)
    } else {
        rounded.clamp(minimum_end, total_frames)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::schema::parse_storyboard;

    #[derive(Clone)]
    struct SharedWriter(std::sync::Arc<std::sync::Mutex<Vec<u8>>>);

    impl std::io::Write for SharedWriter {
        fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
            self.0.lock().unwrap().extend_from_slice(buf);
            Ok(buf.len())
        }

        fn flush(&mut self) -> std::io::Result<()> {
            Ok(())
        }
    }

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

    #[test]
    fn storyboard_without_beats_still_shows_every_scene() {
        let mut sb =
            parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        for scene in &mut sb.scenes {
            scene.beats.clear();
        }

        let slots = build_timeline(&sb, 24, 240);
        let plans = scene_plans(&sb, 24, 240);
        assert_eq!(slots.len(), 240);
        assert!(slots.iter().all(|slot| slot.beat_index.is_none()));

        let mut visible_scenes: Vec<_> = slots.iter().map(|slot| slot.scene_index).collect();
        visible_scenes.sort_unstable();
        visible_scenes.dedup();
        assert!(visible_scenes.len() > 1);

        assert_eq!(plans.len(), 2);
        let mut expected_start = 0;
        for (scene_index, plan) in plans.iter().enumerate() {
            assert_eq!(plan.scene_index, scene_index);
            assert_eq!(plan.start_frame, expected_start);
            assert!(plan.end_frame > plan.start_frame);
            for slot in &slots[plan.start_frame..plan.end_frame] {
                assert_eq!(slot.scene_index, scene_index);
                assert_eq!(slot.beat_index, None);
            }
            expected_start = plan.end_frame;
        }
        assert_eq!(expected_start, 240);
    }

    #[test]
    fn short_beat_still_receives_a_frame() {
        let mut sb =
            parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        sb.scenes[0].beats[0].duration = 0.2;

        // Five frames can represent all five beats, but proportional scaling
        // rounds the 0.2-second beat to zero without a one-frame minimum.
        let slots = build_timeline(&sb, 24, 5);
        let total_beats: usize = sb.scenes.iter().map(|scene| scene.beats.len()).sum();
        assert_eq!(slots.len(), 5);
        assert!(slots.iter().all(|slot| slot.beat_index.is_some()));

        let distinct_beats: std::collections::BTreeSet<_> = slots
            .iter()
            .map(|slot| (slot.scene_index, slot.beat_index))
            .collect();
        assert_eq!(distinct_beats.len(), total_beats);
        for beat in distinct_beats {
            let frame_count = slots
                .iter()
                .filter(|slot| (slot.scene_index, slot.beat_index) == beat)
                .count();
            assert!(frame_count >= 1, "beat {beat:?} received no frame");
        }
    }

    #[test]
    fn zero_duration_scenes_still_share_the_budget() {
        let mut sb =
            parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        for scene in &mut sb.scenes {
            scene.duration = 0.0;
            scene.beats.clear();
        }

        let slots = build_timeline(&sb, 24, 240);
        let plans = scene_plans(&sb, 24, 240);
        assert_eq!(slots.len(), 240);
        assert!(slots.iter().all(|slot| slot.beat_index.is_none()));

        let visible_scenes: std::collections::BTreeSet<_> =
            slots.iter().map(|slot| slot.scene_index).collect();
        assert!(visible_scenes.len() > 1);

        assert_eq!(plans.len(), 2);
        assert_eq!(plans[0].start_frame, 0);
        assert_eq!(plans[0].end_frame, 120);
        assert_eq!(plans[1].start_frame, 120);
        assert_eq!(plans[1].end_frame, 240);

        let mut expected_start = 0;
        for (scene_index, plan) in plans.iter().enumerate() {
            assert_eq!(plan.scene_index, scene_index);
            assert_eq!(plan.start_frame, expected_start);
            for slot in &slots[plan.start_frame..plan.end_frame] {
                assert_eq!(slot.scene_index, scene_index);
            }
            expected_start = plan.end_frame;
        }
        assert_eq!(expected_start, 240);
    }

    #[test]
    fn zero_duration_beats_fall_back_to_scene_allocation() {
        let mut sb =
            parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        for scene in &mut sb.scenes {
            for beat in &mut scene.beats {
                beat.duration = 0.0;
            }
        }

        let slots = build_timeline(&sb, 24, 240);
        let plans = scene_plans(&sb, 24, 240);
        assert_eq!(slots.len(), 240);
        assert!(slots.iter().all(|slot| slot.beat_index.is_none()));

        let visible_scenes: std::collections::BTreeSet<_> =
            slots.iter().map(|slot| slot.scene_index).collect();
        assert!(visible_scenes.len() > 1);

        assert_eq!(plans.len(), 2);
        let mut expected_start = 0;
        for (scene_index, plan) in plans.iter().enumerate() {
            assert_eq!(plan.scene_index, scene_index);
            assert_eq!(plan.start_frame, expected_start);
            assert!(plan.end_frame > plan.start_frame);
            for slot in &slots[plan.start_frame..plan.end_frame] {
                assert_eq!(slot.scene_index, scene_index);
            }
            expected_start = plan.end_frame;
        }
        assert_eq!(expected_start, 240);
    }

    #[test]
    fn camera_warns_on_unknown_move() {
        let mut sb =
            parse_storyboard(include_str!("../tests/fixtures/storyboard_valid.json")).unwrap();
        sb.scenes[0].camera.move_kind = "teleport".to_owned();

        let output = std::sync::Arc::new(std::sync::Mutex::new(Vec::new()));
        let writer = SharedWriter(output.clone());
        let subscriber = tracing_subscriber::fmt()
            .with_max_level(tracing::Level::WARN)
            .with_ansi(false)
            .with_writer(move || writer.clone())
            .finish();

        tracing::subscriber::with_default(subscriber, || {
            let camera = camera_at(&sb, 0, 0.5);
            assert_eq!(camera.scale, 1.0);
            assert_eq!(camera.offset_x, 0.0);
            assert_eq!(camera.offset_y, 0.0);
        });

        let bytes = output.lock().unwrap().clone();
        let output = String::from_utf8(bytes).unwrap();
        assert!(output.contains("teleport"), "warning was: {output}");
        assert!(output.contains("WARN"), "warning was: {output}");
    }
}
