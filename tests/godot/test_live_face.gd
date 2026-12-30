extends SceneTree
# Headless test that the face really moves, on both avatars (R-6, R-7):
# segment timelines fed through TtsClient must open and close the mouth
# morphs with smoothing (RPM15 as used, and VRM5 for plain VRM avatars), the
# backend's face movement must move the rest without a jump or the mouth, a
# blink must close and reopen the eyes, and breathing must move the chest,
# less while speaking. Time is stepped by hand, so the result is exact.
# Run: Godot --headless --path . --script res://tests/godot/test_live_face.gd

const ChatPage := preload("res://tests/godot/chat_page.gd")
const STEP := 1.0 / 60.0

## The driver only needs a clock and the segment signal from the client.
class FakeTts extends Node:
	signal segment_received(segment: Dictionary)
	signal speaking_changed(speaking: bool)
	signal stream_reset
	var pos := 0.0
	func get_stream_position() -> float:
		return pos

var _main: Node
var _failures := 0
var _frames := 0

func _process(_delta: float) -> bool:
	_frames += 1
	if _frames < 3:
		return false
	if _frames > 3:
		print("TEST FAIL: did not reach quit (script error?)")
		quit(1)
		return true
	for label: String in ["man_v2", "woman_v2"]:
		_main = ChatPage.open(root, label)
		var avatar := _main.get_node("Avatar")
		_check_mouth(avatar, VisemeDriver.Profile.RPM15, "oculus", "PP", label)
		_check_mouth(avatar, VisemeDriver.Profile.VRM5, "visemes", "ou", label)
		_check_lips_meet(label)
		_check_blink(label)
		_check_face(label)
		_check_breathing(label)
		_main.free()
	print("TEST: live face %s" % ("OK" if _failures == 0
		else "FAIL (%d)" % _failures))
	quit(0 if _failures == 0 else 1)
	return true

func _check_mouth(avatar: Node, profile: int, key: String, second: String,
		label: String) -> void:
	var what := "%s %s" % [label, key]
	var tts := FakeTts.new()
	tts.name = "FakeTts"
	_main.add_child(tts)
	var driver := VisemeDriver.new()
	driver.profile = profile
	driver.tts_path = NodePath("../FakeTts")
	_main.add_child(driver)
	# 0.0-0.3 "aa", 0.3-0.6 a different shape, then silence
	tts.segment_received.emit({"start_time": 0.0, "duration": 0.6, key: [
		{"v": "aa", "t0": 0.0, "t1": 0.3},
		{"v": second, "t0": 0.3, "t1": 0.6}]})
	driver._process(STEP)
	var first := _mouth(driver, "aa")
	_expect(first > 0.05 and first < 0.95,
		"%s: the mouth opens smoothly, not in one frame (%.2f)" % [what, first])
	_run(driver, tts, 0.28)
	_expect(_mouth(driver, "aa") > 0.95, "%s: aa is fully open" % what)
	_run(driver, tts, 0.58)
	_expect(_mouth(driver, second) > 0.95, "%s: %s follows" % [what, second])
	_expect(_mouth(driver, "aa") < 0.05, "%s: aa has closed" % what)
	_run(driver, tts, 1.4)
	_expect(_mouth(driver, second) == 0.0, "%s: silence closes the mouth" % what)
	driver.free()
	tts.free()

## Before a p the open mouth lets go faster than before other sounds (R-6).
func _check_lips_meet(label: String) -> void:
	var left := {}
	for next: String in ["PP", "FF", "SS"]:
		var tts := FakeTts.new()
		tts.name = "FakeTts"
		_main.add_child(tts)
		var driver := VisemeDriver.new()
		driver.profile = VisemeDriver.Profile.RPM15
		driver.tts_path = NodePath("../FakeTts")
		_main.add_child(driver)
		tts.segment_received.emit({"start_time": 0.0, "duration": 0.6, "oculus": [
			{"v": "aa", "t0": 0.0, "t1": 0.3}, {"v": next, "t0": 0.3, "t1": 0.6}]})
		_run(driver, tts, 0.36)
		left[next] = _mouth(driver, "aa")
		driver.free()
		tts.free()
	_expect(left["PP"] < 0.1 and left["FF"] < 0.1,
		"%s: the mouth is shut 60 ms into a p or f (%s)" % [label, left])
	_expect(left["SS"] > 0.15, "%s: other sounds still flow" % label)

