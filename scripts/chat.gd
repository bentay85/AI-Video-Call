extends Node3D
## The Chat page, opened by the Setup page (R-24), where End call leads back
## to. Scene glue: opens the run
## log, puts the saved avatar on stage, builds the UI helpers under
## scripts/ui/ and wires them to TtsClient and the Supervisor. What each piece does lives in its helper:
##   ui/settings_panel.gd  the persisted settings
##   ui/settings_window.gd the box in the middle that shows them (R-32)
##   ui/side_grip.gd       the transcript's edge, to drag it wider (R-20)
##   ui/audio_devices.gd   this-run mic/speaker pickers (R-12, R-21)
##   ui/call_bar.gd        the round buttons at the bottom (R-20)
##   ui/mic_button.gd      mute button (R-18)
##   ui/notice.gd          a line over the avatar while the transcript is closed
##   ui/transcript.gd      conversation lines (You/Avatar bookkeeping)
##   ui/attachment.gd      dropped image attached to the conversation (R-20)
##   ui/preview_box.gd     tiles: own camera, dropped image (R-21, R-26)
##   ui/app_window.gd      window title and sizes, small while sharing (R-21, R-27)
##   avatar_catalog.gd     the avatars; the one chosen on the Setup page stays
##                         for the whole call (R-13/R-16)
## Left here: the conversation box (typed text goes to the model and the
## avatar speaks the REPLY, never the typed line - R-18), muting the
## microphone, notices about services that stop and the camera occlusion from the panel rects.

const Log := preload("res://scripts/log.gd")
const AvatarCatalog := preload("res://scripts/avatar_catalog.gd")
const SettingsPanel := preload("res://scripts/ui/settings_panel.gd")
const SettingsWindow := preload("res://scripts/ui/settings_window.gd")
const AudioDevices := preload("res://scripts/ui/audio_devices.gd")
const WindowPicker := preload("res://scripts/ui/window_picker.gd")
const CallBar := preload("res://scripts/ui/call_bar.gd")
const CallOptions := preload("res://scripts/ui/call_options.gd")
const Notice := preload("res://scripts/ui/notice.gd")
const MicButton := preload("res://scripts/ui/mic_button.gd")
const Transcript := preload("res://scripts/ui/transcript.gd")
const Attachment := preload("res://scripts/ui/attachment.gd")
const PreviewBox := preload("res://scripts/ui/preview_box.gd")
const AppTheme := preload("res://scripts/ui/app_theme.gd")
const AppWindow := preload("res://scripts/ui/app_window.gd")

const SETUP_SCENE := "res://scenes/setup.tscn"

@onready var _tts = $Tts
@onready var _input: LineEdit = $UI/Root/RightPanel/InputRow/TextInput
@onready var _bar: Node = $UI/Root/BarBg/Bar
@onready var _mic_btn: Button = $UI/Root/BarBg/Bar/Mic/Button

## The microphone is open from the start, so the user can just talk (R-18),
## unless they chose to join muted (R-28).
## Tests must not listen to the room.
var mic_at_start := DisplayServer.get_name() != "headless"

## settings.json location; a var so headless tests can point it at a
## scratch file before the scene enters the tree.
var _settings_path := SettingsPanel.SETTINGS_FILE
## AvatarCatalog.AVATARS index on stage, from the settings.
var _avatar_index: int = AvatarCatalog.DEFAULT_AVATAR

## The services: those the Setup page loaded, else our own (page opened alone).
var _supervisor: Node
var _settings_panel: SettingsPanel
var _settings_window: SettingsWindow
var _audio: AudioDevices
var _windows: WindowPicker
var _mic: MicButton
var _notice: Notice
var _services_down := {}   # name -> true, those the user was told about
var _transcript: Transcript
var _attachment: Attachment
var _preview: PreviewBox     # a dropped image
var _self_view: PreviewBox   # the user's camera
var _full_window := {}       # how it was before sharing made it small (R-27)
var _open_before: Array = [] # and the panels that were open
var _ending := false         # on the way back to the Setup page


