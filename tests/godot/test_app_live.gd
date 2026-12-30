extends SceneTree
# Live test of the whole app: the Setup page starts the real
# llama-server and backend, Start Video Call opens the Chat page with the
# same processes, a typed question is answered, spoken and lipsynced, a
# dropped image is seen by the model, sharing gives the backend the monitor, the
# avatar chosen on Setup is in the call, End call stops a running reply, and
# closing the app frees both ports (R-4,
# R-6, R-15, R-16, R-18, R-20, R-21, R-23, R-24). Needs ports 8765 and 8080
# free, a GPU and the models; tests/run_tests.ps1 skips it otherwise. Nothing is played aloud
# (headless) and the microphone is never opened.
# Run: Godot --headless --path . --script res://tests/godot/test_app_live.gd

const CallOptions := preload("res://scripts/ui/call_options.gd")
const RED_PNG := "user://test_app_live_red.png"
const SETTINGS := "user://test_app_live_settings.json"
const STEP_TIMEOUT_MS := 40_000
const TOTAL_TIMEOUT_MS := 270_000

var _main: Node
var _tts: Node
var _sup: Node
var _pids := {}
var _failures := 0
var _speech := 0          # replies whose playback finished
var _mouth := 0.0         # widest mouth shape seen during this step

func _initialize() -> void:
	OS.set_environment("TALKAVATAR_SETTINGS", SETTINGS)
	_run()

func _process(_delta: float) -> bool:
	if _main != null:
		for v in _main.get_node("Visemes")._weights.values():
			_mouth = maxf(_mouth, v)
	if Time.get_ticks_msec() > TOTAL_TIMEOUT_MS:   # e.g. after a script error
		print("TEST FAIL (the test did not end in time)")
		quit(1)
		return true
	return false

func _run() -> void:
	_clean()
	if not await _test_setup_page():
		var services := root.get_node_or_null("Services")
		if services != null:
			services.free()   # stops what it started
		quit(1)
		return
	_tts = _main.get_node("Tts")
	_tts.speaking_changed.connect(func(on: bool) -> void:
		if not on:
			_speech += 1)
	var t0 := Time.get_ticks_msec()
	var up := await _until(_ready_to_talk, "the conversation is ready", 5_000)
	print("TEST: Chat page ready after %.1f s" % ((Time.get_ticks_msec() - t0) / 1000.0))
	_expect(_sup._owned == _pids, "the models were not loaded again")
	if up:
		await _test_typed_turn()
		await _test_dropped_image()
		await _test_sharing()
		await _test_new_prompt()
		await _test_end_call()
	_main.queue_free()
	_main = null
	_sup.queue_free()
	await _until(_ports_free, "closing the app frees both ports", 10_000)
	for f in ["backend", "llama-server"]:
		_expect(not FileAccess.file_exists("res://logs/run/%s.pid" % f),
			"%s pid file is gone" % f)
	_clean()
	print("TEST: app live %s" % ("OK" if _failures == 0
		else "FAIL (%d)" % _failures))
	quit(0 if _failures == 0 else 1)

