extends VBoxContainer
## The page Advanced of the settings (R-38), on the Setup page only: which
## llama.cpp, Python packages and language model are used. The Setup page does
## what is chosen here once the settings close (setup.gd).

signal wanted(id: String)   # download the newest version

const SettingsPanel := preload("res://scripts/ui/settings_panel.gd")
const Newest := preload("res://scripts/setup/newest.gd")
const Requirements := preload("res://scripts/setup/requirements.gd")

const KEYS := {Newest.LLAMA: "llama", Newest.PYTHON: "python"}
const LABEL_WIDTH := 170

var pickers := {}   # Newest id or "model" -> OptionButton
var buttons := {}   # Newest id -> Button
var note := Label.new()

var _settings: SettingsPanel
var _rows := VBoxContainer.new()
var _warning := Label.new()
var _root := ""
var _busy := false


func _init(settings: SettingsPanel) -> void:
	_settings = settings
	name = "Advanced"
	add_theme_constant_override("separation", 8)
	_rows.add_theme_constant_override("separation", 8)
	add_child(_rows)
	_add_engine(Newest.LLAMA, "Runs the language model. New versions support "
		+ "more models and can be faster, or break something")
	_add_engine(Newest.PYTHON, "Voice, speech-to-text, microphone and the "
		+ "rest. CUDA and ONNX Runtime stay as they are: newer ones need "
		+ "CUDA 13")
	var picker := OptionButton.new()
	pickers["model"] = picker
	picker.item_selected.connect(func(i: int) -> void:
		_settings.set_value("advanced", "model", picker.get_item_metadata(i))
		_warn())
	_add_row("Language model", "Put another one into a folder of its own in "
		+ "the folder \"models\": a GGUF file for llama.cpp, and beside it its "
		+ "picture encoder (mmproj...gguf). The settings of Qwen4 count for it, "
		+ "too", [picker])
	for label: Label in [_warning, note]:
		label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		label.custom_minimum_size.x = 300
		_rows.add_child(label)
	_warning.add_theme_color_override("font_color", Color(0.95, 0.80, 0.15))
	note.theme_type_variation = "Dim"
	note.mouse_filter = MOUSE_FILTER_PASS
	_settings.engines_changed.connect(refresh)


## `root`: where bin/, backend/ and models/ are.
func use_root(root: String) -> void:
	_root = root
	refresh()


## While something is downloaded nothing can be changed.
func set_busy(on: bool, text := "") -> void:
	_busy = on
	if text != "":
		note.text = text
	for control: Control in pickers.values() + buttons.values():
		control.set("disabled", on)


## Look at the disk again and show what is stored.
func refresh() -> void:
	_rows.visible = _settings.settings["advanced"]["enabled"]
	if not _rows.visible or _root == "":
		return
	for id: String in KEYS:
		var picker: OptionButton = pickers[id]
		var build := Newest.build(id, _root)
		picker.clear()
		picker.add_item("Tested version")
		if build != "":
			picker.add_item("Newest: %s" % build)
			if _settings.settings["advanced"][KEYS[id]]:
				picker.select(1)
	var changed := Newest.changes(_root) \
		if Newest.build(Newest.PYTHON, _root) != "" else PackedStringArray()
	pickers[Newest.PYTHON].tooltip_text = "Newest:\n" + "\n".join(changed) \
		if not changed.is_empty() else ""
	var models: OptionButton = pickers["model"]
	models.clear()
	models.add_item("Tested: Qwen4-35B-A3B")
	models.set_item_metadata(0, "")
	for model in Newest.models(_root):
		if model["path"] == ProcessSupervisor.LLM_MODEL:
			continue
		models.add_item(model["name"])
		var i := models.item_count - 1
		models.set_item_metadata(i, model["path"])
		models.set_item_tooltip(i, model["path"])
		if model["mmproj"] == "":
			models.set_item_disabled(i, true)
			models.set_item_text(i, model["name"] + " (cannot see)")
			models.set_item_tooltip(i, "Its picture encoder is missing: a "
				+ "file mmproj...gguf in the same folder")
		elif _settings.settings["advanced"]["model"] == model["path"]:
			models.select(i)
	_warn()


func _warn() -> void:
	_warning.visible = false
	var path: String = _settings.settings["advanced"]["model"]
	for model in Newest.models(_root) if path != "" else []:
		if model["path"] == path:
			var card := int(Requirements.nvidia_smi("memory.total")[0])
			_warning.visible = card > 0 \
				and int(model["mib"]) + Newest.OTHERS_MIB > card
			_warning.text = ("This model may not fit: it takes %.1f GB, and %.1f "
				+ "GB are free for it beside the other models") % [
				model["mib"] / 1024.0, (card - Newest.OTHERS_MIB) / 1024.0]


func _add_engine(id: String, tip: String) -> void:
	var picker := OptionButton.new()
	pickers[id] = picker
	picker.item_selected.connect(func(i: int) -> void:
		_settings.set_value("advanced", KEYS[id], i == 1))
	var button := Button.new()
	button.text = "Get the newest"
	button.tooltip_text = "Downloads it beside the tested version and tries it " \
		+ "out. If it does not work, the tested one is used again"
	button.custom_minimum_size = Vector2(120, 28)
	button.pressed.connect(func() -> void: wanted.emit(id))
	buttons[id] = button
	_add_row(Newest.NAMES[id], tip, [picker, button])


func _add_row(text: String, tip: String, controls: Array) -> void:
	var row := HBoxContainer.new()
	row.add_theme_constant_override("separation", 10)
	var label := Label.new()
	label.text = text
	label.custom_minimum_size.x = LABEL_WIDTH
	label.mouse_filter = MOUSE_FILTER_PASS
	label.tooltip_text = tip
	row.add_child(label)
	for control: Control in controls:
		if control is OptionButton:
			control.clip_text = true
			control.fit_to_longest_item = false
			control.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
			control.custom_minimum_size = Vector2(130, 28)
			control.size_flags_horizontal = SIZE_EXPAND_FILL
		row.add_child(control)
	_rows.add_child(row)