func _enter_tree() -> void:
	# Runs before any child _ready so all startup logs land in the file;
	# Log also registers the engine error/warning logger. The default
	# avatar is instantiated here so Visemes/Idle/Framing find ../Avatar
	# in their own _ready.
	_settings_path = SettingsPanel.resolve_path(_settings_path)
	Log.start(SettingsStore.logs_enabled(_settings_path))
	_supervisor = get_tree().root.get_node_or_null(ProcessSupervisor.SHARED)
	if _supervisor == null:
		_supervisor = $Supervisor
	else:
		$Supervisor.free()
	# Settings load before the avatar is built, so the saved one (B-17) is
	# the only rig instantiated. Tests may bring settings of their own.
	if _settings_panel == null:
		_settings_panel = SettingsPanel.new(_settings_path)
	if _supervisor.get_parent() == self:   # not started by the Setup page
		_supervisor.context_length = _settings_panel.settings["context"]["length"]
	_avatar_index = AvatarCatalog.index_for(
		String(_settings_panel.settings["avatar"]))
	AvatarCatalog.instantiate(self, _avatar_index)


func _ready() -> void:
	AppWindow.setup(get_window())
	if _supervisor.get_parent() != self:
		# Last children leave first: the services must stop before this page
		# closes the log.
		_supervisor.get_parent().move_child.call_deferred(_supervisor, -1)
	_transcript = Transcript.new(
		$UI/Root/RightPanel/Conversation/Transcript,
		$UI/Root/RightPanel/Conversation/Save)
	_notice = Notice.new($UI/Root/Notice)
	_transcript.noticed.connect(func(text: String) -> void:
		if not is_open(TRANSCRIPT):
			_notice.show(text))
	_settings_panel.start(self)
	_input.text_submitted.connect(_on_text_submitted)
	$UI/Root/RightPanel/InputRow/Send.pressed.connect(func() -> void:
		_on_text_submitted(_input.text)
		_input.grab_focus())
	_input.text_changed.connect(func(_text: String) -> void:
		_tts.prepare_turn())
	_tts.voice = AvatarCatalog.voice_for(_avatar_index,
		_settings_panel.picked_voice(), _settings_panel.avatar_language())
	Log.log("UI: avatar %s, voice %s" % [
		AvatarCatalog.AVATARS[_avatar_index]["id"], _tts.voice])
	_setup_conversation()
	_settings_window = SettingsWindow.new(_settings_panel, true)
	$UI/Root.add_child(_settings_window)   # last: over everything else
	_settings_window.closed.connect(func() -> void: set_open(SETTINGS, false))
	_tts.set_stt(_settings_panel.settings["stt"])
	_settings_panel.stt_changed.connect(
		func() -> void: _tts.set_stt(_settings_panel.settings["stt"]))
	_tts.set_tools(_settings_panel.tools_opts())
	_settings_panel.tools_changed.connect(
		func() -> void: _tts.set_tools(_settings_panel.tools_opts()))
	_tts.tools_received.connect(_settings_window.servers.show_states)
	_tts.voice_tool.connect(_transcript.on_tool)
	_tts.voice_sources.connect(_transcript.on_sources)
	_settings_panel.vision_changed.connect(_on_vision_changed)
	_settings_panel.conversation_changed.connect(
		func() -> void: _tts.update_options(_voice_opts()))
	_audio = AudioDevices.new(_settings_window.mic_picker,
		_settings_window.speaker_picker, _settings_window.audio_warning,
		_settings_panel)
	_audio.setup()
	for changed: Signal in [_audio.mic_changed, _audio.speaker_changed]:
		changed.connect(func() -> void: _tts.update_options(_voice_opts()))
	_tts.mic_list_received.connect(_on_mic_list)
	_tts.camera_list_received.connect(_on_camera_list)
	_windows = WindowPicker.new(_settings_window.share_picker, _settings_panel,
		_tts)
	_windows.setup()
	_windows.changed.connect(_refresh_bar)
	# Non-fatal (e.g. the webcam gave no picture): shown at the audio
	# settings, not in the conversation, until the user is heard.
	_tts.voice_warning.connect(_set_warning)
	_tts.mic_state_changed.connect(func(_on: bool) -> void: _set_warning(""))
	_preview = PreviewBox.new(SettingsPanel.SCREEN, $UI/Root/PreviewBox, _tts,
		_settings_panel)
	_preview.setup()
	_self_view = PreviewBox.new(SettingsPanel.CAMERA, $UI/Root/SelfView, _tts,
		_settings_panel)
	_self_view.setup()
	_tts.server_connected.connect(_refresh_tiles)
	_tts.server_disconnected.connect(_refresh_tiles)
	# (A CanvasLayer cannot hold a theme, hence the full-rect Root Control.)
	# Viewport stretch is off (window pixels == control pixels), so text and
	# panels keep their size and only the avatar and preview resize.
	$UI/Root.theme = AppTheme.build()
	get_viewport().size_changed.connect(_on_window_resized)
	_setup_bar()
	_queue_reframe()
	# Image attachments (R-20): OS files dropped onto the window.
	_attachment = Attachment.new($UI/Root/RightPanel/AttachmentRow, _tts,
		_preview, _transcript)
	_attachment.setup(get_window())
	_tts.voice_image_used.connect(_attachment.clear)
	get_window().files_dropped.connect(   # its name and Remove are there
		func(_files: PackedStringArray) -> void: set_open(TRANSCRIPT, true))
	_tts.speak_error.connect(
		func(_id: String, msg: String) -> void:
			_transcript.append("", "(!) " + msg))
	_audio.start_playback($VoicePlayer.stream as AudioStreamGenerator)
	_settings_panel.set_shown(SettingsPanel.CAMERA, CallOptions.shows_camera())
	if mic_at_start:
		_join()
	else:
		_tts.update_options(_voice_opts())


