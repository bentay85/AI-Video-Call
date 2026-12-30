extends SceneTree
# Test in a REAL window (R-2, R-21): the app starts maximised under its
# own name, keeps a size the user chose, respects the minimum size, and really
# draws the avatar. It
# opens a window for a few seconds, so it only runs with
# tests/run_tests.ps1. Services are not started. The picture goes to
# logs/test/window.png for a look at the rendering.
# Run: Godot --path . --script res://tests/godot/test_window.gd

const AppWindow := preload("res://scripts/ui/app_window.gd")
const CallOptions := preload("res://scripts/ui/call_options.gd")
const Log := preload("res://scripts/log.gd")

var _main: Node
var _failures := 0

func _initialize() -> void:
	_run()

func _run() -> void:
	if DisplayServer.get_name() == "headless":
		print("TEST FAIL: this test needs a real window (no --headless)")
		quit(1)
		return
	# With a window this counts as a start of the app, which deletes the logs
	# in its folder: not those of the running test suite.
	Log.dir_override = "res://logs/test"
	Log._started = true   # R-9: whatever this PC's settings.json says
	Log.open("godot")
	OS.set_environment("TALKAVATAR_NO_SPAWN", "1")   # Setup starts the backend
	CallOptions.camera_on = false   # not the camera of whoever runs this
	await _check_setup_page()
	_main = load("res://scenes/chat.tscn").instantiate()
	_main._settings_path = ""
	var sup := _main.get_node("Supervisor")
	sup.start_backend = false
	sup.start_llama = false
	_main.mic_at_start = false
	root.add_child(_main)
	for i in 30:
		await process_frame
	_expect(root.mode == Window.MODE_MAXIMIZED, "the window is maximised")
	_expect(root.size.x == DisplayServer.screen_get_usable_rect().size.x,
		"as wide as the screen (%s)" % root.size)
	var title := []
	OS.execute("powershell", ["-NoProfile", "-Command",
		"(Get-Process -Id %d).MainWindowTitle" % OS.get_process_id()], title)
	_expect(String(title[0]).strip_edges() == AppWindow.TITLE,
		"the title is \"%s\"" % String(title[0]).strip_edges())
	await RenderingServer.frame_post_draw
	var shot := root.get_texture().get_image()
	DirAccess.make_dir_recursive_absolute(
		ProjectSettings.globalize_path("res://logs/test"))
	shot.save_png("res://logs/test/window.png")
	_check_avatar_drawn(shot)
	_expect(root.min_size == AppWindow.MIN_SIZE, "minimum size 760x600")
	# The next page must not touch a size the user chose.
	root.mode = Window.MODE_WINDOWED
	root.size = Vector2i(900, 700)
	AppWindow.setup(root)
	for i in 5:
		await process_frame
	_expect(root.size == Vector2i(900, 700), "a page change keeps the size")
	_main._transcript.append("You", "What is your name?")
	_main._transcript.append("Avatar", "I am John, nice to meet you.")
	var edit: TextEdit = _main._settings_window.prompt_edit
	edit.text = ("You are John, a retired sea captain who answers every question "
		+ "with a short story from the ocean.\n") .repeat(6)
	edit.text_changed.emit()
	_main._mic_btn.pressed.emit()   # unmuted, though nothing listens here
	_main._set_warning("could not capture the webcam picture: no camera")
	root.size = Vector2i(1280, 1000)
	await process_frame
	_main.set_open(_main.SETTINGS, true)
	_main.set_open(_main.TRANSCRIPT, true)
	for id: String in _main._settings_window.tabs:   # window_settings_qwen, ...
		_main._settings_window.open_page(id)
		await _picture("window_settings_" + id)
	# the tile, on a wide window with the transcript only
	_main.set_open(_main.SETTINGS, false)
	_main._settings_panel.set_shown("webcam", true)
	_main._preview.show_image("res://logs/test/setup.png")
	_main._self_view.live = ImageTexture.create_from_image(
		load("res://assets/icons/icon.svg").get_image())   # stands in for the camera
	_main._self_view.update()
	root.size = Vector2i(1600, 900)
	await _picture("window_wide")
	_main._on_transcript_dragged(1100)
	await _picture("window_dragged")
	root.size = Vector2i(760, 600)
	await _picture("window_small")
	await _check_sharing()
	print("TEST: window %s" % ("OK" if _failures == 0
		else "FAIL (%d)" % _failures))
	_main.free()
	quit(0 if _failures == 0 else 1)