func _test_setup_page() -> bool:
	CallOptions.camera_on = false   # not the camera of whoever runs this
	var page: Control = load("res://scenes/setup.tscn").instantiate()
	root.add_child(page)
	await process_frame   # _ready
	await process_frame
	_expect(page._loading and page._start_btn.disabled,
		"everything is here, so it loads by itself: %s" % page._summary.text)
	var t0 := Time.get_ticks_msec()
	await _until(func() -> bool:
		return page._call._audio._mic_picker.item_count > 1,
		"this PC's microphones are listed meanwhile", 15_000)
	print("TEST: after %.1f s" % ((Time.get_ticks_msec() - t0) / 1000.0))
	await _until(_lists_are_in.bind(page), "so are the voices and the cameras",
		5_000)
	_expect(page._loading, "long before the models are in")
	page._avatar.select_avatar(1)
	page._call._settings.set_avatar_name("Matilda")
	page._call._settings.set_user_name("Oliver")
	var up := await _until(func() -> bool: return not page._loading,
		"loading ends", 190_000)
	print("TEST: loaded in %.1f s: %s" % [
		(Time.get_ticks_msec() - t0) / 1000.0, page._summary.text])
	_expect(not page._start_btn.disabled, "Start Video Call lights up")
	# R-24: really on the graphics card, as measured, not as asked for
	await _until(func() -> bool: return page._places.has("qwen"),
		"the page knows where the models run", 10_000)
	for id in ["qwen", "mmproj", "kokoro", "stt", "vad"]:
		_expect(page._rows[id].state.text == "Graphics card",
			"%s: %s" % [id, page._rows[id].state.text])
	_expect(page._misplaced.is_empty(), "as intended: %s" % page._summary.text)
	if not up or page._start_btn.disabled:
		return false
	_sup = root.get_node("Services")
	_pids = _sup._owned.duplicate()
	_expect(_pids.size() == 2, "both services run")
	# as a web page in the user's browser would try it
	for path in ["/props", "/slots"]:
		_expect(_sup.http_status(8080, path) == 401,
			"llama-server refuses %s without the key" % path)
	_expect(_sup.http_status(8080, "/") != 200, "and has no page of its own")
	page._start_btn.pressed.emit()
	if not await _until(_chat_is_open, "the Chat page opens"):
		return false
	_main = current_scene
	_expect(_main.get_node("Avatar").scene_file_path.contains("woman_v2")
		and _main._tts.voice == "af_heart", "with the avatar chosen there")
	page.free()
	return true

func _lists_are_in(page: Control) -> bool:
	return page._avatar._voices.catalog.size() > 50 \
		and not page._call._cameras._picker.text.contains("Looking")

func _chat_is_open() -> bool:
	return current_scene != null and current_scene.name == "Chat"

func _setup_is_open() -> bool:
	return current_scene != null and current_scene.name == "Setup"

func _test_typed_turn() -> void:
	await _ask("What is the capital city of France?")
	_expect(_text().contains("You: What is the capital city of France?"),
		"the typed question is in the transcript")
	_expect(_last_reply().to_lower().contains("paris"),
		"the answer is in the transcript: %s" % _last_reply())
	_expect(_mouth > 0.9, "the mouth moved with the reply (%.2f)" % _mouth)

func _test_dropped_image() -> void:
	var img := Image.create(320, 240, false, Image.FORMAT_RGB8)
	img.fill(Color.RED)
	img.save_png(RED_PNG)
	_main._attachment.on_files_dropped(PackedStringArray(
		[ProjectSettings.globalize_path(RED_PNG)]))
	await _ask("Which single color fills this picture?")
	_expect(_last_reply().to_lower().contains("red"),
		"the model saw the dropped image: %s" % _last_reply())
	_expect(not _main._attachment.has_image(), "the image is used up")
	_expect(not _text().contains("[Picture"), "the transcript has only the words")

func _test_sharing() -> void:
	var share: Button = _main.get_node("UI/Root/BarBg/Bar/Share/Button")
	share.pressed.emit()
	_expect(_tts._vision["source"] == "desktop" and _tts._vision.has("height"),
		"sharing names the monitor: %s" % _tts._vision)
	await _ask("What is three plus four? Answer with the number word.")
	_expect(_last_reply().to_lower().contains("seven")
		or _last_reply().contains("7"),
		"the conversation goes on meanwhile: %s" % _last_reply())
	share.pressed.emit()
	_expect(_tts._vision["source"] == "off", "until it is stopped")

## R-12: the avatar knows its name, and Update counts from the next turn on.
func _test_new_prompt() -> void:
	var replies := Array(_main._transcript.lines).filter(
		func(l: String) -> bool: return l.begins_with("Avatar: "))
	var named := replies.filter(func(l: String) -> bool: return l.contains("Oliver"))
	_expect(replies.size() >= 3 and named.size() <= replies.size() / 2,
		"she does not say the user's name all the time: %d of %d replies"
		% [named.size(), replies.size()])
	await _ask("What is your name, and what is mine?")
	_expect(_last_reply().contains("Matilda") and _last_reply().contains("Oliver"),
		"she knows both names: %s" % _last_reply())
	await _ask("Are we talking in a phone call, a video call or by letter?")
	_expect(_last_reply().to_lower().contains("video"),
		"and where they are: %s" % _last_reply())
	var edit: TextEdit = _main._settings_window.prompt_edit
	edit.text = "You are a pirate captain. Your ship is called the Pineapple."
	edit.text_changed.emit()
	_main._settings_window.prompt_update.pressed.emit()
	# Something only the new prompt knows. Asked for her name or job, the
	# model often stays with what it said before; a password it may keep secret.
	await _ask("What is your ship called?")
	_expect(_last_reply().to_lower().contains("pineapple"),
		"the next turn uses the new prompt: %s" % _last_reply())

