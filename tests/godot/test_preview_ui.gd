extends SceneTree
# Headless test for the tiles of the call (R-21, R-29): the user's tile shows
# their initials, the live camera frames the backend streams, or that the link
# is down, and stays as it is when the model gets a picture; a dropped
# image has a tile of its own until its turn ends. The backend frames are fed
# straight into TtsClient, so no backend or camera is involved.
# Run: Godot --headless --path . --script res://tests/godot/test_preview_ui.gd

const SCRATCH := "user://test_preview_scratch.json"
const TEST_PNG := "user://test_preview_image.png"

const PreviewBox := preload("res://scripts/ui/preview_box.gd")

var _main: Node = null
var _failures := 0
var _frames := 0

func _initialize() -> void:
	for p in [SCRATCH, TEST_PNG]:
		if FileAccess.file_exists(p):
			DirAccess.remove_absolute(ProjectSettings.globalize_path(p))
	var scene: PackedScene = load("res://scenes/chat.tscn")
	if scene == null:
		print("TEST: chat.tscn load failed")
		quit(1)
		return
	_main = scene.instantiate()
	var sup := _main.get_node_or_null("Supervisor")
	if sup != null:  # R-15: headless tests never spawn services
		sup.start_backend = false
		sup.start_llama = false
	_main._settings_path = SCRATCH
	root.add_child(_main)

func _process(_delta: float) -> bool:
	_frames += 1
	if _frames > 24:
		print("TEST FAIL: did not reach quit (script error?)")
		_finish()
		return true
	match _frames:
		3: _test_placeholder()
		4: _test_source_switch()
		5: _test_live_frame()
		6: _test_attach_overrides()
		7: _test_release()
		8: _test_no_flash()
		_: _finish()
	return false

# ------------------------------------------------------------------- helpers

func _img(label: String) -> Image:
	var image := Image.create(8, 6, false, Image.FORMAT_RGB8)
	for y in 6:
		for x in 8:
			image.set_pixel(x, y, Color(x / 8.0, y / 6.0, 0.5))
	return image

func _jpeg_b64() -> String:
	var buf := _img("preview").save_jpg_to_buffer(90)
	expect(not buf.is_empty(), "backend-style JPEG frame encoded")
	return Marshalls.raw_to_base64(buf)

func _send_frame() -> void:
	_main._tts._on_text_frame(JSON.stringify({"type": "preview",
		"source": "webcam", "image": _jpeg_b64(), "w": 8, "h": 6}))

func _me(path: String) -> Control:
	return _main.get_node("UI/Root/SelfView/" + path) as Control

func _node(path: String) -> Control:
	return _main.get_node("UI/Root/PreviewBox/" + path) as Control

func _tile() -> Control:
	return _main.get_node("UI/Root/PreviewBox")

func _preview_source() -> String:
	return _main._settings_panel.vision_source()

# --------------------------------------------------------------------- tests

## The camera is off: initials, and no preview stream requested.
func _test_placeholder() -> void:
	expect(_preview_source() == "off", "vision starts off")
	expect(_me("Initials").visible and not _tile().visible,
		"initials, and no tile for a dropped image")
	expect(_main._tts._preview_wanted == false, "no preview stream")

## Switching the camera on explains the wait.
func _test_source_switch() -> void:
	_main._settings_panel.set_shown("webcam", true)
	var text: Label = _me("PreviewText")
	expect(text.visible and not _me("Initials").visible,
		"placeholder up until the first frame arrives")
	expect(text.text.to_lower().contains("connecting"),
		"it explains why there is no picture yet: \"%s\"" % text.text)

## A streamed frame replaces the placeholder.
func _test_live_frame() -> void:
	_main._tts._preview_wanted = true   # there is no link in this test
	_send_frame()
	var text: Label = _me("PreviewText")
	var image: TextureRect = _me("PreviewImage")
	expect(image.visible and not text.visible,
		"live frame replaces the placeholder")
	expect(image.flip_h, "mirrored")
	expect(image.texture != null
		and image.texture.get_width() == 8 and image.texture.get_height() == 6,
		"frame decoded to the backend's size")
	# the next page (a fresh tile) goes on with it until its own first frame
	var next := PreviewBox.new("webcam", _main.get_node("UI/Root/SelfView"),
		_main._tts, _main._settings_panel)
	next.refresh()
	expect(next.live == image.texture, "the next page shows the last frame")
	_main._settings_panel.set_shown("webcam", false)
	next.refresh()
	expect(next.live == null, "not once the camera was switched off")
	expect(_main._tts._preview_wanted == false,
		"switching the camera off stops the stream")
	expect(_me("Initials").visible and not image.visible, "the initials are back")
	# A frame still in flight when the stream switched off must not put the
	# picture back (user report).
	_send_frame()
	_main._tts._preview_wanted = true
	_send_frame()
	expect(_me("Initials").visible and not image.visible,
		"a late in-flight frame does not resurrect the picture")
	# The backend dies: a frozen last picture would look live.
	_main._settings_panel.set_shown("webcam", true)
	_main._tts._preview_wanted = true
	_send_frame()
	expect(image.visible, "live again before the link drops")
	_main._tts._on_link_lost()
	expect(text.visible and not image.visible,
		"placeholder returns when the link drops")

## A dropped image is displayed in the preview box (R-21).
func _test_attach_overrides() -> void:
	expect(_img("attach").save_png(TEST_PNG), "test image written")
	var path := ProjectSettings.globalize_path(TEST_PNG)
	_main._attachment.attach(path)
	var image: TextureRect = _node("PreviewImage")
	expect(image.visible and image.texture != null
		and image.texture.get_width() == 8,
		"the dropped image is shown in the preview box")
	expect(_main._preview.attach != null, "the attach is what is displayed")

## The turn is over: the tile goes.
func _test_release() -> void:
	_main._attachment.clear()
	expect(_main._preview.attach == null and not _tile().visible,
		"the dropped image is released and its tile gone")
	expect(_me("PreviewText").visible, "the camera's tile never changed")

## Nothing shows that the model gets a picture: it does so all the time.
func _test_no_flash() -> void:
	var before := _look()
	_main._tts._on_text_frame(JSON.stringify({"type": "voice_captured",
		"turn": 3, "source": "webcam", "image": [640, 480]}))
	expect(_look() == before, "the tile stays as it is: %s" % [before])

func _look() -> Array:
	return _main.get_node("UI/Root/SelfView").get_children().map(
		func(n: Control) -> Array: return [n.name, n.visible, n.modulate])

# -------------------------------------------------------------------- report

func _finish() -> void:
	if _main != null:
		_main.free()
		_main = null
	for p in [SCRATCH, TEST_PNG]:
		if FileAccess.file_exists(p):
			DirAccess.remove_absolute(ProjectSettings.globalize_path(p))
	if _failures > 0:
		print("TEST FAIL: %d problem(s)" % _failures)
		quit(1)
	else:
		print("TEST: preview OK")
		quit(0)

func expect(ok: bool, what: String) -> void:
	if not ok:
		print("TEST FAIL (%s)" % what)
		_failures += 1
	else:
		print("TEST OK (%s)" % what)
