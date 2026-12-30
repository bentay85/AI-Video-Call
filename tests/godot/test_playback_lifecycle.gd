extends SceneTree
# Headless test for the TtsClient playback lifecycle:
# drives the frame handlers directly - no backend needed. Verifies that
# voice-turn ids are registered by their segment headers (so the stream is
# not declared finished between sentences), that voice_played reporting
# happens for both "end during playback" and "end after playback" orders,
# that stop_and_clear silences it, and that an underrun is reported when the
# buffer is empty, not when it is merely low (R-9), and that such a gap does
# not cut off the end of the reply (R-4).
# Run: Godot --headless --path . --script res://tests/godot/test_playback_lifecycle.gd

const TtsClientScript := preload("res://scripts/tts_client.gd")

var _tts: Node
var _player: AudioStreamPlayer
var _failures := 0
var _stage := 0
var _start_ms := 0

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
		_seg_starts.append(float(seg["start_time"])))

var _seg_starts: Array[float] = []

func _seg(id: String, segment: int) -> String:
	return JSON.stringify({"type": "segment", "id": id, "segment": segment,
		"sample_rate": 24000, "duration": 0.25, "visemes": []})

func _process(_delta: float) -> bool:
	match _stage:
		0:
			# Stay offline: a backend that another test runs on the same port
			# would connect and disconnect in the middle of this one. Not
			# earlier: the client connects in _ready().
			_tts._want_connection = false
			_tts._ws = WebSocketPeer.new()
			# D.2a: a late "end" (no segment ever registered this id,
			# nothing playing) must still flush its played-pending entry.
			_tts._on_text_frame(JSON.stringify(
				{"type": "end", "id": "voice-9", "segments": 1}))
			_expect_eq(_tts._played_pending.is_empty(), true,
				"late end flushes voice_played immediately")
			# D.2b: full segment -> pcm -> end lifecycle.
			_tts._on_text_frame(_seg("voice-1", 0))
			_expect_eq(_tts._active_ids.has("voice-1"), true,
				"voice id registered by segment header")
			var bytes := PackedByteArray()
			bytes.resize(24000 * 2 / 4)  # 0.25 s of 24 kHz PCM16
			_tts._on_pcm_frame(bytes)
			_expect_eq(_tts.is_speaking(), true, "pcm starts speaking state")
			_tts._on_text_frame(_seg("voice-1", 1))
			_tts._on_pcm_frame(bytes)
			_tts._on_text_frame(JSON.stringify(
				{"type": "end", "id": "voice-1", "segments": 2,
					"audio_seconds": 0.5}))
			_expect_eq(_tts._played_pending.has("voice-1"), true,
				"end during playback defers the played report")
			_stage = 1
		1:
			# Wait for playback of 0.5 s to finish: _check_stream_finished
			# must report the voice turn and leave nothing pending.
			if _tts.is_speaking():
				if Time.get_ticks_msec() - _start_ms > 10000:
					_fail("timeout waiting for playback to finish "
						+ "(pushed=%d stream_pos=%.2f active=%s pending=%s)"
						% [_tts._frames_pushed, _tts.get_stream_position(),
							str(_tts._active_ids), str(_tts._played_pending)])
					return _done()
				return false
			_expect_eq(_tts._played_pending.is_empty(), true,
				"played report flushed when stream finished")
			# The stream was never early-reset between sentences, so the
			# second segment's start stayed on the same continuous stream.
			_expect_eq(_seg_starts.size(), 2, "both segment headers seen")
			if _seg_starts.size() == 2:
				_expect_eq(_seg_starts[1] >= 0.25, true,
					"segment 2 start_time continues the stream (no reset)")
			_tts._enqueue_frames(PackedVector2Array([Vector2.ONE, Vector2.ONE]))
			_expect_eq(_tts.is_speaking(), true, "new audio starts playback")
			_tts.stop_and_clear()
			_expect_eq(_tts.is_speaking(), false, "stop_and_clear silences it")
			_test_link_lost()
			_stage = 2
		2:
			# The received audio plays out, then speaking ends by itself.
			if _tts.is_speaking():
				if Time.get_ticks_msec() - _start_ms > 10000:
					_fail("still speaking after the link dropped")
					return _done()
				return false
			_expect_eq(_player.is_playing(), false, "stream stopped")
			# a short sentence, with more to come
			_tts._on_text_frame(_seg("voice-3", 0))
			var bytes := PackedByteArray()
			bytes.resize(24000 * 2 / 2)   # 0.5 s
			_tts._on_pcm_frame(bytes)
			_tts._pump_push_queue()
			_tts._check_underrun()
			_expect_eq(_tts._underrun_start_ms, -1,
				"half a second of sound left is no underrun")
			_start_ms = Time.get_ticks_msec()
			_stage = 3
		3:
			var waited := Time.get_ticks_msec() - _start_ms
			if _tts._underrun_start_ms < 0:
				if waited > 10000:
					_fail("a silent gap in a reply is not reported")
					return _done()
				return false
			if waited < 300:
				_fail("underrun reported after %d ms of 500 ms" % waited)
				return _done()
			if Time.get_ticks_msec() - _tts._underrun_start_ms < 500:
				return false   # a gap of half a second
			_tts._on_text_frame(_seg("voice-3", 1))
			var more := PackedByteArray()
			more.resize(24000 * 2 / 4)
			_tts._on_pcm_frame(more)
			_expect_eq(_tts._underrun_start_ms, -1, "more sound ends it")
			_tts._pump_push_queue()
			# The wait is not part of the stream (R-4): the lips stay with the
			# sound, and the end is not cut off. (Headless, the clock moves in
			# steps of 93 ms.)
			var at: float = _tts.get_stream_position()
			_expect_eq(at > 0.3 and at < 0.62, true,
				"after a gap the sound goes on where it stopped (%.2f s)" % at)
			_tts._on_text_frame(JSON.stringify(
				{"type": "end", "id": "voice-3", "segments": 2}))
			_start_ms = Time.get_ticks_msec()
			_stage = 4
		4:
			var played := Time.get_ticks_msec() - _start_ms
			if _tts.is_speaking() and played < 10000:
				return false
			_expect_eq(played >= 130 and played < 2000, true,
				"the last 250 ms are played after a gap (%d ms)" % played)
			return _done()
	return false