## Start the call as chosen on the Setup page (R-28).
func _join() -> void:
	if CallOptions.muted:
		_tts.update_options(_voice_opts())
		_mic.refresh()
	else:
		_open_mic()


func _process(delta: float) -> void:
	_audio.poll(delta)
	_notice.set_status("The microphone is starting, wait a moment to talk"
		if _tts.is_mic_starting() and not _mic.failed() else "")
	_notice.poll(delta)
	_transcript.poll(delta)
	_maybe_do_reframe()


func _exit_tree() -> void:
	if _settings_panel != null:
		_settings_panel.flush_pending()
	if not _ending:   # setup.gd goes on with this run's log
		Log.close_log()


## Write settings now (exit, tests).
func flush_settings() -> void:
	_settings_panel.flush()


# ----------------------------------------------- conversation (R-12, R-18)

func _setup_conversation() -> void:
	_mic = MicButton.new(_bar.get_node("Mic"), _tts)
	_mic.setup()
	_mic_btn.pressed.connect(_on_mic_pressed)
	_tts.voice_asleep.connect(_on_asleep)
	_tts.voice_user_pending.connect(_on_voice_user_pending)
	_tts.voice_user_said.connect(_transcript.on_user_said)
	_tts.voice_reply_part.connect(_transcript.on_reply_part)
	_tts.voice_assistant_said.connect(_transcript.on_reply)
	_tts.voice_interrupted.connect(
		func(_turn: int) -> void: _transcript.append("", "(interrupted)"))
	_tts.voice_failed.connect(_on_voice_failed)
	_tts.server_disconnected.connect(_on_link_lost)
	_supervisor.service_ready.connect(_on_service_ready)


