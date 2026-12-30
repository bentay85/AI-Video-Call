extends SceneTree
# Headless test for settings persistence (R-12, R-21): SettingsStore load/save
# semantics and the chat.tscn wiring (spin edits persist to the file, a
# saved file restores the controls, the avatar and its voice, the mic/speaker
# pickers default to the system devices and are never persisted).
# settings.json is never touched: the scene points at a scratch file under
# user://. Nothing is spawned (R-15 suppression) and no backend connection
# exists (mics frames are fed directly).
# Run: Godot --headless --path . --script res://tests/godot/test_settings.gd

const CallOptions := preload("res://scripts/ui/call_options.gd")
const SCRATCH := "user://test_settings_scratch.json"

var _failures: int = 0
var _frames: int = 0

func _initialize() -> void:
	# fresh slate
	if FileAccess.file_exists(SCRATCH):
		DirAccess.remove_absolute(ProjectSettings.globalize_path(SCRATCH))

func _process(_delta: float) -> bool:
	_frames += 1
	if _frames > 16:
		print("TEST FAIL: did not reach quit (script error?)")
		quit(1)
		return true
	match _frames:
		1: _test_store()
		2: _start_mutation_scene()
		3: _test_mutation()
		4: _test_mic_catalog()
		5: _test_speaker_picker()
		6:
			_test_vision_ui()
			_test_share_window()
		7: _finish_mutation_scene()
		8: _write_custom_settings()
		9: _start_restore_scene()
		10: _test_restore()
		11: _finish_restore_scene()
		12: _test_headless_default_path()
		_: _report()
	return false

# ------------------------------------------------------------ SettingsStore

