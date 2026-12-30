extends Node
## Idle behavior (R-7): eye blinks, breathing and gentle head turning for
## every avatar in `avatar_paths`, so the VRM avatars look alive instead of
## frozen.
##
## Per rig the driver auto-detects by name what the avatar supports:
## - Blinks: the godot-vrm preset animations (`blink`/`blinkLeft`/
##   `blinkRight`) when present (VRM); otherwise the Oculus/ARKit morph
##   targets `eyeBlinkLeft`/`eyeBlinkRight` (Ready Player Me GLBs).
## - Breathing: the first of Chest / UpperChest / Spine2 / Spine1 / Spine.
## - Head turning: the Neck and Head bones; the sway amplitude is split
##   between them so the neck bends a little too.
##
## Head turning is a smooth multi-sine wander (a slow ~6 deg look-around
## plus a faster micro drift, plus a smaller pitch component) applied as a
## world-space rotation around each bone's pivot, so it behaves identically
## on rigs with different bone orientations. Sine phases are randomized
## per rig, so the two avatars never move in lockstep.
##
## While the avatar speaks, the backend's face movement (FaceTrack) takes over
## blinks and head and adds brows, gaze, cheeks and nose; the mouth belongs to
## VisemeDriver. Where there is none, blinks and head turning go on as above.
## Every change between the two fades, so nothing jumps. Breathing crossfades
## to a shallower level while speaking.

const Log := preload("res://scripts/log.gd")

@export var avatar_paths: Array[NodePath] = [NodePath("../Avatar")]
@export var tts_path: NodePath = NodePath("../Tts")

## Blink timing (seconds).
@export var blink_min_gap: float = 1.6
@export var blink_max_gap: float = 5.5
@export var blink_attack: float = 0.05
@export var blink_release: float = 0.13
## Chance that a blink is followed by a second quick blink.
@export var double_blink_chance: float = 0.25

## Breathing (idle level; while speaking it crossfades to breath_speak_weight).
@export var breath_hz: float = 0.22
@export var breath_amp: float = 0.015   # relative chest scale / lift factor
@export var breath_speak_weight: float = 0.35

## Head turning: yaw amplitude (rad) and frequency (Hz) of the slow
## look-around and fast micro-drift sine components; pitch gets
## sway_pitch_factor times the yaw envelope; sway_neck_share of the
## amplitude is applied at the Neck bone instead of the Head bone.
@export var sway_slow_yaw: float = 0.10
@export var sway_slow_hz: float = 0.05
@export var sway_fast_yaw: float = 0.035
@export var sway_fast_hz: float = 0.23
@export var sway_pitch_factor: float = 0.45
@export var sway_neck_share: float = 0.4

## How long the change between idle and speaking movement takes (seconds).
@export var face_fade: float = 0.5

const BREATH_BONE_CANDIDATES: PackedStringArray = ["Chest", "UpperChest", "Spine2", "Spine1", "Spine"]
const EYE_BLINK := "eyeBlink"
const BLINK_MORPH_LEFT: PackedStringArray = ["eyeBlinkLeft", "blinkLeft"]
const BLINK_MORPH_RIGHT: PackedStringArray = ["eyeBlinkRight", "blinkRight"]

