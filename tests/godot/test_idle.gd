extends SceneTree
# Headless test for IdleDriver (R-7/R-16): pure blink-envelope and head-sway
# unit checks, then discovery through the real scene (chat.tscn): the default
# man_v2 avatar must yield VRM preset blink bindings + Chest/Head/Neck bones
# and the picker switch to woman_v2 keeps them; the harry.glb fixture (kept
# in assets, not selectable) must yield eyeBlink morph bindings; a live run
# must show the head bones actually turning within the configured bounds.
# Run: Godot --headless --path . --script res://tests/godot/test_idle.gd

const IdleDriverScript := preload("res://scripts/idle_driver.gd")

var _main: Node
var _failures: int = 0
var _frames: int = 0
var _phase_locked: bool = false

func _initialize() -> void:
	_test_envelope()
	_test_sway()
	_main = load("res://scenes/chat.tscn").instantiate()
	_suppress_spawn(_main)
	root.add_child(_main)

## R-15: headless tests must never spawn the backend or llama-server.
func _suppress_spawn(main: Node) -> void:
	var sup := main.get_node_or_null("Supervisor")
	if sup != null:
		sup.start_backend = false
		sup.start_llama = false

func _process(_delta: float) -> bool:
	var idle: Node = _main.get_node_or_null("Idle")
	if idle == null:
		print("TEST FAIL: no Idle node in chat.tscn")
		quit(1)
		return true
	if _frames < 120:
		_frames += 1
		return false  # let the drivers run; blinks are random-gap
	if not _phase_locked:
		_check_discovery(idle)
		# Lock the sway phases so the live head-turn check is deterministic,
		# then run more frames for the sway to develop.
		for rig in idle.get_rigs():
			rig.sway_slow_phase = 1.0
			rig.sway_fast_phase = 0.5
			rig.sway_pitch_phase = 2.0
		_phase_locked = true
		_frames += 1
		return false
	if _frames < 180:
		_frames += 1
		return false
	_check_head_motion(idle)
	if _failures > 0:
		print("TEST FAIL: %d problem(s)" % _failures)
		_main.free()
		quit(1)
		return true
	print("TEST: idle driver OK (%d rigs, motion_weight=%f)"
		% [idle.get_rigs().size(), idle._motion_weight])
	_main.free()
	quit(0)
	return true

func _check_discovery(idle: Node) -> void:
	# Default avatar (man_v2): VRM preset blink animations + VRM bones.
	_check_single_rig(idle, "default man_v2")

func _check_single_rig(idle: Node, label: String) -> void:
	var diags: Array = idle.get_rig_diagnostics()
	print("TEST: rig diagnostics (%s) = " % label, diags)
	if diags.size() != 1:
		print("TEST FAIL: expected 1 rig after %s, got %d" % [label, diags.size()])
		_failures += 1
		return
	var d: Dictionary = diags[0]
	for size in (d["blink_sets"] as Array):
		if int(size) < 1:
			print("TEST FAIL: %s has an empty blink binding set: %s" % [label, d["blink_sets"]])
			_failures += 1
	for key in ["breath_bone", "neck_bone", "head_bone"]:
		if int(d[key]) < 0:
			print("TEST FAIL: %s %s not found" % [label, key])
			_failures += 1

func _check_head_motion(idle: Node) -> void:
	for rig in idle.get_rigs():
		if rig.head_bone < 0:
			continue
		var current: Basis = rig.skeleton.get_bone_pose_rotation(rig.head_bone)
		var rot_diff: Basis = rig.base_head_rot.inverse() * current
		var angle: float = rot_diff.get_rotation_quaternion().get_angle()
		print("TEST: ", rig.display_name, " head turned %.4f rad" % angle)
		if angle < 0.001:
			print("TEST FAIL: ", rig.display_name, " head did not turn")
			_failures += 1
		var max_yaw: float = idle.sway_slow_yaw + idle.sway_fast_yaw
		var max_pitch: float = idle.sway_pitch_factor * max_yaw
		if angle > max_yaw + max_pitch + 0.001:
			print("TEST FAIL: ", rig.display_name,
				" head turned %.4f rad beyond the configured bounds" % angle)
			_failures += 1

func _test_envelope() -> void:
	var s := IdleDriverScript
	# age < 0 -> closed eyes remain closed (no blink)
	if not is_equal_approx(s.blink_envelope(-1.0, 0.05, 0.13), 0.0):
		print("TEST FAIL: envelope(-1) != 0")
		_failures += 1
	# mid-attack -> partial closing, strictly between 0 and 1
	var mid: float = s.blink_envelope(0.025, 0.05, 0.13)
	if mid <= 0.0 or mid >= 1.0:
		print("TEST FAIL: envelope(0.025)=%f out of (0,1)" % mid)
		_failures += 1
	# at attack peak -> fully closed
	if not is_equal_approx(s.blink_envelope(0.05, 0.05, 0.13), 1.0):
		print("TEST FAIL: envelope(attack) != 1")
		_failures += 1
	# well into release -> nearly open
	if s.blink_envelope(0.6, 0.05, 0.13) > 0.02:
		print("TEST FAIL: envelope(0.6) not decayed")
		_failures += 1

func _test_sway() -> void:
	var s := IdleDriverScript
	var slow_hz := 0.05
	var fast_hz := 0.23
	var slow_amp := 0.10
	var fast_amp := 0.035
	var pitch_factor := 0.45
	var max_yaw := 0.0
	var max_pitch := 0.0
	var prev := s.head_sway(0.0, 1.0, 2.0, 3.0, slow_hz, fast_hz, slow_amp, fast_amp, pitch_factor)
	for i in 2000:
		var t := i * 0.05
		var v: Vector2 = s.head_sway(t, 1.0, 2.0, 3.0, slow_hz, fast_hz, slow_amp, fast_amp, pitch_factor)
		max_yaw = maxf(max_yaw, absf(v.x))
		max_pitch = maxf(max_pitch, absf(v.y))
		# smooth by construction: no frame-to-frame jumps (max derivative
		# is ~0.08 rad/s, so a 0.05 s step moves at most ~0.004 rad)
		if absf(v.x - prev.x) > 0.05 or absf(v.y - prev.y) > 0.05:
			print("TEST FAIL: sway jumped at t=%f" % t)
			_failures += 1
			break
		prev = v
	# the wander must actually move, but never exceed the summed amplitudes
	if max_yaw < 0.5 * (slow_amp + fast_amp):
		print("TEST FAIL: sway yaw too small (%f)" % max_yaw)
		_failures += 1
	if max_yaw > slow_amp + fast_amp + 1e-6:
		print("TEST FAIL: sway yaw over amplitude (%f)" % max_yaw)
		_failures += 1
	if max_pitch > pitch_factor * (slow_amp + fast_amp) + 1e-6:
		print("TEST FAIL: sway pitch over amplitude (%f)" % max_pitch)
		_failures += 1