func _test_store() -> void:
	# A missing file is created with the defaults (R-21), so the user can
	# look at it and hand-edit it after the first run.
	var fresh := "user://test_settings_fresh-9x7.json"
	if FileAccess.file_exists(fresh):
		DirAccess.remove_absolute(ProjectSettings.globalize_path(fresh))
	_expect_eq(FileAccess.file_exists(fresh), false, "file absent to start")
	var s := SettingsStore.load_settings(fresh)
	_expect_eq(FileAccess.file_exists(fresh), true, "missing file is created")
	var created: Dictionary = JSON.parse_string(
		FileAccess.get_file_as_string(fresh))
	_expect_eq(created.has("voices"), true, "created file holds the defaults")
	_expect_eq(created.has("vision"), true, "created file holds the vision block")
	_expect_eq(s["voices"], {"man_v2": "", "woman_v2": ""},
		"missing file -> default voices")
	_expect_eq(s["vad"]["min_silence_ms"], 200, "missing file -> default vad")
	s["sampling"]["temperature"] = 0.7
	s["vad"]["threshold"] = 0.62
	_expect_eq(SettingsStore.save_settings(SCRATCH, s), true, "save ok")
	var back := SettingsStore.load_settings(SCRATCH)
	_expect_eq(back["sampling"]["temperature"], 0.7, "roundtrip temperature")
	_expect_eq(back["vad"]["threshold"], 0.62, "roundtrip vad threshold")
	_expect_eq(back["vad"]["speech_pad_ms"], 100, "missing sub-keys keep defaults")
	# corrupt file -> defaults, no crash
	var f := FileAccess.open(SCRATCH, FileAccess.WRITE)
	f.store_string("this is not json {{{")
	f.close()
	var dirty := SettingsStore.load_settings(SCRATCH)
	_expect_eq(dirty["vad"]["min_silence_ms"], 200, "corrupt file -> defaults")
	# hand-edited types are coerced (JSON floats for ints, strings for numbers)
	f = FileAccess.open(SCRATCH, FileAccess.WRITE)
	f.store_string(JSON.stringify({
		"mic_device": "MicOne",
		"output_device": "Headphones (B)",
		"voices": {"man_v2": 5}, "system_prompt": null,
		"vad": {"min_silence_ms": 400.0, "threshold": "loud"},
		"sampling": {"temperature": 1}}))
	f.close()
	var coerced := SettingsStore.load_settings(SCRATCH)
	_expect_eq(coerced["vad"]["min_silence_ms"], 400, "float coerced to int")
	_expect_eq(coerced["vad"]["threshold"], 0.5, "bad type -> default")
	_expect_eq(coerced["voices"]["man_v2"], "", "number where text belongs -> default")
	_expect_eq(coerced["system_prompt"], "", "null text -> default")
	_expect_eq(coerced["sampling"]["temperature"], 1.0, "int coerced to float")
	# the defaults every file got while the app ran on Gemma do not suit Qwen4
	SettingsStore.save_settings(SCRATCH, {"sampling":
		{"temperature": 0.0, "top_p": 1.0, "max_tokens": 200}})
	var renewed: Dictionary = SettingsStore.load_settings(SCRATCH)["sampling"]
	_expect_eq([renewed["temperature"], renewed["top_p"], renewed["max_tokens"]],
		[0.7, 0.8, 200], "old default sampling replaced")
	SettingsStore.save_settings(SCRATCH, {"sampling":
		{"temperature": 0.0, "top_p": 1.0, "top_k": 20}})
	_expect_eq(SettingsStore.load_settings(SCRATCH)["sampling"]["top_p"], 1.0,
		"the same values chosen in the settings are kept")
	# R-9: logs only when the file says so, without a word about a broken one
	_expect_eq(created["logs"], {"enabled": false}, "no logs by default")
	for logs: Array in [[{"enabled": true}, true], [{"enabled": false}, false],
			[{"enabled": 1}, false], [true, false]]:
		SettingsStore.save_settings(SCRATCH, {"logs": logs[0]})
		_expect_eq(SettingsStore.logs_enabled(SCRATCH), logs[1],
			"logs wanted by %s" % [logs[0]])
	_expect_eq([SettingsStore.logs_enabled(""),
		SettingsStore.logs_enabled("user://no_such_file.json")], [false, false],
		"no file, no logs")
	# R-31: so does the pause every file got before it had a version
	SettingsStore.save_settings(SCRATCH, {"vad": {"min_silence_ms": 500}})
	var quicker := SettingsStore.load_settings(SCRATCH)
	_expect_eq(quicker["vad"]["min_silence_ms"], 200, "old default pause replaced")
	quicker["vad"]["min_silence_ms"] = 500
	SettingsStore.save_settings(SCRATCH, quicker)
	_expect_eq(SettingsStore.load_settings(SCRATCH)["vad"]["min_silence_ms"],
		500, "the same pause chosen later is kept")
	# R-39: and the 6 turns that were the default up to version 1
	for old: Array in [[1, "turns", 6, "full"], [1, "turns", 9, "turns"],
			[1, "full", 6, "full"], [2, "turns", 6, "turns"]]:
		SettingsStore.save_settings(SCRATCH, {"version": old[0],
			"context": {"history": old[1], "turns": old[2]}})
		var now := SettingsStore.load_settings(SCRATCH)
		_expect_eq([now["context"]["history"], now["context"]["turns"],
			now["version"]], [old[3], old[2], 3], "history of %s" % [old])
	# R-33: the predominant language, and the switch to keep to it
	for old: Array in [["en", false, "", ["", "", "", ""]],
			["en", false, "bm_daniel", ["", "", "bm_daniel", ""]],
			["zh", false, "", ["", "", "zm_yunxi", "zf_xiaoxiao"]],
			["ja", true, "", ["ja", "ja", "jm_kumo", "jf_alpha"]],
			["fr", false, "", ["", "", "ff_siwis", "ff_siwis"]],
			["de", true, "", ["de", "en", "", ""]],
			["hi", true, "", ["", "hi", "hm_omega", "hf_alpha"]]]:
		SettingsStore.save_settings(SCRATCH, {"version": 3, "language": old[0],
			"languages": {"one": old[1]}, "voices": {"man_v2": old[2]}})
		var split := SettingsStore.load_settings(SCRATCH)
		SettingsStore.save_settings(SCRATCH, split)
		_expect_eq([split["user_language"], split["avatar_language"]]
			+ split["voices"].values(), old[3], "languages of %s" % [old])
		_expect(SettingsStore.load_settings(SCRATCH) == split, "converted once")
	for old: Array in [[2, 1.5, 0.0], [2, 0.7, 0.7], [3, 1.5, 1.5]]:
		SettingsStore.save_settings(SCRATCH, {"version": old[0],
			"sampling": {"presence_penalty": old[1]}})
		_expect_eq(SettingsStore.load_settings(SCRATCH)["sampling"][
			"presence_penalty"], old[2], "presence penalty of %s" % [old])
	SettingsStore.save_settings(SCRATCH, {"context": {"length": 100,
		"history": 4, "turns": 999.0, "pictures": 3.0}})
	_expect_eq(SettingsStore.load_settings(SCRATCH)["context"], {"length": 8192,
		"history": "full", "turns": 200, "pictures": 3}, "so is the context")
	SettingsStore.save_settings(SCRATCH, {"stt": {"device": 3},
		"tts": {"speed": 9}, "ui": {"transcript_width": 5}})
	var odd := SettingsStore.load_settings(SCRATCH)
	_expect_eq([odd["stt"]["device"],
		odd["tts"]["speed"], odd["ui"]["transcript_width"]],
		["gpu", 2.0, 240], "bad model settings are repaired")
	SettingsStore.save_settings(SCRATCH, {"sampling":
		{"temperature": 0.0, "top_p": 0.8}})
	_expect_eq(SettingsStore.load_settings(SCRATCH)["sampling"]["temperature"],
		0.0, "a chosen temperature of 0 is kept")
	# R-21: audio devices are never stored, so keys an older build left in the
	# file are ignored on load and dropped again on save.
	_expect_eq(coerced.has("mic_device"), false, "stored mic_device ignored")
	_expect_eq(coerced.has("output_device"), false, "stored output_device ignored")
	SettingsStore.save_settings(SCRATCH, coerced)
	var rewritten := FileAccess.get_file_as_string(SCRATCH)
	_expect(not rewritten.contains("mic_device"),
		"re-saving drops the stale mic_device key")
	_expect(not rewritten.contains("output_device"),
		"re-saving drops the stale output_device key")
	# Vision block (R-18): defaults exist; the area of older builds is dropped
	# (R-27).
	f = FileAccess.open(SCRATCH, FileAccess.WRITE)
	f.store_string(JSON.stringify({"vision": {"source": "Desktop",
		"x": 12.0, "width": 800.0, "camera": "2"}}))
	f.close()
	var vision: Dictionary = SettingsStore.load_settings(SCRATCH)["vision"]
	_expect(not vision.has("source"), "an old file does not switch sharing on")
	_expect_eq(vision.keys(), ["camera", "megapixels"], "the old screen area is dropped")
	_expect_eq(vision["camera"], 0, "non-numeric vision key -> default")
	# B-16: out-of-range numbers are clamped on load (the spin boxes clamp
	# only their own display, the raw value used to reach the backend).
	f = FileAccess.open(SCRATCH, FileAccess.WRITE)
	f.store_string(JSON.stringify({
		"sampling": {"temperature": 9.0, "max_tokens": 5},
		"vad": {"threshold": -1.0},
		"vision": {"camera": -3, "megapixels": 50}}))
	f.close()
	var clamped := SettingsStore.load_settings(SCRATCH)
	_expect_eq(clamped["sampling"]["temperature"], 2.0, "temperature clamped")
	_expect_eq(clamped["sampling"]["max_tokens"], 32, "max_tokens clamped")
	_expect_eq(clamped["vad"]["threshold"], 0.05, "vad threshold clamped")
	_expect_eq(clamped["vision"]["camera"], 0, "negative camera clamped")
	_expect_eq(clamped["vision"]["megapixels"], 2.0, "picture size clamped")
	# B-16: atomic save - no temp file left behind, content replaced
	clamped["voices"]["woman_v2"] = "bf_emma"
	_expect_eq(SettingsStore.save_settings(SCRATCH, clamped), true,
		"atomic save ok over an existing file")
	_expect_eq(FileAccess.file_exists(SCRATCH + ".tmp"), false,
		"no temp file left behind")
	_expect_eq(SettingsStore.load_settings(SCRATCH)["voices"]["woman_v2"],
		"bf_emma",
		"atomic save replaced the content")
	_expect_eq(SettingsStore.load_settings(SCRATCH)["avatar"], "",
		"avatar defaults to empty (= default avatar)")