## The backend's movement (R-7), through the real client's signal.
func _check_face(label: String) -> void:
	var idle := _main.get_node("Idle")
	var rig: Object = idle.get_rigs()[0]
	var names := ["browInnerUp", "eyeBlinkLeft", "eyeBlinkRight",
		"eyeLookInLeft", "noseSneerLeft", "cheekSquintLeft"]
	var weights: Array = []
	var head: Array = []
	for i in 50:   # 2 s, with one blink of 3 frames
		var lid := 1.0 if i in [30, 31, 32] else 0.0
		weights.append([0.6, lid, lid, 0.3, 0.2, 0.1])
		head.append([0.0, 0.2, 0.05])
	var track: FaceTrack = idle._face
	rig.blink_age = -1.0
	rig.blink_t = 0.0   # an idle blink is due, and must not start now
	_main.get_node("Tts").face_received.emit({"start_time": 0.02, "fps": 25,
		"names": names, "weights": weights, "head": head})
	var brow := _shape(rig, "browInnerUp")
	var blink: Dictionary = rig.blink_sets[0][0]
	var jump := 0.0
	var blinks := 0
	var top := 0.0
	idle._update_face(rig, STEP, {})   # from the bare model to the idle pose
	var was := {"brow": brow.call(), "head": _head(rig)}
	var pos := -0.5
	while pos < 3.5:
		pos += STEP
		if pos > 2.0:
			rig.blink_t = 9.0
		var face := track.sample(pos)
		idle._time += STEP
		idle._update_blink(rig, STEP, not face.is_empty() or pos < 0.0)
		idle._update_face(rig, STEP, face)
		var now := {"brow": brow.call(), "head": _head(rig)}
		jump = maxf(jump, maxf(absf(now["brow"] - was["brow"]),
			(now["head"] as Quaternion).angle_to(was["head"])))
		was = now
		var lid: float = blink["mesh"].get_blend_shape_value(blink["index"]) \
			/ float(blink["weight"])
		if lid > 0.95 and top <= 0.95:
			blinks += 1
		top = lid
		if absf(pos - 1.0) < STEP / 2.0:
			_expect(absf(now["brow"] - 0.6) < 0.01,
				"%s: the brows follow the voice (%.2f)" % [label, now["brow"]])
			var turned := _head(rig).angle_to(
				(rig.base_head_rot as Basis).get_rotation_quaternion())
			_expect(absf(turned - 0.6 * Vector3(0.0, 0.2, 0.05).length()) < 0.02,
				"%s: the head takes its share of the turn (%.3f)" % [label, turned])
	_expect(blinks == 1, "%s: one full blink, the face's own (%d)" % [label, blinks])
	_expect(jump < 0.06, "%s: nothing jumps (%.3f in a frame)" % [label, jump])
	_expect(brow.call() == 0.0, "%s: the face rests afterwards" % label)
	for i in names.size():
		_expect(names[i].begins_with("eyeBlink") or not rig.shapes[i].is_empty(),
			"%s: has %s" % [label, names[i]])
	_main.get_node("Tts").stream_reset.emit()
	_expect(track.sample(1.0).is_empty(), "%s: dropped with its audio" % label)

func _head(rig: Object) -> Quaternion:
	return rig.skeleton.get_bone_pose_rotation(rig.head_bone)

## Reads the shape on the first mesh that has it.
func _shape(rig: Object, shape: String) -> Callable:
	for mesh in VisemeDriver._collect_mesh_instances(rig.avatar):
		for i in mesh.mesh.get_blend_shape_count():
			if mesh.mesh.get_blend_shape_name(i) == shape:
				return func() -> float: return mesh.get_blend_shape_value(i)
	_expect(false, "no %s on this avatar" % shape)
	return func() -> float: return -1.0

func _run(driver: Node, tts: FakeTts, until: float) -> void:
	while tts.pos < until:
		tts.pos += STEP
		driver._process(STEP)

## The value on the mesh itself, relative to the binding's full weight.
func _mouth(driver: Node, viseme: String) -> float:
	var bound: Array = driver._bindings.get(viseme, [])
	if bound.is_empty():
		_expect(false, "no mesh bound for %s" % viseme)
		return -1.0
	var b: Dictionary = bound[0]
	return b["mesh"].get_blend_shape_value(b["index"]) / float(b["weight"])

func _check_blink(label: String) -> void:
	var idle := _main.get_node("Idle")
	var rig: Object = idle.get_rigs()[0]
	var b: Dictionary = rig.blink_sets[0][0]
	rig.blink_age = -1.0
	rig.blink_t = 0.0
	idle._update_blink(rig, STEP)
	rig.second_pending = false
	var top := 0.0
	for i in 90:   # 1.5 s, less than the shortest gap between blinks
		idle._update_blink(rig, STEP)
		top = maxf(top, b["mesh"].get_blend_shape_value(b["index"]))
	_expect(top > 0.7 * float(b["weight"]), "%s: a blink closes the eyes (%.2f)"
		% [label, top])
	_expect(b["mesh"].get_blend_shape_value(b["index"]) == 0.0,
		"%s: the eyes open again" % label)
	_expect(rig.blink_t > 0.0 and rig.blink_t <= idle.blink_max_gap,
		"%s: the next blink is scheduled" % label)

func _check_breathing(label: String) -> void:
	var idle := _main.get_node("Idle")
	idle._on_speaking_changed(false)
	var resting := _chest_travel(idle)
	idle._on_speaking_changed(true)
	var speaking := _chest_travel(idle)
	idle._on_speaking_changed(false)
	_expect(resting > 0.0001, "%s: the chest moves (%.5f)" % [label, resting])
	_expect(speaking > 0.0 and speaking < 0.6 * resting,
		"%s: breathing is shallower while speaking (%.5f)" % [label, speaking])

## Peak chest offset over one full breath, after the crossfade settled.
func _chest_travel(idle: Node) -> float:
	var rig: Object = idle.get_rigs()[0]
	for i in 300:
		idle._update_breathing(rig, STEP)
	var top := 0.0
	for i in int(1.0 / idle.breath_hz / STEP):
		idle._update_breathing(rig, STEP)
		top = maxf(top, rig.skeleton.get_bone_pose_position(rig.breath_bone)
			.distance_to(rig.base_breath_pos))
	return top

func _expect(ok: bool, what: String) -> void:
	print(("TEST OK (%s)" if ok else "TEST FAIL (%s)") % what)
	if not ok:
		_failures += 1
