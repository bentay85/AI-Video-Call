extends PanelContainer
## "Avatar" on the Setup page (R-16): name, gender and voice. All are fixed for
## the whole call; the Chat page takes them from the settings when it opens.

const AvatarCatalog := preload("res://scripts/avatar_catalog.gd")
const SettingsPanel := preload("res://scripts/ui/settings_panel.gd")
const VoicePicker := preload("res://scripts/ui/voice_picker.gd")
const Log := preload("res://scripts/log.gd")

var _settings: SettingsPanel
var _voices: VoicePicker

@onready var _gender: OptionButton = $Lines/GenderRow/GenderPicker
@onready var _name: LineEdit = $Lines/NameRow/NameEdit


## `settings` is the page's one copy: two would overwrite each other's file.
func setup(settings: SettingsPanel, tts: TtsClient) -> void:
	_settings = settings
	for entry in AvatarCatalog.AVATARS:
		_gender.add_item(String(entry["label"]))
	_gender.selected = _index()
	_name.max_length = SettingsPanel.MAX_NAME
	_show_name()
	_name.text_changed.connect(_settings.set_avatar_name)
	_name.focus_exited.connect(func() -> void:
		Log.log("Setup: the avatar is called %s" % _settings.avatar_name())
		_show_name())   # an emptied field stands for the default
	_gender.item_selected.connect(select_avatar)
	_voices = VoicePicker.new($Lines/VoiceRow/VoicePicker, _settings)
	_voices.setup()
	tts.voice_list_received.connect(_voices.on_voice_list)


## AvatarCatalog.AVATARS index.
func select_avatar(index: int) -> void:
	if index == _index():
		return
	Log.log("Setup: avatar -> %s" % AvatarCatalog.AVATARS[index]["id"])
	_settings.put("avatar", String(AvatarCatalog.AVATARS[index]["id"]))
	_show_name()        # each has its own
	_voices.refresh()   # those of its gender


func _show_name() -> void:
	_name.placeholder_text = _settings.default_avatar_name()
	_name.text = _settings.avatar_name()


func _index() -> int:
	return AvatarCatalog.index_for(String(_settings.settings["avatar"]))