## The first page (R-23), on this PC's real files; see logs/test/setup.png.
func _check_setup_page() -> void:
	var page: Control = load("res://scenes/setup.tscn").instantiate()
	root.add_child(page)
	for i in 30:
		await process_frame
	await _picture("setup")
	var start: Button = page._start_btn
	_expect(root.get_visible_rect().encloses(start.get_global_rect()),
		"the Setup page shows its Start button")
	_expect(start.disabled and page._complete,
		"nothing is missing: %s" % page._summary.text)
	await _pictures_of_sizes(page)
	page.free()

## Not checked by code, for a look at the design: the smallest and a wide
## window, some red and yellow rows, and the card under the mouse. The window is
## maximised again afterwards.
func _pictures_of_sizes(page: Control) -> void:
	root.mode = Window.MODE_WINDOWED
	page._rows["qwen"].set_state(page.RED, "Not downloaded", "missing")
	page._rows["llama"].set_state(page.YELLOW, "Not the latest", "not the latest")
	for id in page._rows:
		page._rows[id].slot.visible = true
	page._rows["qwen"].button.visible = true
	page._rows["qwen"].button.text = "Download"
	page._rows["llama"].button.visible = true
	page._rows["llama"].button.text = "Update"
	page._rows["llama"].bar.visible = true
	page._rows["llama"].bar.value = 40
	page._rows["llama"].note.visible = true
	page._rows["llama"].note.text = "downloading 40%, 262 MB of 656 MB, 21.4 MB/s, 19 s left"
	var card := PanelContainer.new()
	card.theme = page.theme
	card.add_theme_stylebox_override("panel",
		page.theme.get_stylebox("panel", "TooltipPanel"))
	card.add_child(page._rows["llama"]._make_custom_tooltip(""))
	page.add_child(card)
	card.position = Vector2(150, 330)
	root.size = Vector2i(1280, 800)
	await _picture("setup_hover")
	card.free()
	page._settings_btn.pressed.emit()
	await _picture("setup_settings")
	page._settings_btn.pressed.emit()
	root.size = Vector2i(760, 600)
	await _picture("setup_small")
	page.get_node("Margin/Page/Scroll").ensure_control_visible(page._list.get_node("Credits"))
	await _picture("setup_credits")
	root.mode = Window.MODE_MAXIMIZED
	for i in 5:
		await process_frame

func _picture(name: String) -> void:
	await create_timer(0.3).timeout   # the camera follows a resize after 0.1 s
	await RenderingServer.frame_post_draw
	DirAccess.make_dir_recursive_absolute(
		ProjectSettings.globalize_path("res://logs/test"))
	root.get_texture().get_image().save_png("res://logs/test/%s.png" % name)

## R-27, for real: Share screen makes the window small, on top and invisible to
## the backend's own capture; Stop brings the maximised window back.
func _check_sharing() -> void:
	root.mode = Window.MODE_MAXIMIZED
	for i in 5:
		await process_frame
	_main._preview.hide_image()
	_main.set_open(_main.SETTINGS, true)
	var full := root.size
	var share: Button = _main.get_node("UI/Root/BarBg/Bar/Share/Button")
	share.pressed.emit()
	await _picture("window_sharing")
	var usable := DisplayServer.screen_get_usable_rect(root.current_screen)
	var outer := Rect2i(root.get_position_with_decorations(),
		root.get_size_with_decorations())
	_expect(root.mode == Window.MODE_WINDOWED and root.size == AppWindow.SMALL_SIZE
		and usable.encloses(outer), "small, inside the screen (%s)" % outer)
	_expect(root.always_on_top and not _main._tts._vision.is_empty(), "on top")
	var area: Dictionary = AppWindow.monitor_area(root)
	_expect(area["width"] == DisplayServer.screen_get_size().x
		and _main._tts._vision["width"] == area["width"],
		"the whole monitor is shared: %s" % area)
	var hidden := await _difference_to_grab(area)
	root.exclude_from_capture = false
	await create_timer(0.5).timeout
	var shown := await _difference_to_grab(area)
	root.exclude_from_capture = true
	# the avatar moves between the two pictures, so never quite 0
	_expect(shown < 0.12 and hidden > shown * 2.0,
		"the backend's picture leaves the window out (%.3f, without %.3f)"
		% [hidden, shown])
	await _check_one_window()
	share.pressed.emit()
	for i in 10:
		await process_frame
	_expect(root.mode == Window.MODE_MAXIMIZED and root.size == full,
		"Stop brings the full window back (%s)" % root.size)
	_expect(not root.always_on_top and not root.exclude_from_capture
		and _main.is_open(_main.SETTINGS) and _main.is_open(_main.TRANSCRIPT),
		"with its panels")