## The conversation box is conversation input (R-18): what is typed goes to
## the model and the avatar speaks the REPLY - the typed line itself is never
## read out. This works with the microphone closed; the backend's per-
## connection conversation session handles it. There is no "read this text"
## path in the UI any more.
func _on_text_submitted(text: String) -> void:
	_input.text = ""
	var image_b64 := ""
	if _attachment.has_image():
		image_b64 = _attachment.read_b64()
		if image_b64.is_empty():
			_attachment.clear()
	if text.strip_edges().is_empty() and image_b64.is_empty():
		return
	Log.log("UI: submitted %d chars, image=%d KB b64"
		% [text.length(), image_b64.length() / 1024])
	var sent: bool = _tts.send_voice_text(text, image_b64)
	if sent:
		# B-7: always echo the typed line immediately, as its own "You:" line.
		_transcript.echo_typed(text)
		_set_warning("")   # about an earlier turn
	else:
		_transcript.append("", "(!) the backend is not reachable - your "
			+ "message was not sent")


## Mute / unmute (R-18): the backend's conversation session, a reply under way
## and the text box go on either way.
func _on_mic_pressed() -> void:
	if _tts.wants_mic() and not _mic.failed():
		Log.log("UI: microphone muted")
		_tts.stop_voice()
		_mic.refresh()
	else:
		_open_mic()


func _open_mic() -> void:
	var opts := _voice_opts()
	Log.log("UI: microphone on (voice=%s llm=%s mic=\"%s\")" % [
		opts["voice"], opts["llm_url"], opts["device"]])
	_mic.problem = ""
	_tts.start_voice(opts)
	_mic.refresh()


## A microphone came or went: one that did not open may work now.
func _on_mic_list(mics: Array) -> void:
	_audio.on_mic_list(mics)
	if _mic.failed():
		_open_mic()


## The last camera was unplugged, or one is there again (R-28).
func _on_camera_list(cameras: Array) -> void:
	CallOptions.has_camera = not cameras.is_empty()
	if not CallOptions.has_camera:
		_settings_panel.set_shown(SettingsPanel.CAMERA, false)
	_refresh_bar()


## Shown at the audio settings and over the avatar; "" = over.
func _set_warning(message: String) -> void:
	_audio.set_mic_warning(message)
	_notice.set_warning(message)


## There is no status display (R-20): what stops working is said once, in the
## conversation.
func _on_link_lost() -> void:
	_on_asleep(false)   # the next session says so again
	_transcript.close_pending()
	_transcript.append("", "(!) the connection to the speech service was "
		+ "lost, reconnecting")
	_mic.refresh()


func _on_service_ready(service: String, ok: bool) -> void:
	var what := "the language model" if service == "llama-server" \
		else "the speech service"
	if ok:
		if _services_down.erase(service):
			_transcript.append("", "(i) %s works again" % what)
		if _mic.failed():
			_open_mic()
	elif not _services_down.has(service):
		_services_down[service] = true
		_transcript.append("", "(!) %s does not work: %s" % [what,
			_supervisor.details.get(service, "see the logs folder")])


## voice_start payload: the backend session takes the voice, mic device,
## system prompt, avatar's name, sampling, speaking speed, VAD and vision options straight from the
## settings (R-12, R-18); the mic device is the this-run picker choice,
## never a stored one (R-21). The LLM URL follows the Supervisor's
## llama-server port (no duplicated constant).
func _voice_opts() -> Dictionary:
	return {
		"voice": _tts.voice,
		"user_language": _settings_panel.user_language(),
		"avatar_language": _settings_panel.avatar_language(),
		"llm_url": "http://127.0.0.1:%d" % _supervisor.LLAMA_PORT,
		"device": _audio.mic_choice,
		"system_prompt": _settings_panel.full_prompt(),
		"avatar_name": _settings_panel.avatar_name(),
		"sampling": (_settings_panel.settings["sampling"] as Dictionary)
			.duplicate(true),
		"context": (_settings_panel.settings["context"] as Dictionary)
			.duplicate(true),
		"speed": _settings_panel.settings["tts"]["speed"],
		"vad": (_settings_panel.settings["vad"] as Dictionary).duplicate(true),
		"wake": _settings_panel.settings["wake"]["enabled"],
		"echo": {"on": _settings_panel.settings["echo"]["enabled"],
			"speaker": _audio.speaker_choice},
		"vision": _settings_panel.vision_opts(),
	}