## Per-avatar state and bindings.
class Rig:
	var display_name: String = ""
	var avatar: Node = null
	var skeleton: Skeleton3D = null
	# breathing
	var breath_bone: int = -1
	var base_breath_pos: Vector3 = Vector3.ZERO
	var base_breath_rot: Basis = Basis.IDENTITY
	# head turning
	var head_bone: int = -1
	var neck_bone: int = -1
	var base_head_rot: Basis = Basis.IDENTITY
	var base_neck_rot: Basis = Basis.IDENTITY
	# blink: array of binding sets, each an Array[{mesh, index, weight}]
	# (VRM: [blink, blinkLeft, blinkRight]; RPM: [left, right])
	var blink_sets: Array = []
	# per-rig clocks/phases, randomized so avatars are not in lockstep
	var blink_t: float = 0.0
	var blink_age: float = -1.0
	var second_pending: bool = false
	var breath_phase: float = 0.0
	var sway_slow_phase: float = 0.0
	var sway_fast_phase: float = 0.0
	var sway_pitch_phase: float = 0.0
	# idle blink right now, 0..1
	var blink: float = 0.0
	# face movement: the meshes of each shape in FaceTrack.names, what is on
	# the face now ([blink, head x, y, z, shapes...]) and what fades out of it
	var shape_names: PackedStringArray = []
	var shapes: Array = []
	var shown := PackedFloat32Array()
	var fading := PackedFloat32Array()
	var fade_age: float = INF
	var has_face: bool = false

var _rigs: Array[Rig] = []
## Crossfade weight of the breathing motion (1 = fully idle).
var _motion_weight: float = 0.0
var _speaking: bool = false
var _time: float = 0.0
var _rng := RandomNumberGenerator.new()
var _tts: Node
var _face := FaceTrack.new()

func _ready() -> void:
	_rng.randomize()
	_tts = get_node_or_null(tts_path)
	if _tts == null:
		push_warning("IdleDriver: TtsClient not found at %s" % tts_path)
	else:
		_tts.speaking_changed.connect(_on_speaking_changed)
		_tts.face_received.connect(_face.add)
		_tts.stream_reset.connect(_face.clear)
	for p in avatar_paths:
		var avatar := get_node_or_null(p)
		if avatar == null:
			push_error("IdleDriver: avatar not found at %s" % p)
			continue
		_rigs.append(_build_rig(avatar))
	if _rigs.is_empty():
		push_error("IdleDriver: no avatars under %s" % [avatar_paths])

## Re-target the driver at a single avatar (avatar picker, R-16): the old
## rig's bindings are dropped (its node is freed by chat.gd) and a fresh
## rig is built for the new avatar.
func set_avatar(avatar: Node) -> void:
	_rigs.clear()
	_rigs.append(_build_rig(avatar))

func _process(delta: float) -> void:
	_time += delta
	var face := {} if _tts == null else _face.sample(_tts.get_stream_position())
	for rig in _rigs:
		_update_blink(rig, delta, not face.is_empty())
		_update_breathing(rig, delta)
		_update_face(rig, delta, face)

# ---------------------------------------------------------------- blinking

## Blink envelope: 0 outside, ramp up over `attack`, decay over `release`.
## Static/pure so it can be unit tested.
static func blink_envelope(age: float, attack: float, release: float) -> float:
	if age < 0.0:
		return 0.0
	if age < attack:
		return age / attack
	return exp(-(age - attack) / release)

## `hold`: finish a blink, but start none (the face movement has its own).
func _update_blink(rig: Rig, delta: float, hold: bool = false) -> void:
	var e := 0.0
	if rig.blink_age >= 0.0:
		rig.blink_age += delta
		e = blink_envelope(rig.blink_age, blink_attack, blink_release)
		if e < 0.01:
			rig.blink_age = -1.0
			e = 0.0
			if rig.second_pending:
				rig.second_pending = false
				rig.blink_t = 0.09  # quick second blink
			else:
				rig.blink_t = _next_gap()
	elif not hold:
		rig.blink_t -= delta
		if rig.blink_t <= 0.0:
			rig.blink_age = 0.0
			rig.second_pending = _rng.randf() < double_blink_chance
	rig.blink = e
	_set_blink(rig, e)

func _next_gap() -> float:
	return _rng.randf_range(blink_min_gap, blink_max_gap)

func _set_blink(rig: Rig, value: float) -> void:
	for binding_set in rig.blink_sets:
		for b in binding_set:
			b["mesh"].set_blend_shape_value(b["index"], value * float(b["weight"]))

# ------------------------------------------------------------- breathing

func _on_speaking_changed(speaking: bool) -> void:
	_speaking = speaking