# ------------------------------------------------- chat.tscn persistence

var _main: Node = null

func _scene_with(path: String) -> Node:
	CallOptions.camera_on = false   # switched on below
	var m = load("res://scenes/chat.tscn").instantiate()
	var sup = m.get_node_or_null("Supervisor")
	if sup != null:
		sup.start_backend = false
		sup.start_llama = false
	m._settings_path = path
	return m

func _start_mutation_scene() -> void:
	if FileAccess.file_exists(SCRATCH):
		DirAccess.remove_absolute(ProjectSettings.globalize_path(SCRATCH))
	_main = _scene_with(SCRATCH)
	root.add_child(_main)  # _ready runs inside add_child

func _test_mutation() -> void:
	# edits persist immediately
	_main._settings_window.controls["sampling/temperature"].value = 0.9
	_main._settings_window.controls["vad/min_silence_ms"].value = 350.0
	_test_prompt()
	# B-16: saves are debounced; nothing hits the disk until the timer
	# fires (or a flush)
	_expect_eq(_main._settings_panel.save_timer.is_stopped(), false, "save is debounced")
	_main.flush_settings()
	var saved := SettingsStore.load_settings(SCRATCH)
	_expect_eq(saved["sampling"]["temperature"], 0.9, "temp edit persisted")
	_expect_eq(saved["vad"]["min_silence_ms"], 350, "silence edit persisted")
	_expect_eq(saved["vad"]["min_silence_ms"] is int, true, "int stays int")
	_expect_eq(saved["system_prompt"], "be funny", "prompt persisted")
	# prompt/sampling/VAD edits reach the live conversation without pressing
	# anything, one push per edit burst
	_expect_eq(_main._settings_panel.apply_timer.is_stopped(), false,
		"live update is debounced")
	_main._settings_panel.apply_timer.stop()
	_main._settings_panel.apply_timer.timeout.emit()
	_expect_eq(_own(_main._tts._voice_opts["system_prompt"]), "be funny",
		"edited prompt reaches the conversation")
	_expect_eq(_main._tts._voice_opts["vad"]["min_silence_ms"], 350,
		"edited VAD reaches the conversation")
	# _voice_opts carries the settings into voice_start
	var opts: Dictionary = _main._voice_opts()
	_expect_eq(opts["sampling"]["temperature"], 0.9, "voice_start carries sampling")
	_expect_eq(opts["vad"]["min_silence_ms"], 350, "voice_start carries vad")
	_expect_eq(_own(opts["system_prompt"]), "be funny", "voice_start carries prompt")
	_test_name()
	_test_models()


