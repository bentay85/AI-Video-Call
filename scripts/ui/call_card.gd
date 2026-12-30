extends PanelContainer
## "User Settings" on the Setup page (R-28): microphone and camera on or off,
## which camera, microphone and speakers, and the user's own picture, before
## the call starts. The Chat page goes on with all of it.
##
## The lists of devices and the picture come from the backend, which runs without
## its models for this: link_up() once it does, load_models() when nothing is
## missing, leave() before the Chat page opens its own link.

signal models_state_changed(state: String, message: String)
signal models_checked(speech: String, llm: String)
signal tools_received(servers: Array)
signal places_received(places: Dictionary)

const AudioDevices := preload("res://scripts/ui/audio_devices.gd")
const AvatarCard := preload("res://scripts/ui/avatar_card.gd")
const CameraPicker := preload("res://scripts/ui/camera_picker.gd")
const CallBar := preload("res://scripts/ui/call_bar.gd")
const CallOptions := preload("res://scripts/ui/call_options.gd")
const MicButton := preload("res://scripts/ui/mic_button.gd")
const PreviewBox := preload("res://scripts/ui/preview_box.gd")
const SettingsPanel := preload("res://scripts/ui/settings_panel.gd")
const Log := preload("res://scripts/log.gd")

var _tts := TtsClient.new()
var _settings := SettingsPanel.new(
	SettingsPanel.resolve_path(SettingsPanel.SETTINGS_FILE))
var _audio: AudioDevices
var _cameras: CameraPicker
var _self_view: PreviewBox
var _listed := false   # the backend has said which cameras there are

@onready var _mic: Node = $Lines/Row/Buttons/Mic
@onready var _camera: Node = $Lines/Row/Buttons/Camera


func _ready() -> void:
	_tts.player_path = ^"../VoicePlayer"
	_audio = AudioDevices.new($Lines/Row/Devices/InputRow/MicPicker,
		$Lines/Row/Devices/OutputRow/SpeakerPicker, $Lines/AudioWarning,
		_settings)
	_audio.setup()
	_tts.mic_list_received.connect(_audio.on_mic_list)
	_tts.voice_warning.connect(_audio.set_mic_warning)
	_cameras = CameraPicker.new($Lines/Row/Devices/CameraRow/CameraPicker,
		_settings)
	_cameras.setup()
	_cameras.changed.connect(_refresh)
	_tts.camera_list_received.connect(_on_camera_list)
	_self_view = PreviewBox.new(SettingsPanel.CAMERA, $Lines/Row/Tile/SelfView,
		_tts, _settings)
	_self_view.offline_text = "Starting the camera..."
	_tts.models_state_changed.connect(models_state_changed.emit)
	_tts.places_received.connect(places_received.emit)
	_tts.tools_received.connect(tools_received.emit)
	_tts.models_checked.connect(models_checked.emit)
	_tts.set_stt(_settings.settings["stt"])
	_settings.stt_changed.connect(
		func() -> void: _tts.set_stt(_settings.settings["stt"]))
	_tts.set_tools(_settings.tools_opts())
	_settings.tools_changed.connect(
		func() -> void: _tts.set_tools(_settings.tools_opts()))
	_self_view.setup()
	_settings.bind_name($Lines/Row/Devices/NameRow/NameEdit)
	_settings.bind_location($Lines/Row/Devices/LocationRow/LocationEdit)
	_settings.bind_user_language($Lines/Row/Devices/LanguageRow/LanguagePicker)
	_tts.server_connected.connect(_refresh)
	_tts.server_disconnected.connect(func() -> void:
		_listed = false
		_refresh())
	_mic.get_node("Button").pressed.connect(func() -> void:
		CallOptions.muted = not CallOptions.muted
		Log.log("Setup: join the call %s"
			% ("muted" if CallOptions.muted else "unmuted"))
		_refresh())
	_camera.get_node("Button").pressed.connect(func() -> void:
		CallOptions.camera_on = not CallOptions.camera_on
		Log.log("Setup: join the call with the camera %s"
			% ("on" if CallOptions.camera_on else "off"))
		_refresh())
	_refresh()


func _process(delta: float) -> void:
	_audio.poll(delta)


func _exit_tree() -> void:
	if not _tts.is_inside_tree():
		_tts.free()


## The avatar's card shares the settings and the link of this one.
func share_with(card: AvatarCard) -> void:
	card.setup(_settings, _tts)


## The page's one copy, also for the settings window.
func settings() -> SettingsPanel:
	return _settings


## In a column of its own the picture is on top and big; across a narrow
## window everything stands side by side.
func set_column(on: bool) -> void:
	$Lines/Row.vertical = on
	$Lines/Row/Tile.custom_minimum_size = Vector2(332, 187) if on \
		else Vector2(172, 97)


func link_up() -> void:
	if not _tts.is_inside_tree():
		add_child(_tts)


func load_models() -> void:
	_tts.load_models()


func ask_places(llm_port: int) -> void:
	_tts.ask_places(llm_port)


func check_models(llm_port: int) -> void:
	_tts.check_models(llm_port)


func drop_models() -> void:
	_tts.drop_models()


## Why there is no camera and no list of devices; "" = there are.
func set_problem(text: String) -> void:
	_self_view.offline_text = text if text != "" else "Starting the camera..."
	_self_view.refresh()


## Close the link. The backend keeps the camera open for the Chat page, which
## goes on with it.
func leave() -> void:
	set_process(false)
	if _tts.is_inside_tree():
		remove_child(_tts)


func _on_camera_list(cameras: Array) -> void:
	CallOptions.has_camera = not cameras.is_empty()
	_listed = true
	_cameras.on_camera_list(cameras)
	_refresh()


## Not before the cameras are listed: only then it is sure which one to open.
func _wants_picture() -> bool:
	return CallOptions.shows_camera() and _listed


func _refresh() -> void:
	if CallOptions.muted:
		CallBar.look(_mic, "Unmute", MicButton.ICON_OFF, CallBar.OFF,
			"You join the call muted. Click to join with the microphone on")
	else:
		CallBar.look(_mic, "Mute", MicButton.ICON_ON, CallBar.ON,
			"The microphone is on when the call starts. Click to join muted")
	var camera := CallOptions.shows_camera()
	CallBar.look_camera(_camera, camera,
		"The avatar can see you when the call starts. Click to turn the "
		+ "camera off" if camera
		else "Your camera is off when the call starts. Click to turn it on")
	_settings.set_shown(SettingsPanel.CAMERA, camera)
	_tts.set_vision(_settings.vision_opts())
	_tts.set_preview(_wants_picture() and _tts.is_connected_to_server())
	_self_view.refresh()
