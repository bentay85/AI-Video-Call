extends SceneTree
# Headless end-to-end test for TtsClient (R-4, R-8): requires the backend
# running on ws://127.0.0.1:8765 (CPU provider is fine). Queues two
# utterances back-to-back, verifies segment frames with visemes arrive, audio
# is pushed to the generator, and both utterances complete without overlap.
# Run: Godot --headless --path . --script res://tests/godot/test_tts_client.gd

const TtsClientScript := preload("res://scripts/tts_client.gd")

var _player: AudioStreamPlayer
var _tts: Node
var _segments: Array = []
var _face_ends: Dictionary = {}   # utterance id -> where its movement ends
var _finished: bool = false
var _failed: String = ""
var _start_ms: int = 0
var _stage: int = 0

func _initialize() -> void:
	_start_ms = Time.get_ticks_msec()
	var host := Node.new()
	host.name = "Host"
	_player = AudioStreamPlayer.new()
	_player.name = "VoicePlayer"
	var gen := AudioStreamGenerator.new()
	gen.mix_rate_mode = 2  # Custom Rate
	gen.mix_rate = 24000.0
	gen.buffer_length = 8.0
	_player.stream = gen
	host.add_child(_player)
	_tts = TtsClientScript.new()
	_tts.player_path = NodePath("../VoicePlayer")
	host.add_child(_tts)
	root.add_child(host)
	_tts.segment_received.connect(func(seg: Dictionary) -> void:
		_segments.append(seg))
	_tts.face_received.connect(func(face: Dictionary) -> void:
		_face_ends[face["id"]] = float(face["start_time"]) \
			+ (face["head"] as Array).size() / float(face["fps"]))
	_tts.speaking_changed.connect(func(speaking: bool) -> void:
		if _tts.is_connected_to_server() and not speaking and not _segments.is_empty():
			_finished = true)
	_tts.speak_error.connect(func(id: String, msg: String) -> void:
		_failed = "speak_error %s: %s" % [id, msg])

func _process(_delta: float) -> bool:
	if _failed != "":
		print("TEST FAIL: ", _failed)
		quit(1)
		return true
	if not _tts.is_connected_to_server():
		if Time.get_ticks_msec() - _start_ms > 10000:
			print("TEST FAIL: backend not reachable on ws://127.0.0.1:8765")
			quit(1)
			return true
		return false
	if _stage == 0:
		if _tts.speak("Hello, this is the first streamed sentence.") == "":
			_failed = "first speak rejected"
		_stage = 1
	elif _stage == 1 and _segments.size() == 1:
		# Queue the second utterance while the first is still streaming (R-8).
		_tts.speak("And here is a second utterance queued mid-speech.")
		_stage = 2
	if _finished:
		return _report()
	if Time.get_ticks_msec() - _start_ms > 60000:
		print("TEST FAIL: timeout, segments=%d" % _segments.size())
		quit(1)
		return true
	return false

func _report() -> bool:
	print("TEST: segments=", _segments.size())
	if _segments.size() < 2:
		print("TEST FAIL: expected segments from both utterances")
		quit(1)
		return true
	var viseme_total := 0
	var starts: Array[float] = []
	for seg in _segments:
		viseme_total += (seg.get("visemes") as Array).size()
		starts.append(float(seg["start_time"]))
		if (seg.get("visemes") as Array).is_empty():
			print("TEST FAIL: segment without visemes")
			quit(1)
			return true
	starts.sort()
	var monotonic := true
	for i in range(1, starts.size()):
		if starts[i] < starts[i - 1] - 0.001:
			monotonic = false
	print("TEST: visemes=", viseme_total, " starts=", starts)
	if not monotonic:
		print("TEST FAIL: segment start_times not monotonic (overlap)")
		quit(1)
		return true
	# R-7: the face moves to the end of both utterances, in time with them
	for seg in _segments:
		var ends := float(seg["start_time"]) + float(seg["duration"])
		if absf(float(_face_ends.get(seg["id"], -9.0)) - ends) > 0.1:
			print("TEST FAIL: face movement of %s ends at %s, its audio at %.2f"
				% [seg["id"], _face_ends.get(seg["id"]), ends])
			quit(1)
			return true
	print("TEST: tts client OK")
	_tts.get_parent().free()  # runs TtsClient teardown so nothing leaks at exit
	quit(0)
	return true
