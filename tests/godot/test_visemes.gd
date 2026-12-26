extends SceneTree
# Headless test for VisemeDriver (R-6/R-10/R-11/R-13/R-16): (a) pure timeline
# sampling unit checks for both profiles, (b) binding extraction through the
# real scene (chat.tscn) for both selectable VRM avatars: man_v2.vrm and
# woman_v2.vrm must bind all 14 RPM15 visemes by morph name on both mouth
# meshes (head + lower teeth) (R-10).
# Run: Godot --headless --path . --script res://tests/godot/test_visemes.gd

const ChatPage := preload("res://tests/godot/chat_page.gd")
const VisemeDriverScript := preload("res://scripts/viseme_driver.gd")

var _main: Node
var _failures: int = 0

func _initialize() -> void:
	_test_sample_targets()
	_test_sample_targets_oculus()

func _process(_delta: float) -> bool:
	for avatar in ["man_v2", "woman_v2"]:
		_main = ChatPage.open(root, avatar)
		var driver := _main.get_node("Visemes")
		_check_bindings(driver, avatar, 2)
		_check_stale_segments(driver)
		_main.free()   # runs TtsClient teardown so nothing leaks at exit
	if _failures > 0:
		print("TEST FAIL: %d problem(s)" % _failures)
		quit(1)
		return true
	print("TEST: viseme driver OK")
	quit(0)
	return true

## `min_per_viseme` is the expected number of viseme_* blendshape bindings
## per viseme on the current avatar (VRM v2 models: head + teeth = 2).
func _check_bindings(driver: Node, label: String, min_per_viseme: int) -> void:
	var counts: Dictionary = driver.get_binding_counts()
	print("TEST: %s RPM15 binding counts = %s" % [label, counts])
	for v in VisemeDriverScript.VISEMES_RPM15:
		if int(counts.get(v, 0)) < min_per_viseme:
			print("TEST FAIL: <%d viseme_ blendshape bindings for '%s' on %s"
				% [min_per_viseme, v, label])
			_failures += 1

## A reply's timings are over with its audio: the next one starts at 0 again.
func _check_stale_segments(driver: Node) -> void:
	var tts := _main.get_node("Tts")
	tts.segment_received.emit({"start_time": 6.0, "duration": 3.0,
		"oculus": [{"v": "aa", "t0": 0.1, "t1": 2.9}]})
	tts._active_ids["voice-1"] = true
	if driver._segments.size() != 1:
		print("TEST FAIL: the segment did not arrive")
		_failures += 1
	tts.stop_and_clear()
	if not driver._segments.is_empty():
		print("TEST FAIL: timings of the last reply still move the mouth")
		_failures += 1

func _test_sample_targets() -> void:
	var segs: Array = [
		{"start_time": 0.0, "duration": 1.0, "visemes": [
			{"v": "aa", "t0": 0.1, "t1": 0.3},
			{"v": "sil", "t0": 0.3, "t1": 0.4},
			{"v": "ih", "t0": 0.4, "t1": 0.6},
		]},
		{"start_time": 2.0, "duration": 1.0, "visemes": [
			{"v": "oh", "t0": 0.2, "t1": 0.5},
		]},
	]
	var s := VisemeDriverScript
	var cases := [
		[0.05, {}],                                  # before first span
		[0.2, {"aa": 1.0}],                          # inside aa
		[0.35, {}],                                  # sil gap
		[0.5, {"ih": 1.0}],                          # inside ih
		[1.5, {}],                                   # between segments
		[2.3, {"oh": 1.0}],                          # second segment offset
		[2.6, {}],                                   # past last span
	]
	for c in cases:
		var got: Dictionary = s.sample_targets(
			segs, c[0], VisemeDriverScript.VISEMES, "visemes")
		var want: Dictionary = c[1]
		for v in VisemeDriverScript.VISEMES:
			var expect: float = want.get(v, 0.0)
			if not is_equal_approx(float(got[v]), expect):
				print("TEST FAIL: pos=", c[0], " viseme=", v,
					" got=", got[v], " want=", expect)
				_failures += 1

func _test_sample_targets_oculus() -> void:
	# RPM15 reads the "oculus" spans; segments without that key must not crash.
	var segs: Array = [
		{"start_time": 0.0, "duration": 1.0, "visemes": [
			{"v": "ee", "t0": 0.0, "t1": 1.0},
		], "oculus": [
			{"v": "DD", "t0": 0.0, "t1": 0.1},
			{"v": "I", "t0": 0.1, "t1": 0.3},
			{"v": "sil", "t0": 0.3, "t1": 0.5},
			{"v": "SS", "t0": 0.5, "t1": 0.7},
		]},
		{"start_time": 2.0, "duration": 1.0},  # no oculus key at all
	]
	var s := VisemeDriverScript
	var cases := [
		[0.05, {"DD": 1.0}],
		[0.2, {"I": 1.0}],
		[0.4, {}],                       # sil
		[0.6, {"SS": 1.0}],
		[1.0, {}],                       # past segment spans
		[2.5, {}],                       # segment without oculus spans
	]
	for c in cases:
		var got: Dictionary = s.sample_targets(
			segs, c[0], VisemeDriverScript.VISEMES_RPM15, "oculus")
		var want: Dictionary = c[1]
		for v in VisemeDriverScript.VISEMES_RPM15:
			var expect: float = want.get(v, 0.0)
			if not is_equal_approx(float(got[v]), expect):
				print("TEST FAIL: oculus pos=", c[0], " viseme=", v,
					" got=", got[v], " want=", expect)
				_failures += 1
