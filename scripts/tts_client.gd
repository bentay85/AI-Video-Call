class_name TtsClient
extends Node
## Streams speech from the Kokoro TTS backend (R-4, R-8).
##
## Connects to the backend WebSocket, sends `speak` commands, and feeds each
## received PCM16 chunk into an AudioStreamGenerator as soon as it arrives,
## so playback starts while the rest of the sentence is still synthesizing.
## Segments from queued utterances are pushed back-to-back on one continuous
## generator stream, so clips play without gaps.
##
## For lipsync (R-6), each segment emits `segment_received` with its viseme
## timeline plus `start_time`: the segment's start, in seconds on the
## generator's own timeline (`get_stream_position()`).
##
## Wire protocol (see backend/src/server.py): JSON control frames +
## binary PCM16 mono frames, one binary frame per segment.

signal segment_received(segment: Dictionary)  # header + "start_time" (stream sec)
signal face_received(face: Dictionary)  # the message + "start_time" (stream sec)
signal speaking_changed(speaking: bool)
signal stream_reset             # positions start at 0 again: old segments are void
signal speak_error(utterance_id: String, message: String)
signal server_connected          # new connection established (fetch voices)
signal server_disconnected       # the link was up and just dropped
signal voice_list_received(voices: PackedStringArray)
signal models_state_changed(state: String, message: String)  # loading/ready/failed
signal places_received(places: Dictionary)  # where the models run (R-24)
signal mic_list_received(mics: Array)  # [{index, name, default}, ...] (R-12)
signal camera_list_received(cameras: Array)  # [{index, name}, ...] (R-28)
signal window_list_received(windows: Array)  # [{id, name, app, minimised}, ...] (R-27)
# Voice conversation events (R-12, pushed by the backend's voice session):
signal voice_state_changed(state: String)     # idle/listening/thinking/speaking
signal mic_state_changed(mic_on: bool)        # microphone open/closed (R-18)
signal voice_level(level: float)              # mic level meter, throttled
signal voice_image_used()                     # the dropped image was answered
signal models_checked(speech: String, llm: String)   # "" = fine (R-38)
signal tools_received(servers: Array)        # their states (R-36)
signal voice_tool(call: Dictionary)          # the avatar uses a tool
signal voice_asleep(asleep: bool)            # waits for the avatar's name (R-35)
signal voice_user_pending()                   # mic turn began; transcript comes later
signal voice_user_said(turn: int, text: String)      # the heard transcript
signal voice_reply_part(turn: int, text: String)     # one reply sentence, live
signal voice_assistant_said(turn: int, text: String)  # assistant reply (full)
signal voice_sources(sources: Array)          # pages behind the reply (R-42)
signal voice_interrupted(turn: int)           # barge-in took effect
signal voice_failed(message: String)          # backend could not run the turn
signal voice_warning(message: String)         # non-fatal (e.g. no picture)
# Live pictures of the user's camera (R-21): the backend streams them as JPEG.
signal preview_frame(source: String, texture: ImageTexture)

const Log := preload("res://scripts/log.gd")

## The tests set TALKAVATAR_BACKEND, so that they do not talk to the backend of
## an app that is running.
const URL: String = "ws://127.0.0.1:8765"
const RECONNECT_DELAY: float = 2.0

@export var voice: String = "am_adam"
@export var speed: float = 1.0
@export var player_path: NodePath = NodePath("../VoicePlayer")

var _ws := WebSocketPeer.new()
var _want_connection: bool = false
var _next_retry_ms: int = 0
var _player: AudioStreamPlayer
var _playback: AudioStreamGeneratorPlayback
var _frames_pushed: int = 0        # samples since play() began this stream
var _frames_received: int = 0      # queued + pushed samples (stream index)
var _first_pcm_ms: int = -1        # for startup-latency logging (R-9)
var _push_queue: Array[PackedVector2Array] = []
var _push_offset: int = 0
var _active_ids: Dictionary = {}   # utterance id -> true until its "end"
var _speaking: bool = false
var _counter: int = 0
var _was_connected: bool = false
# Latency tracing: the "segment" header JSON that precedes
# each binary PCM frame, consumed by _on_pcm_frame.
var _pending_hdr: Dictionary = {}
var _utterance_starts: Dictionary = {}   # id -> where its audio starts (stream sec)
# Voice conversation state (R-12; the mic gate is separate since R-18).
var _mic_wanted: bool = false       # not muted by the user
var _mic_active: bool = false       # backend reports the microphone open
var _mic_hears: bool = false        # and that sound comes from it
var _next_prepare_ms := 0
var _conversation_ready := false    # backend session alive (voice_start sent)
var _voice_opts: Dictionary = {}    # resent with voice_start on (re)connect
var _load_wanted := false
var _tools := {}   # tool servers and web search (R-36), as last set
var _stt := {}   # how Cohere runs, as last set
var _played_pending: Dictionary = {}  # voice ids whose audio is not fully played
# Vision attachment (R-18): the dropped image (base64) waiting to reach the
# backend, and the vision settings last sent.
var _attach_b64: String = ""
var _vision: Dictionary = {}
# Live preview (R-21): what the panel asked for, and counters for the log.
const PREVIEW_FPS := 30
const PREPARE_EVERY_MS := 600   # the GPU dozes off after about a second
var _preview_wanted: bool = false
var _preview_fps: int = PREVIEW_FPS
var _preview_frames: int = 0
var _preview_bad: int = 0
var _preview_stale: int = 0   # frames dropped because the panel is off