## R-35: it answers nothing before its name is said, so say which one.
func _on_asleep(asleep: bool) -> void:
	_input.placeholder_text = ("Say \"%s\" to talk, or type a message"
		% _settings_panel.avatar_name()) if asleep else "Type a message"


func _on_voice_user_pending() -> void:
	_set_warning("")   # heard
	_transcript.begin_mic_turn()


func _on_voice_failed(message: String) -> void:
	_transcript.append("", "(!) " + message)
	_mic.on_failed(message)


## The camera or sharing was switched (R-18): a running conversation
## picks it up for its next capture (the values also travel inside every
## voice_start), and the tiles follow.
func _on_vision_changed() -> void:
	if _settings_panel.shows(SettingsPanel.SCREEN) == _full_window.is_empty():
		_set_small(_full_window.is_empty())   # out of the picture first
	_tts.set_vision(_settings_panel.vision_opts())
	_refresh_bar()
	_refresh_tiles()


## Live pictures are only asked for while there is something to show.
func _refresh_tiles() -> void:
	_self_view.tucked = not _full_window.is_empty()
	_tts.set_preview(_settings_panel.shows(SettingsPanel.CAMERA)
		and not _self_view.tucked and _tts.is_connected_to_server())
	_preview.refresh()
	_self_view.refresh()


# ------------------------------------- call bar, transcript, settings (R-20)

## What a bar button opens, and the nodes each is made of.
const SETTINGS := ["SettingsWindow"]
const TRANSCRIPT := ["RightPanelBg", "RightBorderBg", "RightPanel",
	"TranscriptGrip"]
const PANEL_PAD := 12.0
## The transcript gets no more of the window than this: the avatar needs room.
const TRANSCRIPT_SHARE := 0.6
const TILE_MARGIN := 12.0


func _setup_bar() -> void:
	_bar.get_node("Camera/Button").pressed.connect(_toggle_source.bind(SettingsPanel.CAMERA))
	_bar.get_node("Share/Button").pressed.connect(_toggle_source.bind(SettingsPanel.SCREEN))
	_bar.get_node("Transcript/Button").pressed.connect(
		func() -> void: set_open(TRANSCRIPT, not is_open(TRANSCRIPT)))
	_bar.get_node("Settings/Button").pressed.connect(
		func() -> void: set_open(SETTINGS, not is_open(SETTINGS)))
	CallBar.look(_bar.get_node("End"), "End call",
		preload("res://assets/icons/end_call.svg"), CallBar.OFF,
		"Ends the call and goes back to the Setup page. The models stay loaded")
	_bar.get_node("End/Button").pressed.connect(_on_end)
	$UI/Root/TranscriptGrip.dragged.connect(_on_transcript_dragged)
	_fit_panels()
	$UI/Root/PreviewBox.visibility_changed.connect(_place_stage)
	$UI/Root/SelfView.visibility_changed.connect(_place_stage)
	_place_stage()
	set_open(TRANSCRIPT, true)   # also draws the buttons


## Back to the Setup page, with the microphone, camera and name as they are
## now. The services belong to neither page, so the next call starts at once.
func _on_end() -> void:
	if _ending:
		return
	Log.log("UI: call ended")
	_ending = true
	_bar.get_node("End/Button").disabled = true
	CallOptions.muted = not _tts.wants_mic()
	if CallOptions.has_camera:
		CallOptions.camera_on = _settings_panel.shows(SettingsPanel.CAMERA)
	_settings_panel.flush()   # Setup reads the name from the file
	_tts.stop_and_clear()
	_tts.cancel_turn()
	_tts.stop_voice()
	_settings_panel.set_shown(SettingsPanel.SCREEN, false)
	# The camera stays on: Setup goes on with it. Two frames, so that what was
	# sent above still leaves.
	await get_tree().process_frame
	await get_tree().process_frame
	get_tree().change_scene_to_file(SETUP_SCENE)