func _update_breathing(rig: Rig, delta: float) -> void:
	# Crossfade the breathing depth while speaking (shallow, not stopped).
	var target := breath_speak_weight if _speaking else 1.0
	_motion_weight = lerpf(_motion_weight, target, 1.0 - exp(-delta / 0.5))
	if rig.breath_bone < 0:
		return
	rig.breath_phase = fmod(rig.breath_phase + delta * breath_hz * TAU, TAU)
	var s := sin(rig.breath_phase) * _motion_weight
	if absf(s) < 0.0005:
		return  # offset negligible; leave the pose exactly as authored
	var p := rig.base_breath_pos
	var lift: float = p.y + breath_amp * 0.25 * s
	var scale_off: float = breath_amp * s
	var pos := Vector3(p.x * (1.0 + scale_off), lift, p.z * (1.0 + scale_off))
	rig.skeleton.set_bone_pose_position(rig.breath_bone, pos)
	var sway := rig.base_breath_rot.rotated(Vector3.UP, 0.01 * sin(rig.breath_phase) * _motion_weight)
	rig.skeleton.set_bone_pose_rotation(rig.breath_bone, sway)

# ---------------------------------------------------------- head turning

## Pure head-turn waveform: returns (yaw, pitch) in radians as the sum of a
## slow look-around sine and a faster micro-drift sine (pitch gets its own
## phases and a smaller envelope). Static/pure for unit testing.
static func head_sway(t: float, slow_phase: float, fast_phase: float,
		pitch_phase: float, slow_hz: float, fast_hz: float,
		slow_amp: float, fast_amp: float, pitch_factor: float) -> Vector2:
	var yaw := slow_amp * sin(TAU * slow_hz * t + slow_phase) \
		+ fast_amp * sin(TAU * fast_hz * t + fast_phase)
	var pitch := pitch_factor * (slow_amp * sin(TAU * slow_hz * t + pitch_phase) \
		+ fast_amp * sin(TAU * fast_hz * 1.31 * t + pitch_phase * 1.7))
	return Vector2(yaw, pitch)

## The idle head turn as a rotation vector (axis * angle, world axes).
func _idle_head(rig: Rig) -> Vector3:
	var s := head_sway(_time, rig.sway_slow_phase, rig.sway_fast_phase,
		rig.sway_pitch_phase, sway_slow_hz, sway_fast_hz,
		sway_slow_yaw, sway_fast_yaw, sway_pitch_factor)
	var turn := Quaternion(Vector3.UP, s.x) * Quaternion(Vector3.RIGHT, s.y)
	return turn.get_axis() * turn.get_angle() if turn.get_angle() > 0.0001 \
		else Vector3.ZERO

func _turn_head(rig: Rig, turn: Vector3) -> void:
	# Neck first so the Head bone's pivot follows the neck bend, then the
	# Head adds its own share on top - a natural bend spread over the chain.
	_apply_bone_sway(rig, rig.neck_bone, rig.base_neck_rot, turn * sway_neck_share)
	_apply_bone_sway(rig, rig.head_bone, rig.base_head_rot,
		turn * (1.0 - sway_neck_share))

## Rotate `bone` by a rotation vector in world axes around its pivot, composed
## onto its authored pose rotation. The desired *global* rotation is conjugated by the parent's current global basis to get the
## local pose rotation, so the turn is along world axes no matter how the
## rig's bone frames are oriented.
func _apply_bone_sway(rig: Rig, bone: int, base_rot: Basis, turn: Vector3) -> void:
	if bone < 0:
		return
	var skeleton := rig.skeleton
	var parent := skeleton.get_bone_parent(bone)
	var ancestor: Basis = skeleton.get_bone_global_pose(parent).basis if parent >= 0 else Basis.IDENTITY
	var angle := turn.length()
	var world := Basis(turn / angle, angle) if angle > 0.0001 else Basis.IDENTITY
	skeleton.set_bone_pose_rotation(bone, ancestor.inverse() * world * ancestor * base_rot)