func _exit_tree() -> void:
	# Deterministic teardown: stops the generator stream and closes the
	# socket so runs don't leak objects or leave the backend hanging.
	_want_connection = false
	if _player != null and _player.is_playing():
		_player.stop()
	_ws.close()

func _ready() -> void:
	_player = get_node_or_null(player_path) as AudioStreamPlayer
	if _player == null:
		push_error("TtsClient: AudioStreamPlayer not found at %s" % player_path)
		return
	if not (_player.stream is AudioStreamGenerator):
		push_error("TtsClient: VoicePlayer needs an AudioStreamGenerator stream")
		return
	_connect()

func _connect() -> void:
	_want_connection = true
	# Audio frames are up to ~half a buffer each; the default 64 KB inbound
	# buffer would close the socket on them (matches backend max_size 2**22).
	_ws.inbound_buffer_size = 4 * 1024 * 1024
	_ws.outbound_buffer_size = 4 * 1024 * 1024
	var url := OS.get_environment("TALKAVATAR_BACKEND")
	if url.is_empty():
		url = URL
	var err := _ws.connect_to_url(url)
	if err != OK:
		push_error("TtsClient: connect_to_url failed (%s), retrying" % error_string(err))
		_next_retry_ms = Time.get_ticks_msec() + int(RECONNECT_DELAY * 1000.0)
	Log.log("TtsClient: connecting to %s" % url)

## Queue speech. Safe to call while the avatar is already talking (R-8).
func speak(text: String) -> String:
	text = text.strip_edges()
	if text.is_empty():
		return ""
	_counter += 1
	var id := "u%d" % _counter
	var cmd := {
		"type": "speak", "id": id, "text": text,
		"voice": voice, "speed": speed,
	}
	if not is_connected_to_server():
		push_warning("TtsClient: not connected; dropping speak(%s)" % id)
		speak_error.emit(id, "not connected")
		return id
	var err := _ws.send_text(JSON.stringify(cmd))
	if err != OK:
		push_error("TtsClient: send_text failed: %s" % error_string(err))
		speak_error.emit(id, "send failed")
		return id
	_active_ids[id] = true
	if _first_pcm_ms < 0 and (_player == null or not _player.is_playing()):
		_first_pcm_ms = Time.get_ticks_msec()  # measure speak -> playback start
	Log.log("TtsClient: speak id=%s chars=%d" % [id, text.length()])
	return id

## Current position on the generator stream in seconds (sample-accurate
## against segment start_times pushed by this client). The generator's own
## clock also runs while it has nothing to play: that time is not counted, and
## the position waits at the end of the sound received so far.
func get_stream_position() -> float:
	if _playback == null:
		return 0.0
	return minf(_playback.get_playback_position() - _silent_s \
		+ AudioServer.get_time_since_last_mix() \
		- AudioServer.get_output_latency(),
		float(_frames_received) / float(_sample_rate()))

func is_speaking() -> bool:
	return _speaking

## Stop playback and drop everything queued (end of the call / barge-in):
## in-flight utterances are forgotten so _check_stream_finished cannot
## resurrect the speaking state.
func stop_and_clear() -> void:
	if _active_ids.is_empty() and _push_queue.is_empty() and not _speaking:
		return
	Log.log("TtsClient: stop_and_clear, dropping %d in-flight utterance(s)"
		% _active_ids.size())
	_active_ids.clear()
	# Dropped audio was never played: do not report it to the backend.
	_played_pending.clear()
	_reset_stream()
	_set_speaking(false)

func is_connected_to_server() -> bool:
	return _ws.get_ready_state() == WebSocketPeer.STATE_OPEN


## Ask a waiting backend for its models (R-24), now or once there is a link.
## The answer is models_state_changed; asking again is harmless.
func load_models() -> void:
	_load_wanted = true
	if is_connected_to_server():
		_send_load()


## How Cohere runs (R-32): {"device": "gpu" | "cpu"}.
## Also before the models are loaded: they then load that way.
func set_stt(opts: Dictionary) -> void:
	if opts == _stt:
		return
	_stt = opts.duplicate()
	if is_connected_to_server():
		_send_stt()