func _toggle_source(source: String) -> void:
	_settings_panel.set_shown(source, not _settings_panel.shows(source))


## Sharing shares the whole monitor the app is on, or a window the user wants
## to look at meanwhile, so the app becomes a small
## window in its corner: the avatar, Mute and Stop sharing (R-27).
func _set_small(small: bool) -> void:
	var win := get_window()
	if small:
		_settings_panel.share_area = AppWindow.monitor_area(win)
		_open_before = [SETTINGS, TRANSCRIPT].filter(is_open)
		_full_window = AppWindow.shrink(win)
	else:
		AppWindow.grow(win, _full_window)
		_full_window = {}
	for panel in _open_before:
		_show_panel(panel, not small)
	for item in ["Camera", "Transcript", "Settings", "End"]:
		_bar.get_node(item).visible = not small
	Log.log("UI: %s, window %s at %s" % [
		"sharing the " + _settings_panel.vision_summary(SettingsPanel.SCREEN)
		if small else "sharing stopped", win.size, win.position])
	_on_window_resized()


func _show_panel(panel: Array, open: bool) -> void:
	for node in panel:
		$UI/Root.get_node(node).visible = open


func is_open(panel: Array) -> bool:
	return ($UI/Root.get_node(panel[0]) as Control).visible


func set_open(panel: Array, open: bool) -> void:
	if open == is_open(panel) or not _full_window.is_empty():
		return
	_show_panel(panel, open)
	Log.log("UI: %s %s" % ["settings" if panel == SETTINGS else "transcript",
		"opened" if open else "closed"])
	if open and panel == TRANSCRIPT:
		_input.grab_focus()
	_refresh_bar()
	_place_stage()
	_do_reframe()


## The transcript as wide as the user made it, if this window has the room, and
## the settings in the middle above the bar.
func _fit_panels() -> void:
	if not _full_window.is_empty():
		return   # neither is in the small window
	var size := get_viewport().get_visible_rect().size
	var least: int = SettingsStore.RANGES["ui"]["transcript_width"][0]
	var width := roundf(clampf(_settings_panel.settings["ui"]["transcript_width"],
		least, maxf(least, size.x * TRANSCRIPT_SHARE)))
	$UI/Root/RightPanelBg.offset_left = -width
	$UI/Root/RightBorderBg.offset_left = -width
	$UI/Root/RightBorderBg.offset_right = 1.0 - width
	$UI/Root/RightPanel.offset_left = PANEL_PAD - width
	var grip := $UI/Root/TranscriptGrip as Control
	grip.offset_left = -width - 4.0
	grip.offset_right = 4.0 - width
	_settings_window.place(Rect2(Vector2.ZERO,
		Vector2(size.x, size.y - ($UI/Root/BarBg as Control).size.y)))


func _on_transcript_dragged(x: float) -> void:
	var size := get_viewport().get_visible_rect().size
	var limits: Array = SettingsStore.RANGES["ui"]["transcript_width"]
	_settings_panel.set_transcript_width(roundi(clampf(size.x - x, limits[0],
		clampf(size.x * TRANSCRIPT_SHARE, limits[0], limits[1]))))
	_fit_panels()
	_place_stage()
	_queue_reframe()


