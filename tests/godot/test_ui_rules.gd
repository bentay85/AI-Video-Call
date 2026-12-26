extends SceneTree
# Headless test for the UI rules in REQUIREMENTS.md that no feature test
# owns: project setup (R-1), every setting explained in its tooltip and no
# status text line (R-20), no control on top of another or cut off, at the
# minimum window size too (R-20, R-21), device names and the Bluetooth
# mic/speaker warning (R-12).
# Run: Godot --headless --path . --script res://tests/godot/test_ui_rules.gd

const AudioDevices := preload("res://scripts/ui/audio_devices.gd")
const AppWindow := preload("res://scripts/ui/app_window.gd")
const BT_MIC := "Headset (EarFun Air Pro 4)"
const BT_OUT := "Headphones (EarFun Air Pro 4)"

var _main: Node
var _failures := 0
var _frames := 0
# window size and the page of the settings that is open
var _steps := [[AppWindow.MIN_SIZE, "general"], [AppWindow.MIN_SIZE, "qwen"],
	[AppWindow.MIN_SIZE, "silero"], [Vector2i(1280, 1392), "qwen"],
	[Vector2i(1280, 1392), "nemotron"], [Vector2i(2560, 1440), "kokoro"]]

func _initialize() -> void:
	_main = load("res://scenes/chat.tscn").instantiate()
	var sup := _main.get_node("Supervisor")
	sup.start_backend = false
	sup.start_llama = false
	root.add_child(_main)

func _process(_delta: float) -> bool:
	_frames += 1
	if _frames == 2:
		_check_project()
		_check_tooltips()
		_check_audio_warning()
		_make_tallest()
	# every size gets a few frames for the containers to settle
	if _frames >= 5 and _frames % 5 == 0:
		var i := _frames / 5 - 1
		if i > 0:
			_check_controls(_steps[i - 1][0], _steps[i - 1][1])
		if i < _steps.size():
			root.size = _steps[i][0]
			_main._settings_window.open_page(_steps[i][1])
			return false
		print("TEST: ui rules %s" % ("OK" if _failures == 0
			else "FAIL (%d)" % _failures))
		_main.free()
		quit(0 if _failures == 0 else 1)
		return true
	return false

func _check_project() -> void:
	_expect(Engine.get_version_info()["hex"] >= 0x040700, "Godot 4.7 or newer")
	_expect(ProjectSettings.get_setting(
		"rendering/renderer/rendering_method") == "forward_plus", "Forward+")
	_expect(ProjectSettings.get_setting(
		"rendering/rendering_device/driver.windows") == "d3d12", "d3d12")
	_expect(ProjectSettings.get_setting(
		"display/window/stretch/mode") == "disabled", "stretch is disabled")
	_expect(_main.get_node("UI/Root").theme.default_font_size == 13,
		"the UI font is 13 px")

func _check_tooltips() -> void:
	for page: Node in _main._settings_window.pages.values():
		for c in _leaves(page, true):
			_expect(_explained(c), "%s on %s has a tooltip" % [
				c.text if c is Label else c.get_class(), page.name])
	for tab: Button in _main._settings_window.tabs.values():
		_expect(_explained(tab), "%s has a tooltip" % tab.text)
	for item in _main.get_node("UI/Root/BarBg/Bar").get_children():
		_expect(not item.get_node("Button").tooltip_text.is_empty()
			and item.get_node("Button").icon != null
			and not item.get_node("Label").text.is_empty(),
			"%s has an icon, a name and a tooltip" % item.name)
	# R-20: no status display; Setup made sure that everything is loaded
	for c in _leaves(_main.get_node("UI/Root"), true):
		if c is Label:
			var t: String = c.text.to_lower()
			_expect(not (t.contains("ready") or t.contains("listening")
				or t.contains("starting") or t.contains("connected")),
				"%s is not a status line" % c.name)

func _explained(c: Control) -> bool:
	return not c.tooltip_text.is_empty() \
		or (c.get_parent() is Control
			and not c.get_parent().tooltip_text.is_empty())

func _check_audio_warning() -> void:
	_expect(AudioDevices.short_device_name("Headset (@System32\\drivers\\"
		+ "bthhfenum.sys,#2;%1 Hands-Free%0\r\n;(EarFun Air Pro 4))") == BT_MIC,
		"Bluetooth driver-path name is readable")
	_expect(AudioDevices.shared_device_model(BT_MIC, BT_OUT)
		== "EarFun Air Pro 4", "mic and speaker of one headset are matched")
	_expect(AudioDevices.shared_device_model("Mic (USB)", BT_OUT).is_empty(),
		"different devices are not")
	var audio: Object = _main._audio
	var warn: Label = _main._settings_window.audio_warning
	audio.populate_output_picker(PackedStringArray(["Default", BT_OUT]))
	audio.populate_mic_picker([{"name": BT_MIC, "default": false},
		{"name": "Mic (USB)", "default": false}])
	_expect(not warn.visible, "no warning on the default devices")
	_pick(_main._settings_window.speaker_picker, 1)
	_expect(not warn.visible, "no warning for the speaker alone")
	var mics: OptionButton = _main._settings_window.mic_picker
	_pick(mics, 2)
	_expect(not warn.visible, "no warning with a separate microphone")
	_pick(mics, 1)
	_expect(warn.visible and warn.text.contains("EarFun Air Pro 4"),
		"mic and speaker on one headset are warned about")