## The tool servers (R-36), see settings_panel.gd tools_opts().
func set_tools(opts: Dictionary) -> void:
	if opts == _tools:
		return
	_tools = opts.duplicate(true)
	if is_connected_to_server():
		_send_tools()


func _send_tools() -> void:
	var cmd := {"type": "tools"}
	cmd.merge(_tools)
	if _ws.send_text(JSON.stringify(cmd)) != OK:
		push_warning("TtsClient: tool servers send failed")
	else:   # not which: a key can be in a command
		Log.log("TtsClient: %d tool servers sent, web search %s" % [
			_tools["servers"].size(), _tools["search"]])


func _send_stt() -> void:
	var cmd := {"type": "stt"}
	cmd.merge(_stt)
	if _ws.send_text(JSON.stringify(cmd)) != OK:
		push_warning("TtsClient: speech-to-text settings send failed")
	else:
		Log.log("TtsClient: speech-to-text settings sent: %s" % _stt)


## Not after the next connection either: the backend's files are replaced, or
## its models do not load.
func drop_models() -> void:
	_load_wanted = false


func _request(what: String) -> void:
	if _ws.send_text(JSON.stringify({"type": what})) != OK:
		push_warning("TtsClient: %s request send failed" % what)


## Which windows could be shared (R-27)? The answer is window_list_received.
func ask_windows() -> void:
	if not is_connected_to_server():
		return
	if _ws.send_text(JSON.stringify({"type": "windows",
			"skip_pid": OS.get_process_id()})) != OK:
		push_warning("TtsClient: windows request send failed")


## Where do the models run (R-24)? The answer is places_received.
func ask_places(llm_port: int) -> void:
	if not is_connected_to_server() or _ws.send_text(JSON.stringify(
			{"type": "places", "llm_port": llm_port})) != OK:
		push_warning("TtsClient: places request send failed")


## Have the loaded models tried out (R-38): models_checked follows.
func check_models(llm_port: int) -> void:
	if not is_connected_to_server() or _ws.send_text(JSON.stringify(
			{"type": "check", "llm_port": llm_port})) != OK:
		push_warning("TtsClient: check request send failed")


func _send_load() -> void:
	if _ws.send_text(JSON.stringify({"type": "load"})) != OK:
		push_warning("TtsClient: load send failed")
	else:
		Log.log("TtsClient: asked for the models")


## Voice conversation (R-12). The backend keeps one conversation session per
## connection (typed turns always go through the model, R-18); start_voice
## additionally opens the microphone -> VAD -> speech-to-text -> LLM -> Kokoro pipeline,
## which is what the Chat page does unless the user mutes it. opts: voice /
## llm_url / device / system_prompt / sampling / vad / speed (see
## backend/src/server.py).
func start_voice(opts: Dictionary = {}) -> void:
	_mic_wanted = true
	_voice_opts = opts
	if not is_connected_to_server():
		Log.log("TtsClient: mic requested but not connected; will start on connect")
		return
	_send_voice_start()


## The voice_start payload always carries the current mic intent: `mic:
## false` keeps the backend's conversation session alive for typed turns
## without opening the microphone (R-18).
func _voice_start_cmd() -> Dictionary:
	var cmd: Dictionary = {"type": "voice_start"}
	cmd.merge(_voice_opts)
	cmd["mic"] = _mic_wanted
	if not _vision.is_empty():
		# The options were captured at Start; the vision source may have
		# changed since. Re-sending the old one after a reconnect turned a
		# source the user had switched Off back on.
		cmd["vision"] = _vision
	return cmd


func _send_voice_start() -> void:
	var cmd := _voice_start_cmd()
	if _ws.send_text(JSON.stringify(cmd)) != OK:
		push_error("TtsClient: voice_start send failed")
		voice_failed.emit("could not reach the backend")
		return
	_conversation_ready = true
	# The vision key is absent when voice_start opens the session before any
	# vision settings were sent; `null as Dictionary` was an invalid cast that
	# aborted this function mid-log (and with it the reconnect handling that
	# called it), so check the type instead.
	var vision: Variant = cmd.get("vision")
	Log.log("TtsClient: voice_start sent (mic=%s voice=%s llm=%s vision=%s)" % [
		str(cmd["mic"]), str(cmd.get("voice", "")), str(cmd.get("llm_url", "")),
		str((vision as Dictionary).get("source", "off"))
			if vision is Dictionary else "off"])


## Re-push the conversation options (voice / system prompt / sampling / VAD /
## vision) to a LIVE session: a repeated voice_start re-uses the backend's
## session and its `apply_options` takes effect on the spot, so a voice
## picked in the dropdown is heard on the very next utterance instead of
## only after an app restart (user report). With no live session the options
## are simply remembered for the next voice_start.
func update_options(opts: Dictionary) -> void:
	_voice_opts = opts
	if _conversation_ready and is_connected_to_server():
		_send_voice_start()