# ------------------------------------------------- face while speaking

## Blink, head and face shapes for this frame: from `face` (FaceTrack.sample)
## or, where that is empty, from the idle movement. When one takes over from
## the other, the difference to what was shown fades out.
func _update_face(rig: Rig, delta: float, face: Dictionary) -> void:
	var has_face := not face.is_empty()
	if has_face and rig.shape_names != _face.names:
		_bind_shapes(rig)
	var head: Vector3 = face["head"] if has_face else _idle_head(rig)
	var target := PackedFloat32Array([0.0 if has_face else rig.blink,
		head.x, head.y, head.z])
	target.resize(4 + rig.shapes.size())
	if has_face:
		var weights: PackedFloat32Array = face["weights"]
		for i in rig.shapes.size():
			if rig.shape_names[i].begins_with(EYE_BLINK):
				# Both lids together, through the avatar's own blink.
				target[0] = maxf(target[0], weights[i])
			else:
				target[4 + i] = weights[i]
	rig.shown.resize(target.size())
	if has_face != rig.has_face:
		rig.has_face = has_face
		rig.fade_age = 0.0
		rig.fading = rig.shown.duplicate()
		for i in target.size():
			rig.fading[i] -= target[i]
	rig.fade_age += delta
	var left := 1.0 - smoothstep(0.0, face_fade, rig.fade_age)
	if left > 0.0:
		for i in target.size():
			target[i] += rig.fading[i] * left
	rig.shown = target
	_set_blink(rig, clampf(target[0], 0.0, 1.0))
	_turn_head(rig, Vector3(target[1], target[2], target[3]))
	# Up to and with the step that ends the fade: the face is at rest then.
	if has_face or rig.fade_age - delta < face_fade:
		_show_shapes(rig)

func _show_shapes(rig: Rig) -> void:
	for i in rig.shapes.size():
		for b in rig.shapes[i]:
			b["mesh"].set_blend_shape_value(b["index"],
				clampf(rig.shown[4 + i], 0.0, 1.0))

func _bind_shapes(rig: Rig) -> void:
	rig.shape_names = _face.names
	rig.shapes = []
	var missing := PackedStringArray()
	for shape in rig.shape_names:
		var bound: Array = []
		if not shape.begins_with(EYE_BLINK):   # goes through blink_sets
			bound = _bind_named_morphs(rig.avatar, [shape])
			if bound.is_empty():
				missing.append(shape)
		rig.shapes.append(bound)
	Log.log("IdleDriver[%s]: %d face shapes, not on this avatar: %s" % [
		rig.display_name, rig.shapes.size(), missing])

# ------------------------------------------------------------- discovery

func _build_rig(avatar: Node) -> Rig:
	var rig := Rig.new()
	rig.display_name = String(avatar.name)
	rig.avatar = avatar
	rig.skeleton = _find_skeleton(avatar)
	if rig.skeleton == null:
		push_error("IdleDriver[%s]: no Skeleton3D found" % rig.display_name)
	else:
		_find_breath_bone(rig)
		_find_head_bones(rig)
	rig.blink_sets = _detect_blink_bindings(avatar)
	rig.blink_t = _next_gap()
	rig.breath_phase = _rng.randf_range(0.0, TAU)
	rig.sway_slow_phase = _rng.randf_range(0.0, TAU)
	rig.sway_fast_phase = _rng.randf_range(0.0, TAU)
	rig.sway_pitch_phase = _rng.randf_range(0.0, TAU)
	var set_sizes: Array[int] = []
	for binding_set in rig.blink_sets:
		set_sizes.append((binding_set as Array).size())
	Log.log("IdleDriver[%s]: blink sets=%s, breath bone=%d, neck bone=%d, head bone=%d" % [
		rig.display_name, set_sizes, rig.breath_bone, rig.neck_bone, rig.head_bone])
	return rig