## R-32: one page per model; every control on it is stored and reaches the
## model, and Reset brings the defaults back.
func _test_models() -> void:
	var window: Control = _main._settings_window
	_expect_eq(window.tabs.values().map(func(b: Button) -> String: return b.text),
		["General", "Qwen4", "Memory", "Cohere", "Kokoro", "Silero", "Tools", "Logs"], "the pages")
	for id: String in window.tabs:
		window.tabs[id].pressed.emit()
		_expect_eq(window.pages.keys().filter(
			func(p: String) -> bool: return window.pages[p].visible), [id],
			"%s shows its page only" % id)
	var before := SettingsStore.DEFAULTS.duplicate(true)
	var turns: Control = window.controls["context/turns"].get_parent()
	_expect(not turns.visible, "R-39: no number of turns by default")
	for id: String in window.controls:
		var control: Control = window.controls[id]
		var section := id.get_slice("/", 0)
		var key := id.get_slice("/", 1)
		if control is SpinBox:
			control.value = control.max_value
		elif control is CheckButton:
			control.button_pressed = not control.button_pressed
		else:
			control.select(1)
			control.item_selected.emit(1)
		_expect(_main._settings_panel.settings[section][key]
			!= before[section][key], "%s is stored" % id)
	_expect(turns.visible, "R-39: but when they are forgotten after a number")
	var opts: Dictionary = _main._voice_opts()
	_expect_eq([opts["sampling"]["top_k"], opts["sampling"]["min_p"],
		opts["speed"], opts["vad"]["min_speech_ms"], opts["vad"]["max_utterance_s"]],
		[200, 1.0, 2.0, 512, 60], "Qwen4, Kokoro and Silero get them")
	_expect_eq(opts["context"], {"length": 16384, "history": "turns",
		"turns": 200, "pictures": 2}, "R-39: and what Qwen4 remembers")
	_expect_eq(opts["echo"], {"on": false, "speaker": ""}, "R-34: no echo cancellation")
	_expect_eq([opts["user_language"], opts["avatar_language"]], ["", ""],
		"R-33: both languages are automatic")
	var language: OptionButton = window.language_picker
	_expect_eq([language.item_count, language.get_item_text(0)], [15, "Automatic"],
		"what the avatar understands, without Hindi")
	language.select(2)
	language.item_selected.emit(2)
	_expect_eq(_main._voice_opts()["user_language"], "zh", "the user's, also in the call")
	language.select(0)
	language.item_selected.emit(0)
	_expect_eq(opts["wake"], true, "R-35: and whether to wait for its name")
	_main._tts._on_text_frame('{"type": "voice_asleep", "asleep": true}')
	_expect((_main.get_node("UI/Root/RightPanel/InputRow").find_children("*", "LineEdit", true, false)[0] as LineEdit).placeholder_text.contains("Say \"John\""),
		"the text field says which: %s" % (_main.get_node("UI/Root/RightPanel/InputRow").find_children("*", "LineEdit", true, false)[0] as LineEdit).placeholder_text)
	_main._tts._on_text_frame('{"type": "voice_asleep", "asleep": false}')
	_expect_eq((_main.get_node("UI/Root/RightPanel/InputRow").find_children("*", "LineEdit", true, false)[0] as LineEdit).placeholder_text, "Type a message", "until then")
	_expect([window.context_fits(8192, 16380), window.context_fits(32768, 16380),
		window.context_fits(65536, 16380), window.context_fits(131072, 24564)]
		== [true, true, false, true], "which context fits on which card")
	_expect_eq(_main._tts._stt, {"device": "cpu"},
		"so does Cohere, at once")
	_test_tools(window)
	for id in ["qwen", "memory", "cohere", "kokoro", "silero", "logs"]:
		window.pages[id].get_node("Reset").pressed.emit()
	for section in ["sampling", "context", "stt", "tts", "vad", "echo", "wake",
			"logs"]:
		_expect_eq(_main._settings_panel.settings[section], before[section],
			"%s is back to the defaults" % section)
	_expect_eq([window.controls["sampling/top_k"].value,
		window.controls["stt/device"].selected], [20.0, 0],
		"and the controls show them")
	_expect(not turns.visible, "the number of turns is hidden again")
	_expect_eq(_main._tts._stt["device"], "gpu", "Cohere is told as well")


## R-36, R-37: web search is a switch, servers are added and removed; the
## backend gets both at once.
func _test_tools(window: Control) -> void:
	var client: Node = _main._tts
	_expect_eq(client._tools, {"search": true, "servers": []},
		"web search was switched on")
	window.controls["tools/search"].button_pressed = false
	var list: Control = window.servers
	_expect(list.add_button.disabled, "nothing to add yet")
	_fill_server(list, " Home ", "http://home/mcp", "secret")
	list.add_button.pressed.emit()
	var home := {"name": "Home", "target": "http://home/mcp",
		"token": "secret", "ask": true}
	_expect_eq(client._tools, {"search": false, "servers": [home]},
		"a server is sent")
	_expect(list.name_edit.text == "" and list.token_edit.secret, "emptied")
	for taken in ["Home", "Web search", " "]:
		_fill_server(list, taken, "npx x", "")
		_expect(list.add_button.disabled, "not called \"%s\"" % taken)
	client._on_text_frame(JSON.stringify({"type": "tools", "servers": [{
		"name": "Home", "state": "ready", "message": "",
		"tools": ["light", "door"]}]}))
	var row: Control = list.rows.get_child(0)
	_expect((row.get_child(1) as Label).text == "2 tools"
		and row.get_child(1).tooltip_text == "light, door", "its tools show")
	row.get_node("Ask").button_pressed = false
	_expect_eq(client._tools["servers"][0]["ask"], false, "trusted")
	_main.flush_settings()
	home["ask"] = false
	_expect_eq(SettingsStore.load_settings(SCRATCH)["servers"], [home], "stored")
	client._on_text_frame(JSON.stringify({"type": "tools", "servers": [{
		"name": "Home", "state": "failed", "message": "no such host"}]}))
	_expect(list.rows.get_child(0).get_child(1).tooltip_text.contains(
		"no such host"), "or why it does not work")
	list.rows.get_child(0).get_node("Remove").pressed.emit()
	_expect_eq(client._tools["servers"], [], "removed")
	client._on_text_frame(JSON.stringify({"type": "voice_tool", "turn": 1,
		"tool": "web_search_exa", "server": "Web search", "asks": false,
		"arguments": "{\"query\": \"news\"}"}))
	client._on_text_frame(JSON.stringify({"type": "voice_tool", "turn": 1,
		"tool": "light", "server": "Home", "asks": true, "arguments": "{}"}))
	_expect_eq(_main._transcript.lines.slice(-2), [
		"(searches the web for \"news\")", "(wants to use light of Home: {})"],
		"the transcript shows every use")
	SettingsStore.save_settings(SCRATCH, {"servers": [3, {"name": "x"},
		{"name": "a", "target": "b", "ask": 1}, {"name": "a", "target": "c"}]})
	_expect_eq(SettingsStore.load_settings(SCRATCH)["servers"], [{"name": "a",
		"target": "b", "token": "", "ask": true}], "a broken list is repaired")