## Mute: closes the microphone only. The backend's conversation session and
## its history stay alive, so the text box keeps working, and a reply under
## way goes on (R-18). Sent even when the microphone is not reported open: it
## may be opening right now.
func stop_voice() -> void:
	if not _mic_wanted:
		return
	_mic_wanted = false
	if is_connected_to_server():
		if _ws.send_text(JSON.stringify({"type": "voice_stop"})) != OK:
			push_warning("TtsClient: voice_stop send failed")
	_log_voice_transition("microphone closed by user")


## Cancel the in-flight assistant turn (B-9): the backend drops the queued
## utterances, abandons the LLM stream and stops synthesising, then returns
## to its resting state. Sent when the call ends, so a
## superseded turn can never still produce speech.
func cancel_turn() -> void:
	if not is_connected_to_server():
		return
	if _ws.send_text(JSON.stringify({"type": "voice_cancel"})) != OK:
		push_warning("TtsClient: voice_cancel send failed")
	else:
		Log.log("TtsClient: voice_cancel sent")


func _log_voice_transition(text: String) -> void:
	Log.log("TtsClient: voice session %s" % text)


func is_mic_active() -> bool:
	return _mic_active


## Switched on, but it cannot hear the user yet (R-18).
func is_mic_starting() -> bool:
	return _mic_wanted and not _mic_hears and is_connected_to_server()


## True while the user has the microphone switched on (even before the
## backend confirms it, or while waiting for a reconnect).
func wants_mic() -> bool:
	return _mic_wanted


## Whether a typed conversation turn can go to the model right now (R-18):
## the microphone state is irrelevant - only the backend's conversation
## session matters, and it exists once voice_start was accepted (and is
## cleared again when the link drops).
func can_send_turn() -> bool:
	return _conversation_ready


## Offer a dropped image to the conversation: it overwrites the automatic
## desktop/webcam capture for exactly the next turn (R-18). It is sent
## immediately, because the next turn may be a spoken one.
func attach_image(image_b64: String) -> void:
	_attach_b64 = image_b64
	if image_b64.is_empty():
		return
	if not _send_attach():
		Log.log("TtsClient: attachment kept; sent when the link is back")


func _send_attach() -> bool:
	if _attach_b64.is_empty() or not is_connected_to_server():
		return false
	if _ws.send_text(JSON.stringify(
			{"type": "voice_attach", "image": _attach_b64})) != OK:
		push_warning("TtsClient: voice_attach send failed")
		return false
	Log.log("TtsClient: voice_attach sent (%d KB b64)"
		% (_attach_b64.length() / 1024))
	return true


## The turn that used the attachment is being answered: from the next turn on
## the automatic capture resumes (R-18).
func clear_attachment() -> void:
	if not _attach_b64.is_empty():
		Log.log("TtsClient: attachment released (%d KB b64)"
			% (_attach_b64.length() / 1024))
	_attach_b64 = ""


## The user pressed Remove: take the image back from the backend as well, or
## the next turn would still show it to the model.
func detach_image() -> void:
	if not _attach_b64.is_empty() and is_connected_to_server():
		if _ws.send_text(JSON.stringify(
				{"type": "voice_attach", "image": ""})) != OK:
			push_warning("TtsClient: attachment removal send failed")
		else:
			Log.log("TtsClient: attachment removed")
	clear_attachment()


## Push the vision settings (source + the shared monitor) to a running
## conversation; they take effect with the next picture (R-18).
func set_vision(vision: Dictionary) -> void:
	_vision = vision.duplicate(true)
	if not is_connected_to_server():
		return
	if _ws.send_text(JSON.stringify({"type": "vision", "vision": _vision})) != OK:
		push_warning("TtsClient: vision settings send failed")
	else:
		Log.log("TtsClient: vision settings sent (source=%s)"
			% str(_vision.get("source", "off")))


## Live preview (R-21): ask the backend to stream the webcam as JPEG frames for
## the user's tile. Remembered across reconnects like the other conversation state.
func set_preview(on: bool, fps: int = PREVIEW_FPS) -> void:
	if _preview_wanted == on and _preview_fps == fps:
		return
	_preview_wanted = on
	_preview_fps = maxi(1, fps)
	if not is_connected_to_server():
		return
	_send_preview()


func _send_preview() -> bool:
	if not is_connected_to_server():
		return false
	if _ws.send_text(JSON.stringify(
			{"type": "preview", "on": _preview_wanted,
			 "fps": _preview_fps})) != OK:
		push_warning("TtsClient: preview send failed")
		return false
	Log.log("TtsClient: preview %s (fps=%d)"
		% ["on" if _preview_wanted else "off", _preview_fps])
	return true


