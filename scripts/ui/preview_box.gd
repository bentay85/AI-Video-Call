extends RefCounted
## A tile in the corner of the call (R-21, R-26), one per source. CAMERA: the
## user at ~30 fps, or their initials while the camera is off (R-29). SCREEN:
## an image the user dropped, else nothing; the shared screen itself is what
## the user looks at.
##
## Owned by chat.gd and call_card.gd: setup() in _ready; refresh() when something was switched
## or the link came or went.

const Log := preload("res://scripts/log.gd")
const SettingsPanel := preload("res://scripts/ui/settings_panel.gd")
const AppTheme := preload("res://scripts/ui/app_theme.gd")

var live: ImageTexture = null      # latest live frame
var attach: ImageTexture = null    # the dropped image, shown meanwhile
var offline_text := "Connecting..."   # while there is no link

var tucked := false          # no room for it: the small window (R-27)

var _source: String        # SettingsPanel.SCREEN or CAMERA
var _box: Control
var _image: TextureRect
var _text: Label
var _badge: Panel = null     # the initials, on the camera's tile only
var _tts: Node
var _settings: SettingsPanel
var _frames: int = 0

## The camera's latest frame, which the next page shows until its own first
## one, and when it came.
static var _last: ImageTexture = null
static var _last_ms := 0
const LAST_FOR_MS := 3000


## `box` is the UI/Root/PreviewBox or SelfView control.
func _init(source: String, box: Control, tts: Node, settings: SettingsPanel) -> void:
	_source = source
	_box = box
	_image = box.get_node("PreviewImage")
	_text = box.get_node("PreviewText")
	_tts = tts
	_settings = settings


func setup() -> void:
	if _source == SettingsPanel.CAMERA:
		_tts.preview_frame.connect(_on_frame)
		_add_badge()
	refresh()


## A round badge in the middle, as big as the tile allows.
func _add_badge() -> void:
	_badge = Panel.new()
	_badge.name = "Initials"
	_badge.mouse_filter = Control.MOUSE_FILTER_IGNORE
	var letters := Label.new()
	letters.set_anchors_preset(Control.PRESET_FULL_RECT)
	letters.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	letters.vertical_alignment = VERTICAL_ALIGNMENT_CENTER
	letters.name = "Label"
	_badge.add_child(letters)
	_box.add_child(_badge)
	_box.resized.connect(_fit_badge)
	_settings.name_changed.connect(_fit_badge)
	_fit_badge()


func _fit_badge() -> void:
	var side := roundf(_box.size.y * 0.56)
	var letters: Label = _badge.get_node("Label")
	letters.text = _settings.initials()
	letters.add_theme_font_size_override("font_size",
		maxi(8, int(side * (0.3 if letters.text == "You" else 0.42))))
	_badge.size = Vector2(side, side)
	_badge.position = ((_box.size - _badge.size) / 2.0).round()
	_badge.add_theme_stylebox_override("panel",
		AppTheme.box(AppTheme.ACCENT, int(side / 2.0)))


## Without its source or the link the last frame goes: it would look live.
func refresh() -> void:
	if not _settings.shows(_source) or not _tts.is_connected_to_server():
		live = null
	if _source == SettingsPanel.CAMERA:
		if not _settings.shows(_source):
			_last = null
		elif _frames == 0 and _last != null \
				and Time.get_ticks_msec() - _last_ms < LAST_FOR_MS:
			live = _last
	update()


func _on_frame(source: String, texture: ImageTexture) -> void:
	if source != _source or not _settings.shows(_source):
		return   # still under way when it was switched off
	live = texture
	_last = texture
	_last_ms = Time.get_ticks_msec()
	_frames += 1
	if _frames == 1:
		Log.log("UI: preview showing %s (%dx%d)" % [
			_settings.vision_summary(_source), texture.get_width(),
			texture.get_height()])
	if attach == null:
		_image.texture = texture
		_image.visible = true
		_text.visible = false


## Show a dropped image in the preview until that turn is over.
func show_image(path: String) -> void:
	var image := Image.new()
	var err := image.load(path)
	if err != OK:
		Log.log("UI: preview could not read %s (%s)"
			% [path.get_file(), error_string(err)])
		return
	attach = ImageTexture.create_from_image(image)
	update()
	Log.log("UI: preview shows the dropped image %s (%dx%d)"
		% [path.get_file(), image.get_width(), image.get_height()])


## The dropped image's turn is over: go back to the live view.
func hide_image() -> void:
	if attach == null:
		return
	attach = null
	update()
	Log.log("UI: the dropped image is gone from the preview")


func update() -> void:
	var off := not _settings.shows(_source)
	_box.visible = (attach != null or _badge != null) and not tucked
	if _badge != null:
		_badge.visible = off
		if off:
			_image.visible = false
			_text.visible = false
			return
	if attach != null:
		_image.texture = attach
		_image.visible = true
		_text.visible = false
		return
	if live != null:
		_image.texture = live
		_image.visible = true
		_text.visible = false
		return
	_image.visible = false
	_text.visible = true
	if not _tts.is_connected_to_server():
		_text.text = offline_text
	else:
		_text.text = "Waiting for the picture (%s)" \
			% _settings.vision_summary(_source)
