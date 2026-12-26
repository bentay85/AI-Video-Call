extends SceneTree
# Headless layout test for the call (R-20, R-21): at every window size, with
# the transcript and the settings closed and open, the stage is what the
# transcript and the bar leave free, the camera frames the avatar's head in the
# middle of it, the transcript keeps its width until the user drags its edge,
# the settings are a box in the middle, and the picture tile stays in its corner, off the face.
# Run: Godot --headless --path . --script res://tests/godot/test_layout.gd

const AppWindow := preload("res://scripts/ui/app_window.gd")

var _main: Node
var _failures := 0
var _sizes: Array[Vector2i] = [
	Vector2i(760, 600), Vector2i(960, 1080), Vector2i(1280, 720),
	Vector2i(1280, 1440),   # half a screen
	Vector2i(1920, 1080), Vector2i(2560, 1440), Vector2i(3440, 1440),
]

func _initialize() -> void:
	_run()

func _run() -> void:
	_main = load("res://scenes/chat.tscn").instantiate()
	var sup := _main.get_node("Supervisor")
	sup.start_backend = false
	sup.start_llama = false
	_main._settings_path = "user://test_layout_scratch.json"
	if FileAccess.file_exists(_main._settings_path):   # another width
		DirAccess.remove_absolute(
			ProjectSettings.globalize_path(_main._settings_path))
	root.add_child(_main)
	for i in 3:
		await process_frame
	_expect(not _main.is_open(_main.SETTINGS)
		and _main.is_open(_main.TRANSCRIPT),
		"the call starts with the transcript beside the avatar")
	_main._preview.show_image("res://assets/icons/icon.svg")   # both tiles
	for size in _sizes:
		root.size = size
		for open in [[false, false], [true, false], [false, true], [true, true]]:
			_main.set_open(_main.SETTINGS, false)
			_main.set_open(_main.TRANSCRIPT, open[1])
			_main.set_open(_main.SETTINGS, open[0])
			for i in 3:
				await process_frame
			_main._do_reframe()   # the automatic one is debounced
			_check(size, open)
	await _check_dragging()
	await _check_settings_fit()
	await _check_small_window()
	print("TEST: layout %s" % ("OK" if _failures == 0 else "FAIL (%d)" % _failures))
	_main.free()
	quit(0 if _failures == 0 else 1)

func _check(size: Vector2i, open: Array) -> void:
	var at := "at %dx%d, settings %s, transcript %s" % [size.x, size.y,
		"open" if open[0] else "closed", "open" if open[1] else "closed"]
	var before := _failures
	var right: float = 280.0 if open[1] else 0.0
	var bar: Rect2 = _main.get_node("UI/Root/BarBg").get_global_rect()
	_near(bar.size.x, size.x, "the bar spans the window " + at)
	_near(bar.end.y, size.y, "the bar is at the bottom " + at)
	var stage: Rect2 = _main.stage_rect()
	_near(stage.position.x, 0.0, "stage left " + at)
	_near(stage.end.x, size.x - right, "stage right " + at)
	_near(stage.end.y, bar.position.y, "stage bottom " + at)
	if open[0]:
		var box: Rect2 = _main._settings_window.get_global_rect()
		_near(box.get_center().x, size.x / 2.0, "the settings are in the middle " + at)
		_near(box.get_center().y, bar.position.y / 2.0, "above the bar " + at)
		_expect_quiet(box.position.x > 0 and box.position.y > 0
			and box.end.y < bar.position.y and box.size.x <= 720.5,
			"with a margin around them %s (%s)" % [at, box])
	if open[1]:
		_near(_main.get_node("UI/Root/RightPanelBg").get_global_rect().position.x,
			size.x - right, "transcript width " + at)
	# the avatar
	var cam := _main.get_node("Camera3D") as AvatarFraming
	var m: Dictionary = cam._measure(_main.get_node("Avatar"))
	var head: Vector3 = m["head"]
	var crown := cam.unproject_position(Vector3(head.x, m["top"], head.z))
	var chest := cam.unproject_position(Vector3(head.x, m["bottom"], head.z))
	_near(crown.x, stage.get_center().x, "the avatar is centered " + at, 3.0)
	_near(crown.y, cam.top_anchor_px, "the head is at the top " + at, 3.0)
	_expect_quiet(chest.y <= stage.end.y, "head and shoulders fit " + at)
	# the tiles: in the bottom right corner, off the face
	var chin := cam.unproject_position(
		Vector3(head.x, lerpf(m["top"], m["bottom"], 0.7), head.z)).y
	var cheek := cam.unproject_position(
		Vector3(head.x + 0.09, m["top"], head.z)).x
	var me: Rect2 = _main.get_node("UI/Root/SelfView").get_global_rect()
	var screen: Rect2 = _main.get_node("UI/Root/PreviewBox").get_global_rect()
	_expect_quiet(screen.end.y < me.position.y, "the dropped image above the camera " + at)
	_expect_quiet(me.size.x >= minf(stage.size.x * 0.3, 480.0),
		"the user's own tile is big %s (%.0f px)" % [at, me.size.x])
	for tile: Rect2 in [me, screen]:
		_expect_quiet(stage.encloses(tile), "the tile is on the stage " + at)
		_expect_quiet(tile.position.y >= chin or tile.position.x >= cheek,
			"the tile is off the face %s (at %s, face to %.0f, %.0f)"
			% [at, tile.position, cheek, chin])
	if _failures == before:
		print("TEST OK (%s)" % at)