func _fill_server(list: Control, id: String, target: String,
		token: String) -> void:
	list.name_edit.text = id
	list.target_edit.text = target
	list.token_edit.text = token
	list.name_edit.text_changed.emit(id)


## The part of the system prompt that the user edits.
func _own(prompt: String) -> String:
	var parts := prompt.split("\n\nYou are in a video call with ")
	if parts.size() != 2:
		_expect(false, "the call is described once: %s" % prompt)
	return parts[0]


## R-29: the avatar knows the user's name, that this is a video call and where
## the pictures come from; the tile shows the initials.
func _test_name() -> void:
	var edit: LineEdit = _main._settings_window.name_edit
	var letters: Label = _main.get_node("UI/Root/SelfView/Initials/Label")
	var prompt := func() -> String: return _main._voice_opts()["system_prompt"]
	_expect(edit.text == "User" and letters.text == "U", "the user has a name")
	_expect(prompt.call().contains("video call with User.")
		and prompt.call().contains("name is User")
		and prompt.call().contains("You see User only while their webcam is on"),
		"the avatar knows: %s" % prompt.call())
	edit.text = "  mary  ann tay "
	edit.text_changed.emit(edit.text)
	_expect(prompt.call().contains("with mary ann tay.")
		and not prompt.call().contains("with User") and letters.text == "MT",
		"another name, initials %s" % letters.text)
	_expect(not _main._settings_panel.apply_timer.is_stopped(),
		"the running conversation gets it")
	_main.flush_settings()
	_expect_eq(SettingsStore.load_settings(SCRATCH)["user_name"],
		"mary ann tay", "and it is stored")
	edit.text = " "
	edit.text_changed.emit(edit.text)
	_expect(prompt.call().contains("with the user.")
		and prompt.call().contains("You see the user only")
		and not prompt.call().contains("name is") and letters.text == "You",
		"no name: %s" % prompt.call())
	_test_location(prompt)


## R-40: in every system prompt once it is told, and never made up.
func _test_location(prompt: Callable) -> void:
	var edit: LineEdit = _main._settings_window.location_edit
	_expect(edit.text == "" and not prompt.call().contains(" is in "),
		"no location until the user enters one")
	edit.text = "  Toa Payoh,  Singapore {user} "
	edit.text_changed.emit(edit.text)
	_expect(prompt.call().contains("the user is in Toa Payoh, Singapore {user}: they"),
		"the avatar knows it: %s" % prompt.call())
	_expect(not _main._settings_panel.apply_timer.is_stopped(),
		"the running conversation gets it")
	_main.flush_settings()
	_expect_eq(SettingsStore.load_settings(SCRATCH)["location"],
		"Toa Payoh, Singapore {user}", "and it is stored")
	edit.text = " "
	edit.text_changed.emit(edit.text)
	_expect(not prompt.call().contains(" is in "), "it can be taken back")


## The system prompt (R-12): the default has no name in it, Update is gray while
## the text is in use, and nothing counts before it is pressed. Leaves
## "be funny" behind.
func _test_prompt() -> void:
	var edit: TextEdit = _main._settings_window.prompt_edit
	var update: Button = _main._settings_window.prompt_update
	var prompt := func() -> String: return _own(
		_main._voice_opts()["system_prompt"])
	_expect(edit.text.begins_with("You are a friendly")
		and prompt.call() == edit.text, "the default: %s" % edit.text)
	_expect_eq(_main._voice_opts()["avatar_name"], "John",
		"his name goes to the backend by itself")
	_expect(update.disabled, "nothing to update yet")
	_expect(_main._settings_panel.settings["system_prompt"] == "",
		"the default is not stored")
	_test_prompt_on_setup()

	_type(edit, "You are John. Johnson is your boss.")
	_expect(not update.disabled, "Update can be pressed after an edit")
	_expect(prompt.call().contains("friendly"), "but the old prompt still counts")
	update.pressed.emit()
	_expect_eq(prompt.call(), "You are John. Johnson is your boss.",
		"Update applies it")
	_expect_eq(_own(_main._tts._voice_opts["system_prompt"]), prompt.call(),
		"at once, for the next turn")
	_expect(update.disabled, "and turns gray")
	_type(edit, "x")
	_type(edit, String(prompt.call()))
	_expect(update.disabled, "typing the same text again is no change")
	_type(edit, "  ")
	update.pressed.emit()
	_expect(edit.text == prompt.call() and edit.text.contains("friendly"),
		"an emptied box goes back to the default")
	_type(edit, "be funny\n")
	update.pressed.emit()