func wants_preview() -> bool:
	return _preview_wanted


## Decodes one preview frame (base64 JPEG) into a texture for the panel.
## Frames that cannot be decoded are logged and skipped, never fatal: a live
## view that hiccups is better than an error dialog.
func _handle_preview_frame(msg: Dictionary) -> void:
	if not _preview_wanted:
		# The panel already switched the stream off (vision source -> "off"
		# or the link is being dropped): a frame still in flight must not
		# resurrect the picture over the "Vision is off" placeholder.
		_preview_stale += 1
		if _preview_stale == 1:
			Log.log("TtsClient: dropped an in-flight preview frame "
				+ "(preview is off)")
		return
	var raw := Marshalls.base64_to_raw(String(msg.get("image", "")))
	if raw.is_empty():
		push_warning("TtsClient: preview frame without image data")
		return
	var image := Image.new()
	var err := image.load_jpg_from_buffer(raw)
	if err != OK:
		if _preview_bad < 3:
			push_warning("TtsClient: preview decode failed (%s, %d bytes)"
				% [error_string(err), raw.size()])
		_preview_bad += 1
		return
	_preview_bad = 0
	_preview_frames += 1
	if _preview_frames == 1 or _preview_frames % 300 == 0:
		Log.log("TtsClient: preview frame %d (%dx%d, %d KB jpg)"
			% [_preview_frames, image.get_width(), image.get_height(),
				raw.size() / 1024])
	preview_frame.emit(String(msg.get("source", "")),
		ImageTexture.create_from_image(image))


## The user is typing: the backend gets the model ready for the coming turn
## (R-12). Call it on every key press; it sends at most one frame per
## PREPARE_EVERY_MS.
func prepare_turn() -> void:
	var now := Time.get_ticks_msec()
	if not can_send_turn() or now < _next_prepare_ms:
		return
	_next_prepare_ms = now + PREPARE_EVERY_MS
	if _ws.send_text(JSON.stringify({"type": "voice_prepare"})) != OK:
		push_warning("TtsClient: voice_prepare send failed")


## Type a turn to the conversation (skips the microphone/VAD, shares the
## barge-in/turn machinery). image_b64 optionally attaches a base64 image
## file for the model (R-20). Works with the microphone closed (R-18);
## false means the backend cannot be reached right now.
func send_voice_text(text: String, image_b64: String = "") -> bool:
	text = text.strip_edges()
	if (text.is_empty() and image_b64.is_empty()) or not can_send_turn():
		return false
	var cmd := {"type": "voice_text", "text": text}
	if not image_b64.is_empty():
		cmd["image"] = image_b64
	if _ws.send_text(JSON.stringify(cmd)) != OK:
		push_error("TtsClient: voice_text send failed")
		return false
	Log.log("TtsClient: voice_text sent (%d chars, image %d KB b64)"
		% [text.length(), image_b64.length() / 1024])
	return true

func _process(_delta: float) -> void:
	if _player == null:
		return
	_poll_socket()
	var connected := _ws.get_ready_state() == WebSocketPeer.STATE_OPEN
	if connected and not _was_connected:
		_was_connected = true
		# What the pickers offer: voices (R-16), microphones (R-12) and
		# cameras (R-28). On every (re)connection, because devices come and go.
		for what in ["voices", "mics", "cameras"]:
			_request(what)
		# The conversation session is re-opened on every (re)connection -
		# with the microphone only while the user wants it (R-18): typed
		# turns must reach the model even when the mic stays closed.
		_send_voice_start()
		if not _attach_b64.is_empty():
			# A dropped image the backend has not received yet (R-18).
			_send_attach()
		if not _stt.is_empty():
			_send_stt()   # before the models are loaded
		if not _tools.is_empty():
			_send_tools()
		if _load_wanted:
			_send_load()
		if _preview_wanted:
			# The preview panel is still open on this source (R-21).
			_send_preview()
		server_connected.emit()
	elif not connected and _was_connected:
		_was_connected = false
		_on_link_lost()
	_pump_push_queue()
	_check_underrun()
	_check_stream_finished()

## The backend dropped the session with the socket; voice_start is re-sent
## when the link comes back. Audio already received plays to its end, but no
## "end" frame will come for it: waiting for one kept the client "speaking"
## (mouth and lights included) until the next reply.
func _on_link_lost() -> void:
	Log.log("TtsClient: link lost, %d utterance(s) cut off"
		% _active_ids.size())
	_conversation_ready = false
	_mic_active = false
	_mic_hears = false
	_active_ids.clear()
	_played_pending.clear()   # these turns belong to the lost session
	_pending_hdr = {}
	server_disconnected.emit()