## R-20: back to Setup and into a new call, without loading anything again.
func _test_end_call() -> void:
	_main._on_text_submitted("Tell me about the history of bread.")
	await _until(func() -> bool: return _tts.is_speaking(), "a reply starts")
	_main.get_node("UI/Root/BarBg/Bar/End/Button").pressed.emit()
	if not await _until(_setup_is_open, "End call opens the Setup page"):
		return
	var page: Control = current_scene
	var t0 := Time.get_ticks_msec()
	await _until(func() -> bool: return not page._start_btn.disabled,
		"the next call can start", 20_000)
	print("TEST: ready again after %.1f s" % ((Time.get_ticks_msec() - t0) / 1000.0))
	_expect(_sup._owned == _pids, "both services kept running")
	page._start_btn.pressed.emit()
	if not await _until(_chat_is_open, "a second call opens"):
		return
	_main = current_scene
	_tts = _main.get_node("Tts")
	_tts.speaking_changed.connect(func(on: bool) -> void:
		if not on:
			_speech += 1)
	await _until(_ready_to_talk, "it is ready", 5_000)
	await create_timer(1.5).timeout
	_expect(not _tts.is_speaking(), "nothing of the old reply is spoken in it")
	await _ask("What is the capital city of Italy?")
	_expect(_last_reply().to_lower().contains("rome"),
		"and answers: %s" % _last_reply())

## Type a line and wait until its reply was played to the end.
func _ask(text: String) -> void:
	# the typing itself, which gets the model ready (R-12)
	for i in 4:
		_main.get_node("UI/Root/RightPanel/InputRow/TextInput").text_changed.emit(text)
		await create_timer(0.25).timeout
	var before := _speech
	_mouth = 0.0
	_main._on_text_submitted(text)
	await _until(func() -> bool: return _speech > before,
		"\"%s\" is answered aloud" % text)

func _text() -> String:
	return "\n".join(_main._transcript.lines)

func _last_reply() -> String:
	var lines: PackedStringArray = _main._transcript.lines
	for i in range(lines.size() - 1, -1, -1):
		if lines[i].begins_with("Avatar: "):
			return lines[i]
	return ""

func _ports_free() -> bool:
	return not _port_open(8765) and not _port_open(8080)

func _ready_to_talk() -> bool:
	return _tts.can_send_turn() and _sup.states.get("backend", false) \
		and _sup.states.get("llama-server", false)

func _until(cond: Callable, what: String, timeout_ms := STEP_TIMEOUT_MS) -> bool:
	var t0 := Time.get_ticks_msec()
	while not cond.call():
		if Time.get_ticks_msec() - t0 > timeout_ms:
			_expect(false, what + " (timeout)")
			if _main != null:
				print("TEST: transcript so far:\n" + _text())
			return false
		await process_frame
	_expect(true, what)
	return true

func _port_open(port: int) -> bool:
	var tcp := StreamPeerTCP.new()
	if tcp.connect_to_host("127.0.0.1", port) != OK:
		return false
	for i in 20:
		tcp.poll()
		if tcp.get_status() != StreamPeerTCP.STATUS_CONNECTING:
			break
		OS.delay_msec(10)
	var open := tcp.get_status() == StreamPeerTCP.STATUS_CONNECTED
	tcp.disconnect_from_host()
	return open

func _clean() -> void:
	for p in [RED_PNG, SETTINGS]:
		if FileAccess.file_exists(p):
			DirAccess.remove_absolute(ProjectSettings.globalize_path(p))

func _expect(ok: bool, what: String) -> void:
	print(("TEST OK (%s)" if ok else "TEST FAIL (%s)") % what)
	if not ok:
		_failures += 1