func _type(edit: TextEdit, text: String) -> void:
	edit.text = text
	edit.text_changed.emit()


## The camera and share buttons (R-18, R-26, R-27): independent, never stored;
## the backend gets the whole monitor, also with voice_start.
func _test_vision_ui() -> void:
	var bar: Node = _main.get_node("UI/Root/BarBg/Bar")
	var camera: Button = bar.get_node("Camera/Button")
	var share: Button = bar.get_node("Share/Button")
	_expect(camera.theme_type_variation == "RoundOff"
		and share.theme_type_variation == "RoundOff",
		"camera and sharing start off, red")
	share.pressed.emit()
	_expect_eq(share.theme_type_variation, "RoundOn", "Share screen lights up")
	_expect_eq(_main._tts._vision["source"], "desktop",
		"vision settings reach the backend client")
	var screen := DisplayServer.screen_get_size(root.current_screen)
	for opts: Dictionary in [_main._tts._vision, _main._voice_opts()["vision"]]:
		_expect(opts["width"] == screen.x and opts["height"] == screen.y
			and opts.has("x") and opts.has("y"),
			"with the whole monitor: %s" % opts)
	camera.pressed.emit()
	_expect(camera.theme_type_variation == "RoundOn"
		and share.theme_type_variation == "RoundOn", "both are on")
	_expect(_main._tts._vision["source"] == "desktop"
		and _main._tts._vision["self_view"], "the model gets the screen")
	share.pressed.emit()
	_expect_eq(_main._tts._vision["source"], "webcam", "then the camera")
	_main.flush_settings()
	_expect_eq(SettingsStore.load_settings(SCRATCH)["vision"].keys(),
		["camera", "megapixels"], "what is on is not stored")
	_expect_eq(_main._tts._vision["megapixels"], 0.5, "the picture size")
	_main._settings_window.controls["vision/megapixels"].value = 1.2
	_expect_eq(_main._tts._vision["megapixels"], 1.2,
		"a new one reaches the backend at once")
	_expect_eq(_main._tts._vision["source"], "webcam", "and changes nothing else")
	# R-28: the last camera is unplugged during the call
	_main._tts._on_text_frame('{"type": "cameras", "list": []}')
	_expect_eq([camera.disabled, bar.get_node("Camera/Label").text,
		_main._tts._vision["source"]], [true, "No camera", "off"],
		"without a camera it is off and cannot be switched on")
	_main._tts._on_text_frame(
		'{"type": "cameras", "list": [{"index": 0, "name": "Front"}]}')
	_expect_eq([camera.disabled, bar.get_node("Camera/Label").text,
		_main._tts._vision["source"]], [false, "Camera", "off"],
		"plugged in again it can be, but stays off")
	camera.pressed.emit()
	_main.flush_settings()
	_expect_eq(SettingsStore.load_settings(SCRATCH)["vision"]["megapixels"],
		1.2, "and is stored")
	_main._settings_window.controls["vision/megapixels"].value = 0.5
	camera.pressed.emit()
	_expect_eq(_main._settings_panel.vision_source(), "off",
		"a second press turns the camera off")
	_expect_eq(camera.get_node("../Label").text, "Camera", "and the button says so")

## R-27: one window instead of the whole screen. A window that is gone must not
## turn into the whole screen.
func _test_share_window() -> void:
	var picker: OptionButton = _main._settings_window.share_picker
	var share: Node = _main.get_node("UI/Root/BarBg/Bar/Share")
	_expect_eq([picker.item_count, picker.get_item_text(0), picker.selected],
		[1, "Whole screen", 0], "the whole screen at first")
	var notes := {"id": 7, "name": "Notes", "app": "notepad", "minimised": false}
	var mail := {"id": 8, "name": "Mail", "app": "mail", "minimised": true}
	_windows([notes, mail])
	_expect_eq([picker.get_item_text(1), picker.get_item_text(2)],
		["Notes", "Mail (minimised)"], "the windows are listed")
	picker.select(1)
	picker.item_selected.emit(1)
	_expect_eq(share.get_node("Label").text, "Share window", "the button says so")
	_windows([mail, notes])
	_expect_eq(picker.selected, 2, "a new list keeps the choice")
	share.get_node("Button").pressed.emit()
	_expect_eq([_main._tts._vision["source"], _main._tts._vision["window"]],
		["desktop", 7], "the backend is told which")
	_expect(not _main._settings_panel.vision_summary("desktop").contains("Notes"),
		"its title is not in the log")
	share.get_node("Button").pressed.emit()
	_windows([mail])
	_expect_eq([picker.get_item_text(picker.selected),
		_main._settings_panel.vision_opts()["window"]], ["Notes (closed)", 7],
		"a closed one stays chosen: not the whole screen instead")
	picker.select(0)
	picker.item_selected.emit(0)
	_expect_eq([_main._settings_panel.vision_opts()["window"],
		share.get_node("Label").text], [0, "Share screen"], "back to the screen")
	_main.flush_settings()
	_expect_eq(SettingsStore.load_settings(SCRATCH)["vision"].keys(),
		["camera", "megapixels"], "the choice is not stored")


func _windows(list: Array) -> void:
	_main._tts._on_text_frame(JSON.stringify({"type": "windows", "list": list}))