func _poll_socket() -> void:
	_ws.poll()
	var state := _ws.get_ready_state()
	match state:
		WebSocketPeer.STATE_CLOSED:
			if _want_connection and Time.get_ticks_msec() >= _next_retry_ms:
				_next_retry_ms = Time.get_ticks_msec() + int(RECONNECT_DELAY * 1000.0)
				_ws = WebSocketPeer.new()
				_connect()
		WebSocketPeer.STATE_OPEN:
			while _ws.get_available_packet_count() > 0:
				var pkt := _ws.get_packet()
				if _ws.was_string_packet():
					_on_text_frame(pkt.get_string_from_utf8())
				else:
					_on_pcm_frame(pkt)

func _on_text_frame(text: String) -> void:
	var parsed: Variant = JSON.parse_string(text)
	if not (parsed is Dictionary):
		push_error("TtsClient: bad control frame: %s" % text.left(120))
		return
	var msg: Dictionary = parsed
	match String(msg.get("type", "")):
		"segment":
			_pending_hdr = msg
			var sid := String(msg.get("id", ""))
			if sid.begins_with("voice-"):
				# Voice turns were never registered here (typed turns are,
				# in speak()), so a momentary PCM gap could end the stream
				# early and a late "end" lost its voice_played report,
				# stalling the backend's barge-in state.
				_active_ids[sid] = true
			var seg := msg.duplicate()
			# All earlier segments' audio has already been queued, so total
			# queued samples so far is this segment's start on the stream.
			seg["start_time"] = float(_frames_received) / float(_sample_rate())
			if int(msg.get("segment", 0)) == 0:
				_utterance_starts[sid] = seg["start_time"]
			Log.log("TtsClient: segment %s/%s dur=%.2fs visemes=%d start=%.2f" % [
				msg.get("id"), msg.get("segment"), msg.get("duration", 0.0),
				(msg.get("visemes") as Array).size(), seg["start_time"]])
			segment_received.emit(seg)
		"face":
			# Comes after its audio (R-7). Unknown: that audio was dropped.
			var start: Variant = _utterance_starts.get(String(msg.get("id", "")))
			if start != null:
				msg["start_time"] = float(start) + float(msg.get("start", 0.0))
				face_received.emit(msg)
		"end":
			var id := String(msg.get("id", ""))
			_active_ids.erase(id)
			if id.begins_with("voice-"):
				# Voice turns must be reported back once actually played, so
				# the backend knows when to resume listening (R-12).
				_played_pending[id] = true
				if not _speaking:
					# "end" arrived after playback already finished (the
					# last PCM frame and "end" are close): flush the report
					# now, _check_stream_finished will not run again.
					_report_played()
			Log.log("TtsClient: end id=%s segments=%s audio_s=%s" % [
				id, msg.get("segments"), msg.get("audio_seconds")])
		"cancel":
			# Barge-in: drop this turn's audio right now (R-12).
			var cid := String(msg.get("id", ""))
			_active_ids.erase(cid)
			_played_pending.erase(cid)
			Log.log("TtsClient: cancel id=%s, clearing playback" % cid)
			stop_and_clear()
		"voice_state":
			var st := String(msg.get("state", ""))
			if st == "idle":
				_played_pending.clear()
			Log.log("TtsClient: voice state=%s" % st)
			voice_state_changed.emit(st)
		"mic_state":
			# R-18: the microphone is a separate gate; the conversation
			# session stays alive while it is closed.
			_mic_active = bool(msg.get("on", false))
			_mic_hears = _mic_active and bool(msg.get("hears", true))
			Log.log("TtsClient: mic open=%s hears=%s" % [_mic_active, _mic_hears])
			mic_state_changed.emit(_mic_active)
		"checked":
			models_checked.emit(str(msg.get("speech", "")),
				str(msg.get("llm", "")))
		"tools":
			var list: Variant = msg.get("servers")
			tools_received.emit(list if list is Array else [])
		"voice_tool":
			voice_tool.emit(msg)
		"voice_asleep":
			Log.log("TtsClient: asleep=%s" % msg.get("asleep"))
			voice_asleep.emit(bool(msg.get("asleep", false)))
		"voice_level":
			voice_level.emit(float(msg.get("level", 0.0)))
		"voice_user_pending":
			voice_user_pending.emit()
		"voice_user":
			voice_user_said.emit(int(msg.get("turn", 0)),
				String(msg.get("text", "")))
		"voice_reply_part":
			voice_reply_part.emit(int(msg.get("turn", 0)),
				String(msg.get("text", "")))
		"voice_reply":
			voice_assistant_said.emit(int(msg.get("turn", 0)),
				String(msg.get("text", "")))
		"voice_sources":
			var pages: Variant = msg.get("sources")
			voice_sources.emit(pages if pages is Array else [])
		"voice_interrupted":
			Log.log("TtsClient: voice turn %d interrupted" % int(msg.get("turn", 0)))
			voice_interrupted.emit(int(msg.get("turn", 0)))
		"voice_error":
			push_error("TtsClient: voice error: %s" % msg.get("message"))
			voice_failed.emit(String(msg.get("message", "")))
		"voice_attached":
			# The backend accepted the dropped image; it replaces the
			# automatic capture for one turn (R-18).
			Log.log("TtsClient: backend accepted the attached image %s"
				% str(msg.get("image", [])))
		"voice_image_used":
			clear_attachment()
			voice_image_used.emit()
		"voice_captured":
			# Diagnostics for "did it really see my screen?" (R-18).
			Log.log("TtsClient: turn %s picture: %s %s" % [
				msg.get("turn"), msg.get("source"), msg.get("image", [])])
		"preview":
			# Live view of what the assistant sees (R-21).
			_handle_preview_frame(msg)
		"voice_warning":
			Log.log("TtsClient: voice warning: %s" % msg.get("message"))
			voice_warning.emit(String(msg.get("message", "")))
		"error":
			var eid := String(msg.get("id", ""))
			_active_ids.erase(eid)
			push_error("TtsClient: backend error id=%s: %s" % [eid, msg.get("message")])
			speak_error.emit(eid, String(msg.get("message", "")))
		"models":
			var state := String(msg.get("state", ""))
			var why := String(msg.get("message", ""))
			Log.log("TtsClient: speech models %s %s" % [state, why])
			if state == "failed":
				drop_models()
			elif state == "ready" and is_connected_to_server():
				_request("voices")   # their file may be new
			models_state_changed.emit(state, why)
		"places":
			msg.erase("type")
			places_received.emit(msg)
		"pong":
			pass
		"voices":
			var names := PackedStringArray()
			for v in msg.get("list", []):
				names.append(String(v))
			Log.log("TtsClient: voice catalog: %d voices" % names.size())
			voice_list_received.emit(names)
		"mics":
			var list: Array = msg.get("list", [])
			Log.log("TtsClient: mic catalog: %d devices" % list.size())
			mic_list_received.emit(list)
		"cameras":
			var cameras: Array = msg.get("list", [])
			Log.log("TtsClient: camera catalog: %d devices" % cameras.size())
			camera_list_received.emit(cameras)
		"windows":   # asked for every two seconds: not logged
			window_list_received.emit(msg.get("list", []))
		_:
			push_warning("TtsClient: unknown frame type %s" % msg.get("type"))

