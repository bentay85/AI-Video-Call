extends SceneTree
# Headless test for the camera dropdown on the Setup page (R-28): the list from
# the backend, what is stored, and cameras that come and go, which shifts the
# numbers the backend opens them by. No camera is opened.
# Run: Godot --headless --path . --script res://tests/godot/test_camera_picker.gd

const CameraPicker := preload("res://scripts/ui/camera_picker.gd")
const SettingsPanel := preload("res://scripts/ui/settings_panel.gd")

var _failures := 0
var _changes := 0
var _settings: SettingsPanel
var _button: OptionButton
var _picker: CameraPicker

func _initialize() -> void:
	_new_page(0)
	_expect(_button.disabled and _button.text.contains("Looking"),
		"before the backend answers: %s" % _button.text)
	_picker.on_camera_list([])
	_expect(_button.disabled and _button.text == "No camera found",
		"without a camera")
	_picker.on_camera_list(_cameras(["Front", "Desk"]))
	_expect(not _button.disabled and _button.item_count == 2
		and _button.text == "Front" and _changes == 0, "the first one is used")
	_button.select(1)
	_button.item_selected.emit(1)
	_expect(_index() == 1 and _changes == 1, "another one is picked")
	_expect(_settings.vision_opts()["camera"] == 1, "the backend is told")

	_picker.on_camera_list(_cameras(["Desk"]))
	_expect(_button.text == "Desk" and _index() == 0 and _changes == 2,
		"the first one is unplugged: the same camera has another number")
	_picker.on_camera_list(_cameras(["Front", "Desk"]))
	_expect(_button.text == "Desk" and _index() == 1, "and back")
	_picker.on_camera_list(_cameras(["Front"]))
	_expect(_button.text == "Front" and _index() == 0,
		"the picked one is unplugged: another takes over")
	_picker.on_camera_list(_cameras(["Front", "Desk"]))
	_expect(_button.text == "Desk" and _index() == 1,
		"until it is plugged in again")

	_new_page(1, "Desk")   # after a call
	_picker.on_camera_list(_cameras(["Front", "Desk"]))
	_expect(_button.text == "Desk" and _changes == 0, "a call keeps the choice")
	_new_page(1, "Front")   # the next start: the name counts
	_picker.on_camera_list(_cameras(["Front", "Desk"]))
	_expect(_button.text == "Front" and _index() == 0, "found by its name")
	_new_page(1, "Gone")
	_picker.on_camera_list(_cameras(["Front", "Desk"]))
	_expect(_button.text == "Front" and _index() == 0
		and _settings.device("camera") == "Gone",
		"R-21: not connected: the first one, and the choice is kept")
	_new_page(1, "")   # settings of an older version
	_picker.on_camera_list(_cameras(["Same", "Same"]))
	_expect(_button.selected == 1 and _changes == 0,
		"the stored number counts, also with two of the same name")
	_button.free()
	print("TEST: camera picker %s" % ("OK" if _failures == 0
		else "FAIL (%d)" % _failures))
	quit(0 if _failures == 0 else 1)

func _new_page(stored: int, name := "") -> void:
	if _button != null:
		_button.free()
	_changes = 0
	_settings = SettingsPanel.new("")
	_settings.set_camera(stored)
	_settings.set_device("camera", name)
	_button = OptionButton.new()
	_picker = CameraPicker.new(_button, _settings)
	_picker.changed.connect(func() -> void: _changes += 1)
	_picker.setup()

func _cameras(names: Array) -> Array:
	return range(names.size()).map(func(i: int) -> Dictionary:
		return {"index": float(i), "name": names[i]})   # as JSON gives it

func _index() -> int:
	return _settings.settings["vision"]["camera"]

func _expect(ok: bool, what: String) -> void:
	print(("TEST OK (%s)" if ok else "TEST FAIL (%s)") % what)
	if not ok:
		_failures += 1