func _pick(picker: OptionButton, index: int) -> void:
	picker.select(index)
	picker.item_selected.emit(index)

## Everything open, and the fullest the panels get: warnings, long prompt, long image
## name.
func _make_tallest() -> void:
	_main.set_open(_main.SETTINGS, true)
	_main.set_open(_main.TRANSCRIPT, true)
	_main._audio.set_mic_warning("could not capture the webcam picture: could "
		+ "not open webcam index 0")
	_main._settings_window.prompt_edit.text = \
		"You are Jane and you like long system prompts.\n".repeat(30)
	var row := _main.get_node("UI/Root/RightPanel/AttachmentRow")
	for c in row.get_children():
		c.visible = true
	row.get_node("AttachmentLabel").text = \
		"Image: a-rather-long-screenshot-name-2026-12-25-with-more.png"

func _check_controls(size: Vector2i, page: String) -> void:
	var at := "at %dx%d, settings on %s" % [size.x, size.y, page]
	_expect(_main.is_open(_main.SETTINGS) and _main.is_open(_main.TRANSCRIPT),
		"both are open " + at)
	var window := Rect2(Vector2.ZERO, Vector2(size)).grow(0.5)
	var box: Control = _main._settings_window
	_expect(box.tabs.keys().filter(func(id: String) -> bool:
		return box.tabs[id].button_pressed) == [page],
		"only the open page is lit in the list " + at)
	_expect(box.get_theme_stylebox("panel").bg_color.a == 1.0,
		"nothing shines through the settings " + at)
	var bar_top: float = _main.get_node("UI/Root/BarBg").global_position.y
	_expect(window.encloses(box.get_global_rect())
		and box.get_global_rect().end.y <= bar_top,
		"the settings are inside the window, above the bar " + at)
	# A page scrolls when it does not fit: every row must be reachable.
	var scroll: ScrollContainer = box._scroll
	var rows: Control = box.pages[page]
	_expect(box.get_global_rect().encloses(scroll.get_global_rect()),
		"the page stays inside the box " + at)
	var bar := scroll.get_v_scroll_bar()
	_expect(bar.visible == (rows.size.y > scroll.size.y)
		and (not bar.visible or bar.max_value >= rows.size.y),
		"every setting can be reached %s" % at)
	if bar.visible:
		_expect(rows.get_global_rect().end.x
			<= bar.get_global_rect().position.x + 0.5,
			"the scroll bar covers no setting %s" % at)
	var all := _leaves(_main.get_node("UI/Root"), false)
	var bad := 0
	for i in all.size():
		var a: Control = all[i]
		var r := a.get_global_rect()
		if rows.is_ancestor_of(a):
			if r.position.x < scroll.global_position.x \
					or r.end.x > scroll.get_global_rect().end.x + 0.5:
				bad += 1
				_expect(false, "%s fits the page's width %s" % [a.name, at])
		elif not (box.get_global_rect() if box.is_ancestor_of(a)
				else window).encloses(r):
			bad += 1
			_expect(false, "%s is where it belongs %s (%s)" % [a.name, at, r])
		var need := a.get_combined_minimum_size()
		if a is TextEdit:   # grows with its text up to a limit, then scrolls
			need = a.custom_minimum_size
			_expect(a.size.y <= 220.5 and a.get_v_scroll_bar().visible,
				"a long prompt scrolls in its box %s" % at)
		if need.x > a.size.x + 0.5 or need.y > a.size.y + 0.5:
			bad += 1
			_expect(false, "%s is big enough for its text %s" % [a.name, at])
		for j in range(i + 1, all.size()):
			var b: Control = all[j]
			if _layer(a) != _layer(b):
				continue   # the box lies over the page, its rows are clipped
			if r.grow(-0.5).intersects(b.get_global_rect().grow(-0.5)):
				bad += 1
				_expect(false, "%s and %s do not overlap %s"
					% [a.name, b.name, at])
	_expect(bad == 0, "%d controls checked %s" % [all.size(), at])

func _layer(c: Control) -> int:
	var box: Control = _main._settings_window
	return 2 if box._scroll.is_ancestor_of(c) else int(box.is_ancestor_of(c))

## Visible controls the user reads or clicks; containers, the panel
## backgrounds and the layers of the preview box are not among them.
func _leaves(node: Node, hidden: bool) -> Array[Control]:
	var out: Array[Control] = []
	for c in node.get_children():
		if c is Control and not hidden and not c.visible:
			continue
		if c.name in ["PreviewBox", "SelfView"] or (String(c.name).ends_with("Bg")
				and c.name != "BarBg"):
			continue
		if c.name == "BarBg":
			out.append_array(_leaves(c, hidden))
			continue
		if c is Label or c is BaseButton or c is LineEdit or c is TextEdit or c is SpinBox \
				or c is RichTextLabel or c is ColorRect:
			out.append(c)
		else:
			out.append_array(_leaves(c, hidden))
	return out

func _expect(ok: bool, what: String) -> void:
	print(("TEST OK (%s)" if ok else "TEST FAIL (%s)") % what)
	if not ok:
		_failures += 1