func _on_pcm_frame(bytes: PackedByteArray) -> void:
	# Wall-clock rx time first; the PCM frame belongs to the "segment"
	# header received just before it.
	var rx_ms := int(Time.get_unix_time_from_system() * 1000.0)
	var hdr := _pending_hdr
	_pending_hdr = {}
	var was_playing := _player != null and _player.is_playing()
	if _first_pcm_ms < 0:
		_first_pcm_ms = Time.get_ticks_msec()
	_enqueue_frames(pcm16_to_frames(bytes))
	var play_ms := int(Time.get_unix_time_from_system() * 1000.0)
	var id := String(hdr.get("id", ""))
	if id.begins_with("voice-") and int(hdr.get("segment", -1)) == 0 \
			and is_connected_to_server():
		# First PCM of a voice turn: report rx/play wall times so the
		# backend can log the turn's full latency trace.
		var out_lat := (AudioServer.get_output_latency()
			+ AudioServer.get_time_to_next_mix()) * 1000.0
		if _ws.send_text(JSON.stringify({
				"type": "voice_timing", "id": id,
				"pcm_rx_ms": rx_ms,
				"play_ms": 0 if was_playing else play_ms,
				"output_latency_ms": out_lat,
			})) != OK:
			push_warning("TtsClient: voice_timing send failed for %s" % id)
		Log.log("TIMING godot id=%s pcm_rx=%d play=%d (convert+enqueue %d ms) out_latency=%.0f ms" % [
			id, rx_ms, play_ms, play_ms - rx_ms, out_lat])

## Append frames to the generator stream, starting playback when the stream
## is idle (the whole point of R-4: play while later chunks still arrive).
func _enqueue_frames(frames: PackedVector2Array) -> void:
	if _underrun_start_ms >= 0:
		# Starvation ended: report how long the generator was actually empty.
		Log.log("TtsClient: underrun id=%s gap=%d ms" % [
			_underrun_id, Time.get_ticks_msec() - _underrun_start_ms])
		_underrun_start_ms = -1
		_underrun_id = ""
	_frames_received += frames.size()
	_push_queue.append(frames)
	if _player != null and not _player.is_playing():
		var start_delay_ms := Time.get_ticks_msec() - _first_pcm_ms
		_player.play()
		_playback = _player.get_stream_playback() as AudioStreamGeneratorPlayback
		_buffer_frames = _playback.get_frames_available()
		_frames_pushed = 0
		_push_offset = 0
		_set_speaking(true)
		Log.log("TtsClient: playback started %d ms after first PCM chunk" % start_delay_ms)
	Log.log("TtsClient: queued %d frames (%.2fs), pending_chunks=%d" % [
		frames.size(), frames.size() / float(_sample_rate()), _push_queue.size()])

