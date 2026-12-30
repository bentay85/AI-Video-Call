extends RefCounted
## The camera dropdown on the Setup page (R-28). The backend lists the cameras,
## when it is reached and whenever one comes or goes. The choice is stored as
## the number the backend opens it by and as its name, which counts: numbers
## shift when another camera is unplugged.
##
## Owned by call_card.gd.

## Another camera is wanted now: picked, or the picked one is gone.
signal changed()

const SettingsPanel := preload("res://scripts/ui/settings_panel.gd")

var _picker: OptionButton
var _settings: SettingsPanel


func _init(picker: OptionButton, settings: SettingsPanel) -> void:
	_picker = picker
	_settings = settings


func setup() -> void:
	_say("Looking for cameras...")
	_picker.item_selected.connect(on_selected)


## `cameras`: [{index, name}, ...]
func on_camera_list(cameras: Array) -> void:
	if cameras.is_empty():
		_say("No camera found")
		return
	_picker.clear()
	_picker.disabled = false
	for camera: Dictionary in cameras:
		var name := String(camera.get("name", ""))
		_picker.add_item(name)
		var i := _picker.item_count - 1
		_picker.set_item_metadata(i, int(camera.get("index", 0)))
		_picker.set_item_tooltip(i, name)
	_picker.selected = _find()
	if _settings.device("camera").is_empty():
		_settings.set_device("camera", _picker.get_item_text(_picker.selected))
	_use(_picker.selected)


func on_selected(item: int) -> void:
	_settings.set_device("camera", _picker.get_item_text(item))
	_use(item)


## The camera with the stored name (of two alike, the one with the stored
## number), else the first one. Older settings have the number only.
func _find() -> int:
	var choice := _settings.device("camera")
	var by_number := -1
	var by_name := -1
	for i in _picker.item_count:
		if _picker.get_item_metadata(i) == int(_settings.settings["vision"]["camera"]):
			by_number = i
		if by_name < 0 and _picker.get_item_text(i) == choice:
			by_name = i
	if by_number >= 0 and (choice.is_empty()
			or _picker.get_item_text(by_number) == choice):
		return by_number
	return maxi(by_name, 0)


func _use(item: int) -> void:
	var index: int = _picker.get_item_metadata(item)
	if index == int(_settings.settings["vision"]["camera"]):
		return
	_settings.set_camera(index)
	SettingsPanel.log_settings("camera -> %d \"%s\""
		% [index, _picker.get_item_text(item)])
	changed.emit()


func _say(text: String) -> void:
	_picker.clear()
	_picker.add_item(text)
	_picker.selected = 0
	_picker.disabled = true