## The backend dies mid-reply: no "end" frame will ever arrive.
func _test_link_lost() -> void:
	var lost := [0]
	_tts.server_disconnected.connect(func() -> void: lost[0] += 1)
	_tts._on_text_frame(_seg("voice-2", 0))
	var bytes := PackedByteArray()
	bytes.resize(24000 * 2 / 4)
	_tts._on_pcm_frame(bytes)
	# The face movement (R-7) sits where its utterance starts on the stream.
	var faces: Array = []
	_tts.face_received.connect(func(f: Dictionary) -> void: faces.append(f))
	_tts._utterance_starts["voice-2"] = 1.5
	for id: String in ["voice-2", "voice-1"]:   # voice-1 is over
		_tts._on_text_frame(JSON.stringify({"type": "face", "id": id,
			"start": 0.02, "fps": 25, "names": [], "weights": [], "head": []}))
	_expect_eq(faces.size(), 1, "movement of dropped audio is dropped too")
	_expect_eq(is_equal_approx(faces[0]["start_time"], 1.52), true,
		"movement starts with its audio")
	_tts._on_link_lost()
	_expect_eq(lost[0], 1, "link loss is announced")
	_expect_eq(_tts._active_ids.is_empty(), true, "no utterance left open")
	_expect_eq(_player.is_playing(), true, "received audio keeps playing")
	# A reconnect must not bring back a vision source switched off since
	# the conversation was started.
	_tts._voice_opts = {"vision": {"source": "desktop"}}
	_tts.set_vision({"source": "off"})
	_expect_eq(_tts._voice_start_cmd()["vision"]["source"], "off",
		"voice_start carries the current vision source")


func _expect_eq(got: Variant, want: Variant, what: String) -> void:
	if got != want:
		_fail("%s (got %s, want %s)" % [what, got, want])

func _fail(msg: String) -> void:
	_failures += 1
	print("TEST FAIL: ", msg)

func _done() -> bool:
	print("TEST: playback lifecycle %s" % ("OK" if _failures == 0 else "FAIL (%d)" % _failures))
	_tts.get_parent().free()
	quit(0 if _failures == 0 else 1)
	return true