func _find_breath_bone(rig: Rig) -> void:
	for candidate in BREATH_BONE_CANDIDATES:
		var bone := rig.skeleton.find_bone(candidate)
		if bone >= 0:
			rig.breath_bone = bone
			rig.base_breath_pos = rig.skeleton.get_bone_pose_position(bone)
			rig.base_breath_rot = rig.skeleton.get_bone_pose_rotation(bone)
			return
	push_warning("IdleDriver[%s]: no breathing bone (%s)" % [
		rig.display_name, ", ".join(BREATH_BONE_CANDIDATES)])

func _find_head_bones(rig: Rig) -> void:
	rig.head_bone = rig.skeleton.find_bone("Head")
	rig.neck_bone = rig.skeleton.find_bone("Neck")
	if rig.head_bone < 0 and rig.neck_bone < 0:
		push_warning("IdleDriver[%s]: no Neck/Head bones for head turning" % rig.display_name)
		return
	if rig.head_bone >= 0:
		rig.base_head_rot = rig.skeleton.get_bone_pose_rotation(rig.head_bone)
	if rig.neck_bone >= 0:
		rig.base_neck_rot = rig.skeleton.get_bone_pose_rotation(rig.neck_bone)

## VRM: the godot-vrm preset animations identify the blink morph targets,
## exactly like VisemeDriver does for visemes, so no names are hardcoded.
## RPM/GLB: bind the Oculus/ARKit eyeBlink morphs by name.
func _detect_blink_bindings(avatar: Node) -> Array:
	var anim_player := _find_animation_player(avatar)
	if anim_player != null and anim_player.has_animation("blink"):
		var viseme_script := preload("res://scripts/viseme_driver.gd")
		var sets: Array = []
		for anim_name in ["blink", "blinkLeft", "blinkRight"]:
			if not anim_player.has_animation(anim_name):
				push_warning("IdleDriver[%s]: avatar has no '%s' animation" % [
					avatar.name, anim_name])
				continue
			sets.append(viseme_script.extract_blendshape_bindings(
				anim_player.get_animation(anim_name), anim_player))
		return sets
	return [
		_bind_named_morphs(avatar, BLINK_MORPH_LEFT),
		_bind_named_morphs(avatar, BLINK_MORPH_RIGHT),
	]

## Bind every mesh morph target under `avatar` whose name matches one of
## `names` (first match per mesh); one morph can live on head + teeth.
func _bind_named_morphs(avatar: Node, names: PackedStringArray) -> Array:
	var bound: Array = []
	for mesh in VisemeDriver._collect_mesh_instances(avatar):
		if mesh.mesh == null:
			continue
		for name in names:
			var found := false
			for i in mesh.mesh.get_blend_shape_count():
				if mesh.mesh.get_blend_shape_name(i) == name:
					bound.append({"mesh": mesh, "index": i, "weight": 1.0})
					found = true
					break
			if found:
				break
	return bound

func _find_skeleton(node: Node) -> Skeleton3D:
	if node is Skeleton3D:
		return node as Skeleton3D
	for c in node.get_children():
		var found := _find_skeleton(c)
		if found != null:
			return found
	return null

func _find_animation_player(node: Node) -> AnimationPlayer:
	if node is AnimationPlayer:
		return node as AnimationPlayer
	for c in node.get_children():
		var found := _find_animation_player(c)
		if found != null:
			return found
	return null

## Diagnostics/test hook: the live Rig objects.
func get_rigs() -> Array:
	return _rigs

## Diagnostics/test hook: per-rig summary of what was detected.
func get_rig_diagnostics() -> Array:
	var out: Array = []
	for rig in _rigs:
		var set_sizes: Array[int] = []
		for binding_set in rig.blink_sets:
			set_sizes.append((binding_set as Array).size())
		out.append({
			"name": rig.display_name,
			"blink_sets": set_sizes,
			"breath_bone": rig.breath_bone,
			"neck_bone": rig.neck_bone,
			"head_bone": rig.head_bone,
		})
	return out