func _refresh_bar() -> void:
	var sharing := _settings_panel.shows(SettingsPanel.SCREEN)
	var camera := _settings_panel.shows(SettingsPanel.CAMERA)
	CallBar.look_camera(_bar.get_node("Camera"), camera,
		"Your camera is on. The avatar is shown pictures while you "
		+ "speak, and with a message you type. Click to turn it off" if camera
		else "Your camera is off. Click to let the avatar see you")
	var share := preload("res://assets/icons/share.svg")
	var window := String(SettingsPanel.shared_window.get("name", ""))
	if sharing:
		CallBar.look(_bar.get_node("Share"), "Stop sharing", share, CallBar.ON,
			("The avatar is shown this whole monitor, without this window, "
			if window.is_empty() else "The avatar is shown only \"%s\" "
			% window) + "while you speak. Click to stop")
	elif not window.is_empty():
		CallBar.look(_bar.get_node("Share"), "Share window", share,
			CallBar.OFF, "Let the avatar see only \"%s\". The call becomes a "
			% window + "small window meanwhile. Settings, General: share "
			+ "something else")
	else:
		CallBar.look(_bar.get_node("Share"), "Share screen", share,
			CallBar.OFF, "Let the avatar see this whole monitor. The call "
			+ "becomes a small window meanwhile. Settings, General: share one "
			+ "window instead")
	CallBar.look(_bar.get_node("Transcript"), "Transcript",
		preload("res://assets/icons/transcript.svg"),
		CallBar.ON if is_open(TRANSCRIPT) else CallBar.NORMAL,
		"The conversation in writing, and a box to type in")
	CallBar.look(_bar.get_node("Settings"), "Settings",
		preload("res://assets/icons/settings.svg"),
		CallBar.ON if is_open(SETTINGS) else CallBar.NORMAL,
		"Your name, location, language, microphone and speakers, what to share, and the settings "
		+ "of each model")


## What the transcript and the bar leave free of the window.
func stage_rect() -> Rect2:
	var size := get_viewport().get_visible_rect().size
	var right := ($UI/Root/RightPanelBg as Control).size.x \
		if is_open(TRANSCRIPT) else 0.0
	return Rect2(0.0, 0.0, size.x - right,
		size.y - ($UI/Root/BarBg as Control).size.y)


## The user's camera sits in the bottom right corner of the stage, where it is
## never on the face, a dropped image above it or in its place; the notice
## stands beside them above the bar.
func _place_stage() -> void:
	var stage := stage_rect()
	var corner := stage.end - Vector2.ONE * TILE_MARGIN
	var right := stage.end.x
	for tile: Control in [$UI/Root/SelfView, $UI/Root/PreviewBox]:
		var width := minf(stage.size.x * 0.34, 560.0) \
			if tile.name == "SelfView" else minf(stage.size.x * 0.28, 280.0)
		tile.size = Vector2(width, width * 9.0 / 16.0)
		tile.position = corner - tile.size
		if tile.visible:
			corner.y = tile.position.y - TILE_MARGIN
			right = minf(right, tile.position.x)
	var notice := $UI/Root/Notice as Control
	notice.offset_left = stage.position.x + TILE_MARGIN
	notice.offset_right = right - TILE_MARGIN


func _on_window_resized() -> void:
	_fit_panels()
	_place_stage()
	_queue_reframe()


# --------------------------------------------------------- framing (C.3, B-21)

## The avatar fills what the transcript and the bar leave free.
var _reframe_due_ms := -1
const REFRAME_DEBOUNCE_MS := 100

## Debounced reframe scheduling (B-21): dragging the window fires `resized`
## once per pixel and AvatarFraming.reframe() logs a line every time, which
## flooded the log. One reframe runs REFRAME_DEBOUNCE_MS after the last
## change. _do_reframe itself stays immediate so tests can force it.
func _queue_reframe() -> void:
	_reframe_due_ms = Time.get_ticks_msec() + REFRAME_DEBOUNCE_MS


func _maybe_do_reframe() -> void:
	if _reframe_due_ms < 0 or Time.get_ticks_msec() < _reframe_due_ms:
		return
	_reframe_due_ms = -1
	_do_reframe()


func _do_reframe() -> void:
	var cam := $Camera3D as AvatarFraming
	var size := get_viewport().get_visible_rect().size
	var stage := stage_rect()
	cam.occluded_left_px = stage.position.x
	cam.occluded_right_px = size.x - stage.end.x
	cam.occluded_top_px = 0.0
	cam.occluded_bottom_px = size.y - stage.end.y
	cam.reframe()