## Convert little-endian PCM16 mono bytes to stereo Vector2 frames
## (mono duplicated, as AudioStreamGeneratorPlayback.push_buffer expects).
static func pcm16_to_frames(bytes: PackedByteArray) -> PackedVector2Array:
	var n := bytes.size() / 2
	var out := PackedVector2Array()
	out.resize(n)
	for i in n:
		var v: int = bytes[i * 2] | (bytes[i * 2 + 1] << 8)
		if v >= 32768:
			v -= 65536
		var s: float = v / 32768.0
		out[i] = Vector2(s, s)
	return out

func _pump_push_queue() -> void:
	if _playback == null or _push_queue.is_empty():
		return
	var space := _playback.get_frames_available()
	if space >= _buffer_frames:
		# It ran empty: what its clock is ahead of the sound was silence.
		_silent_s = maxf(_silent_s, _playback.get_playback_position()
			- float(_frames_pushed) / float(_sample_rate()))
	while space > 0 and not _push_queue.is_empty():
		var chunk: PackedVector2Array = _push_queue[0]
		var take: int = mini(chunk.size() - _push_offset, space)
		if take <= 0:
			_push_queue.remove_at(0)
			_push_offset = 0
			continue
		var part := chunk.slice(_push_offset, _push_offset + take)
		if not _playback.push_buffer(part):
			break  # buffer full; resume next frame
		_frames_pushed += take
		_push_offset += take
		space -= take
		if _push_offset >= chunk.size():
			_push_queue.remove_at(0)
			_push_offset = 0

func _check_stream_finished() -> void:
	if not _speaking:
		return
	if not _active_ids.is_empty() or not _push_queue.is_empty():
		return
	var played: float = float(_frames_pushed) / float(_sample_rate())
	if get_stream_position() >= played - 0.02:
		_report_played()
		_reset_stream()
		_set_speaking(false)

## Tell the backend which voice turns just finished playing (R-12): that is
## what moves its session back to "listening".
func _report_played() -> void:
	if _played_pending.is_empty():
		return
	var connected := is_connected_to_server()
	for id in _played_pending.keys():
		if not connected:
			push_warning("TtsClient: link down; cannot report voice_played %s" % id)
		elif _ws.send_text(JSON.stringify(
				{"type": "voice_played", "id": id})) != OK:
			push_warning("TtsClient: voice_played send failed for %s" % id)
		else:
			Log.log("TtsClient: voice_played %s" % id)
	_played_pending.clear()

## Detect a starved generator: still speaking, more audio expected, but
## nothing left to push and the buffer is empty (a short sentence never fills
## it, so "low" would mean nothing) -
## this is the "avatar went silent mid-sentence" symptom, normally caused
## by a synthesis stall (RTF > 1) the TIMING lines then explain. The gap
## is measured until the next PCM chunk arrives (_enqueue_frames clears
## it), so the log says how long the avatar was actually starved.
var _underrun_id := ""
var _underrun_start_ms := -1
var _silent_s := 0.0   # how long this stream has had nothing to play
var _buffer_frames := 0   # room in the empty buffer (more than was asked for)

func _check_underrun() -> void:
	if not _speaking or _playback == null or _underrun_start_ms >= 0:
		return
	if not _push_queue.is_empty() or _active_ids.is_empty():
		return
	var left := _buffer_frames - _playback.get_frames_available()
	if left <= _sample_rate() / 100:   # 10 ms
		var ids := _active_ids.keys()
		_underrun_id = String(ids[ids.size() - 1]) if not ids.is_empty() else "?"
		_underrun_start_ms = Time.get_ticks_msec()
		push_warning(("TtsClient: underrun id=%s (generator drained, "
			+ "%d utterance(s) still streaming)") % [_underrun_id, ids.size()])

func _reset_stream() -> void:
	if _player != null and _player.is_playing():
		_player.stop()
	_playback = null
	_push_queue.clear()
	_push_offset = 0
	_frames_pushed = 0
	_frames_received = 0
	_silent_s = 0.0
	_underrun_start_ms = -1
	_underrun_id = ""
	_utterance_starts.clear()
	stream_reset.emit()

func _set_speaking(value: bool) -> void:
	if value != _speaking:
		_speaking = value
		if not value:
			_first_pcm_ms = -1  # next utterance measures its own latency
		Log.log("TtsClient: speaking=%s" % value)
		speaking_changed.emit(value)

func _sample_rate() -> int:
	return (_player.stream as AudioStreamGenerator).mix_rate