## R-27, for real: the backend draws one window, here this app's own, and leaves
## it out of its list.
func _check_one_window() -> void:
	var id := DisplayServer.window_get_native_handle(
		DisplayServer.WINDOW_HANDLE)
	var me := OS.get_process_id()
	root.exclude_from_capture = false
	await create_timer(0.3).timeout
	var answer: Variant = await _ask_backend(
		"import json; from src.capture import ensure_dpi_aware; "
		+ "from src.shared_window import *; ensure_dpi_aware(); "
		+ "ids = lambda pid: [w['id'] for w in list_windows(pid)]; "
		+ "print(json.dumps([%d in ids(0), %d in ids(%d), owner(%d) == %d, "
			% [id, id, me, id, me]
		+ "list(grab_window(%d, %d).shape), " % [id, me]
		+ "float(grab_window(%d, %d).std())]))" % [id, me])
	root.exclude_from_capture = true
	if not (answer is Array):
		_expect(false, "one window can be grabbed")
		return
	_expect(answer[0] and not answer[1] and answer[2],
		"the window is listed, but not for this app: %s" % [answer])
	_expect(int(answer[3][1]) >= root.size.x and int(answer[3][0]) >= root.size.y
		and int(answer[3][1]) < root.size.x + 40
		and float(answer[4]) > 5.0, "and drawn in its size: %s" % [answer])

## In a thread: Windows asks this window to draw itself meanwhile.
func _ask_backend(code: String) -> Variant:
	var out := []
	var thread := Thread.new()
	thread.start(func() -> int: return OS.execute(
		ProjectSettings.globalize_path("res://backend/.venv/Scripts/python.exe"),
		["-c", code], out, true))
	while thread.is_alive():
		await process_frame
	if thread.wait_to_finish() != 0:
		print(out)
		return null
	return JSON.parse_string(String(out[0]))

## How much the window differs from what the backend grabs in its place: mean
## difference (0..1) of 16x16 averages. No picture of the desktop is kept.
func _difference_to_grab(area: Dictionary) -> float:
	var at := root.position - DisplayServer.screen_get_position() \
		+ Vector2i(area["x"], area["y"])
	var out := []
	var code := OS.execute(ProjectSettings.globalize_path(
		"res://backend/.venv/Scripts/python.exe"), ["-c",
		"import json; from PIL import Image; "
		+ "from src.capture import grab_desktop; "
		+ "f = grab_desktop(%d, %d, %d, %d, 0); " % [at.x, at.y,
			root.size.x, root.size.y]
		+ "print(json.dumps(Image.fromarray(f).resize((16, 16), "
		+ "Image.Resampling.BOX).tobytes().hex()))"], out)
	if code != 0:
		_expect(false, "the grab works: %s" % [out])
		return 0.0
	var grabbed := (JSON.parse_string(String(out[0])) as String).hex_decode()
	await RenderingServer.frame_post_draw
	var mine := root.get_texture().get_image()
	mine.convert(Image.FORMAT_RGB8)
	mine.resize(16, 16, Image.INTERPOLATE_TRILINEAR)
	var own := mine.get_data()
	var sum := 0.0
	for i in own.size():
		sum += absf(own[i] - grabbed[i]) / 255.0
	return sum / own.size()

## The avatar column must hold many colors, not just the background.
func _check_avatar_drawn(shot: Image) -> void:
	var cam := _main.get_node("Camera3D")
	var seen := {}
	var x0 := int(cam.occluded_left_px)
	var x1 := int(shot.get_width() - cam.occluded_right_px)
	var y1 := int(shot.get_height() - cam.occluded_bottom_px)
	for y in range(int(cam.occluded_top_px), y1, 6):
		for x in range(x0, x1, 6):
			seen[shot.get_pixel(x, y).to_html(false).left(6)] = true
	_expect(seen.size() > 300, "the avatar is drawn (%d colors)" % seen.size())

func _expect(ok: bool, what: String) -> void:
	print(("TEST OK (%s)" if ok else "TEST FAIL (%s)") % what)
	if not ok:
		_failures += 1
