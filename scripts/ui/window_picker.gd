extends RefCounted
## What Share screen shares (R-27): the whole monitor the app is on, or one
## window. The backend lists the windows; they come and go all the time, so it
## is asked again every POLL_S while the settings are open. The choice holds
## for this run and is never stored: a window has no lasting name.
##
## Owned by chat.gd; the picker stands on the General page of the settings.

## Something else is to be shared from now on.
signal changed()

const SettingsPanel := preload("res://scripts/ui/settings_panel.gd")
const POLL_S := 2.0
const WHOLE := "Whole screen"
const MAX_TITLE := 60   # the list is as wide as its longest line

var _picker: OptionButton
var _settings: SettingsPanel
var _tts: Node
var _timer := Timer.new()


func _init(picker: OptionButton, settings: SettingsPanel, tts: Node) -> void:
	_picker = picker
	_settings = settings
	_tts = tts


func setup() -> void:
	_timer.wait_time = POLL_S
	_timer.timeout.connect(ask)
	_picker.add_child(_timer)
	_picker.item_selected.connect(on_selected)
	_picker.visibility_changed.connect(_on_visibility)
	_tts.window_list_received.connect(on_window_list)
	on_window_list([])
	_on_visibility()


func ask() -> void:
	if not _picker.get_popup().visible:
		_tts.ask_windows()


## `windows`: [{id, name, app, minimised}, ...]
func on_window_list(windows: Array) -> void:
	if _picker.get_popup().visible:
		return   # the list must not change under the mouse
	var chosen: Dictionary = SettingsPanel.shared_window
	_picker.clear()
	_add(WHOLE, {}, "The whole monitor this app is on")
	for window: Dictionary in windows:
		var name := String(window.get("name", ""))
		var id := int(window.get("id", 0))
		var minimised := bool(window.get("minimised", false))
		_add(name.left(MAX_TITLE) + (" (minimised)" if minimised else ""),
			{"id": id, "name": name, "app": String(window.get("app", ""))},
			"%s\n%s%s" % [name, window.get("app", ""),
				"\nThe avatar cannot see it while it is minimised"
				if minimised else ""])
		if id == int(chosen.get("id", 0)):
			_picker.selected = _picker.item_count - 1
	if not chosen.is_empty() and _picker.selected == 0:
		# Not back to the whole screen: the user did not choose to show that.
		_add("%s (closed)" % String(chosen["name"]).left(MAX_TITLE), chosen,
			"This window was closed. Choose what to share instead")
		_picker.selected = _picker.item_count - 1


func on_selected(item: int) -> void:
	var window: Dictionary = _picker.get_item_metadata(item)
	if window == SettingsPanel.shared_window:
		return
	SettingsPanel.shared_window = window
	SettingsPanel.log_settings("to share -> %s"
		% _settings.vision_summary(SettingsPanel.SCREEN))
	changed.emit()


func _add(text: String, window: Dictionary, tip: String) -> void:
	_picker.add_item(text)
	var i := _picker.item_count - 1
	_picker.set_item_metadata(i, window)
	_picker.set_item_tooltip(i, tip)


func _on_visibility() -> void:
	if _picker.is_visible_in_tree():
		ask()
		_timer.start()
	else:
		_timer.stop()