func _test_mic_catalog() -> void:
	var mp: OptionButton = _main._settings_window.mic_picker
	_expect_eq(mp.item_count, 1, "mic picker has the default entry up front")
	_expect_eq(mp.selected, 0, "the system default microphone starts selected")
	# feed the backend catalog frame straight into the client
	_main._tts._on_text_frame(JSON.stringify({"type": "mics", "list": [
		{"index": 0, "name": "Mic One", "default": true},
		{"index": 2, "name": "Mic Two", "default": false}]}))
	_expect_eq(mp.item_count, 3, "mics frame populated the picker")
	_expect_eq(mp.selected, 0, "a fresh catalog still starts on the default entry")
	mp.selected = 2  # "Mic Two"
	# item_selected does not fire from code: call the handler
	_main._audio.on_mic_selected(2)
	_expect_eq(_main._audio.mic_choice, "Mic Two", "mic picked")
	_expect_eq(_main._tts._voice_opts["device"], "Mic Two",
		"and the open microphone moves there at once")
	_main.flush_settings()
	_expect_eq(SettingsStore.load_settings(SCRATCH)["devices"]["microphone"],
		"Mic Two", "R-21: the microphone is stored")
	_expect_eq(_main._voice_opts()["device"], "Mic Two",
		"voice_start carries the mic choice")
	# a later catalog that no longer has it falls back to the default
	_main._tts._on_text_frame(JSON.stringify({"type": "mics", "list": [
		{"index": 0, "name": "Mic One", "default": true}]}))
	_expect_eq(mp.selected, 0, "missing mic falls back to the default entry")
	_expect_eq(_main._audio.mic_choice, "", "the default is in use")
	_expect_eq(_main._tts._voice_opts["device"], "", "and the backend is told")
	_main._tts._on_text_frame(JSON.stringify({"type": "mics", "list": [
		{"index": 2, "name": "Mic Two", "default": false}]}))
	_expect_eq([mp.selected, _main._tts._voice_opts["device"]], [1, "Mic Two"],
		"connected again, it is used again")
	# A Bluetooth driver-path name is shortened for display; the full name is
	# kept as the selectable value so the backend can match the device.
	_main._tts._on_text_frame(JSON.stringify({"type": "mics", "list": [
		{"index": 0, "default": true,
			"name": "Headset (@System32\\drivers\\bthhfenum.sys;(EarFun Air Pro 4))"}]}))
	_expect_eq(mp.get_item_text(1), "Headset (EarFun Air Pro 4) (default)",
		"Bluetooth driver-path mic name shortened")
	_expect_eq(String(mp.get_item_metadata(1)),
		"Headset (@System32\\drivers\\bthhfenum.sys;(EarFun Air Pro 4))",
		"full mic name kept as the selectable value")


func _test_speaker_picker() -> void:
	# The headless dummy AudioServer has no device list, so feed the list
	# through the same entry point _ready uses with AudioServer's own.
	_main._audio.populate_output_picker(PackedStringArray(
		["Default", "Speakers (A)", "Headphones (B)"]))
	var sp: OptionButton = _main._settings_window.speaker_picker
	_expect_eq(sp.item_count, 3, "speaker picker lists all devices")
	_expect_eq(sp.get_item_text(0), "<system default speakers>",
		"Default entry labeled as system default")
	_expect_eq(sp.selected, 0, "playback starts on the system default")
	sp.selected = 2  # "Headphones (B)"
	# item_selected does not fire from code: call the handler
	_main._audio.on_speaker_selected(2)
	_expect_eq(_main._audio.speaker_choice, "Headphones (B)",
		"speakers picked")
	_main.flush_settings()
	_expect_eq(SettingsStore.load_settings(SCRATCH)["devices"]["speakers"],
		"Headphones (B)", "R-21: the speakers are stored")
	# a later list without that device falls back visibly
	_main._audio.populate_output_picker(PackedStringArray(["Default", "Speakers (A)"]))
	_expect_eq(sp.selected, 0, "missing speaker falls back to the default entry")
	# Periodic refresh (R-12): the device picked is used again once Godot's
	# list contains it again.
	_main._audio.refresh_speaker_devices(PackedStringArray(["Default"]))
	_expect_eq(sp.selected, 0, "refresh: the speakers are absent -> default")
	_main._audio.refresh_speaker_devices(
		PackedStringArray(["Default", "Headphones (B)"]))
	_expect_eq(sp.selected, 1, "refresh reselects the speakers")
	_expect_eq(_main._tts._voice_opts["echo"]["speaker"], "Headphones (B)",
		"and echo cancellation follows")
	# an unchanged list does not rebuild the picker (no selection change)
	_main._audio.refresh_speaker_devices(
		PackedStringArray(["Default", "Headphones (B)"]))
	_expect_eq(sp.selected, 1, "refresh with no change keeps the selection")

func _finish_mutation_scene() -> void:
	_main.free()
	_main = null

func _test_headless_default_path() -> void:
	# Headless runs that did not pick a scratch file must never read or
	# write the user's real settings.json (tests switch avatars and voices).
	CallOptions.camera_on = false   # switched on below
	var m = load("res://scenes/chat.tscn").instantiate()
	var sup = m.get_node_or_null("Supervisor")
	if sup != null:
		sup.start_backend = false
		sup.start_llama = false
	root.add_child(m)
	_expect_eq(m._settings_path, "", "headless default is in-memory only")
	_expect_eq(m._avatar_index, 0, "headless default avatar")
	m.free()

# ---------------------------------------------------- restoring from file