## R-20: the user drags the transcript's edge; the avatar keeps some room, the
## width is stored, and a window too narrow for it does not change what is
## stored.
func _check_dragging() -> void:
	root.size = Vector2i(1600, 900)
	_main.set_open(_main.SETTINGS, false)
	_main.set_open(_main.TRANSCRIPT, true)
	await process_frame
	var grip: Control = _main.get_node("UI/Root/TranscriptGrip")
	var bg: Control = _main.get_node("UI/Root/RightPanelBg")
	var text: Control = _main.get_node("UI/Root/RightPanel")
	_near(grip.get_global_rect().get_center().x, 1320, "the grip is on the edge")
	var move := InputEventMouseMotion.new()
	move.global_position = Vector2(1100, 300)
	grip._gui_input(move)
	_near(bg.size.x, 280, "without the button held nothing moves")
	var click := InputEventMouseButton.new()
	click.button_index = MOUSE_BUTTON_LEFT
	click.pressed = true
	grip._gui_input(click)
	grip._gui_input(move)
	await process_frame
	_near(bg.size.x, 500, "the transcript follows the mouse")
	_near(text.size.x, 476, "its text as well")
	_near(_main.stage_rect().end.x, 1100, "the avatar gets the rest")
	_near(grip.get_global_rect().get_center().x, 1100, "the grip moves along")
	move.global_position.x = 5
	grip._gui_input(move)
	await process_frame
	_near(bg.size.x, 900, "there is a widest")
	move.global_position.x = 1590
	grip._gui_input(move)
	await process_frame
	_near(bg.size.x, 240, "and a narrowest")
	move.global_position.x = 1000
	grip._gui_input(move)
	click.pressed = false
	grip._gui_input(click)
	root.size = Vector2i(760, 600)
	await process_frame
	_near(bg.size.x, 456, "a narrow window leaves the avatar its share")
	root.size = Vector2i(1600, 900)
	await process_frame
	_near(bg.size.x, 600, "and the width comes back")
	_main.flush_settings()
	_expect(SettingsStore.load_settings("user://test_layout_scratch.json")
		["ui"]["transcript_width"] == 600, "it is stored for the next call")
	_main._on_transcript_dragged(1320)

## In a window as tall as a screen no page of the settings scrolls.
func _check_settings_fit() -> void:
	root.size = Vector2i(960, 1080)
	_main.set_open(_main.SETTINGS, true)
	var box: Control = _main._settings_window
	for id: String in box.tabs:
		box.open_page(id)
		for i in 3:
			await process_frame
		var need: float = box.pages[id].get_combined_minimum_size().y
		_expect(need <= box._scroll.size.y, "the page %s fits (%.0f of %.0f px)"
			% [id, need, box._scroll.size.y])

## R-27: while the screen is shared the window is small and holds the avatar,
## Mute and Stop sharing; stopping brings back what was there. That it is on
## top and not in the pictures takes a real desktop: test_window.
func _check_small_window() -> void:
	root.size = Vector2i(1600, 900)
	await process_frame
	_main._preview.hide_image()
	_main.set_open(_main.SETTINGS, true)
	_main.set_open(_main.TRANSCRIPT, true)
	_main._settings_panel.set_shown("webcam", true)
	var ui: Node = _main.get_node("UI/Root")
	ui.get_node("BarBg/Bar/Share/Button").pressed.emit()
	for i in 3:
		await process_frame
	_main._do_reframe()
	var seen := ui.get_node("BarBg/Bar").get_children().filter(
		func(c: Control) -> bool: return c.visible).map(
		func(c: Control) -> String: return c.get_node("Label").text)
	_expect(seen.size() == 2 and seen[1] == "Stop sharing",
		"the small window has two buttons: %s" % [seen])
	_expect(not ui.get_node("SelfView").visible and not _main.is_open(_main.SETTINGS)
		and not _main.is_open(_main.TRANSCRIPT), "and nothing else but the avatar")
	_expect(not _main._tts.wants_preview(), "no camera picture is sent for nothing")
	_expect(root.size == AppWindow.SMALL_SIZE, "it is small: %s" % root.size)
	var stage: Rect2 = _main.stage_rect()
	var cam := _main.get_node("Camera3D") as AvatarFraming
	var m: Dictionary = cam._measure(_main.get_node("Avatar"))
	var head: Vector3 = m["head"]
	_near(cam.unproject_position(Vector3(head.x, m["top"], head.z)).x,
		stage.get_center().x, "the avatar is in the middle", 3.0)
	_expect(cam.unproject_position(Vector3(head.x, m["bottom"], head.z)).y
		<= stage.end.y, "down to the shoulders")
	_main.set_open(_main.TRANSCRIPT, true)
	_expect(not _main.is_open(_main.TRANSCRIPT), "no panel opens in it")
	ui.get_node("BarBg/Bar/Share/Button").pressed.emit()
	for i in 3:
		await process_frame
	_expect(_main.is_open(_main.SETTINGS) and _main.is_open(_main.TRANSCRIPT)
		and ui.get_node("SelfView").visible and ui.get_node("BarBg/Bar/Camera").visible
		and _main._settings_panel.shows("webcam"), "Stop brings everything back")
	_expect(root.size.x >= AppWindow.MIN_SIZE.x, "in a normal window: %s" % root.size)

func _near(got: float, want: float, what: String, tolerance := 1.0) -> void:
	_expect_quiet(absf(got - want) <= tolerance,
		"%s: %.0f, expected %.0f" % [what, got, want])

func _expect_quiet(ok: bool, what: String) -> void:
	if not ok:
		_failures += 1
		print("TEST FAIL (%s)" % what)

func _expect(ok: bool, what: String) -> void:
	if ok:
		print("TEST OK (%s)" % what)
	_expect_quiet(ok, what)