func _write_custom_settings() -> void:
	var f := FileAccess.open(SCRATCH, FileAccess.WRITE)
	f.store_string(JSON.stringify({
		"avatar": "woman_v2",
		"voices": {"man_v2": "bm_daniel", "woman_v2": "bf_emma"},
		"devices": {"microphone": "Mic Two", "speakers": "Headphones (B)"},
		"system_prompt": "terse please",
		"user_name": "Mary Ann",
		"sampling": {"temperature": 0.35, "top_p": 1.0, "max_tokens": 128},
		"vad": {"threshold": 0.66, "min_silence_ms": 400, "speech_pad_ms": 150},
		# "source" is from an older build; the sizes are JSON floats
		"vision": {"source": "Desktop", "x": 40.0, "y": 20.0,
			"width": 640.0, "height": 480.0, "camera": 1},
	}))
	f.close()

func _start_restore_scene() -> void:
	# the picks of the first scene hold for a whole run: this is a new one
	var devices := preload("res://scripts/ui/audio_devices.gd")
	devices.mic_choice = ""
	devices.speaker_choice = ""
	devices.restored = false
	_main = _scene_with(SCRATCH)
	root.add_child(_main)

## The Setup page has the same box, without what is on the page itself.
func _test_prompt_on_setup() -> void:
	var panel := preload("res://scripts/ui/settings_panel.gd").new("")
	var window := preload("res://scripts/ui/settings_window.gd").new(panel)
	_expect(window.name_edit == null and not window.tabs.has("general")
		and window.page == "qwen", "on Setup there are only the models")
	window.free()

func _test_restore() -> void:
	_expect_eq(_main._settings_window.controls["sampling/temperature"].value, 0.35,
		"temp restored")
	_expect_eq(_main._settings_window.controls["sampling/max_tokens"].value, 128.0,
		"max_tokens restored")
	_expect_eq(_main._settings_window.controls["vad/threshold"].value, 0.66,
		"vad thr restored")
	_expect_eq(_main._settings_window.controls["vad/min_silence_ms"].value,
		400.0, "silence restored")
	_expect_eq(_main._settings_window.prompt_edit.text, "terse please",
		"prompt restored")
	_expect_eq(_main._settings_panel.settings["vad"]["threshold"], 0.66,
		"showing a value does not change it")
	_expect_eq(_main._tts.voice, "bf_emma", "her saved voice drives TtsClient")
	# B-17: the saved avatar is the one on stage
	_expect_eq(_main._avatar_index, 1, "saved avatar restored")
	_expect_eq(_main.get_node("Avatar").scene_file_path,
		"res://assets/woman_v2.vrm", "saved avatar instantiated")
	# R-21: the devices are restored; what is not connected is not used.
	_expect_eq([_main._voice_opts()["device"], _main._audio.speaker_choice],
		["Mic Two", ""], "the microphone at once, the speakers are not there")
	_main._tts._on_text_frame(JSON.stringify({"type": "mics", "list": [
		{"index": 0, "name": "Mic One", "default": true},
		{"index": 2, "name": "Mic Two", "default": false}]}))
	_expect_eq(_main._settings_window.mic_picker.selected, 2,
		"the stored mic is selected")
	_main._audio.populate_output_picker(PackedStringArray(
		["Default", "Speakers (A)", "Headphones (B)"]))
	_expect_eq(_main._settings_window.speaker_picker.selected, 2,
		"so are the stored speakers")
	_main._tts._on_text_frame(JSON.stringify({"type": "mics", "list": [
		{"index": 0, "name": "Mic One", "default": true}]}))
	# and voice_start gets all of it
	var opts: Dictionary = _main._voice_opts()
	_expect_eq(opts["voice"], "bf_emma", "opts voice")
	_expect_eq(opts["device"], "", "not connected: the system default")
	_expect_eq(_own(opts["system_prompt"]), "terse please", "opts prompt")
	_expect(opts["system_prompt"].contains("Mary Ann"), "the name is restored")
	_expect_eq(opts["sampling"]["max_tokens"], 128, "opts max_tokens")
	_expect_eq(opts["vad"]["speech_pad_ms"], 150, "opts speech_pad_ms")
	# R-26: every call starts without sharing.
	_expect_eq(_main.get_node("UI/Root/BarBg/Bar/Share/Label").text,
		"Share screen", "an old file does not start sharing")
	_expect_eq(opts["vision"]["camera"], 1, "voice_start carries the camera index")

func _finish_restore_scene() -> void:
	_main.free()
	_main = null
	if FileAccess.file_exists(SCRATCH):
		DirAccess.remove_absolute(ProjectSettings.globalize_path(SCRATCH))

func _report() -> void:
	if _failures > 0:
		print("TEST FAIL: %d problem(s)" % _failures)
		quit(1)
	else:
		print("TEST: settings OK")
		quit(0)

func _expect(ok: bool, what: String) -> void:
	if not ok:
		print("TEST FAIL (%s)" % what)
		_failures += 1
	else:
		print("TEST OK (%s)" % what)

func _expect_eq(got: Variant, want: Variant, what: String) -> void:
	if str(got) != str(want):
		print("TEST FAIL (%s): got %s (%s), want %s (%s)"
			% [what, got, type_string(typeof(got)), want, type_string(typeof(want))])
		_failures += 1
	else:
		print("TEST OK (%s): %s" % [what, got])
