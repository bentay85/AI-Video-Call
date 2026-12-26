extends RefCounted
## The image attached to the conversation (R-20): set by dropping an image
## file onto the game window, shown as a chip with a Remove button, handed to
## the backend at once (it overrides the automatic desktop/webcam capture
## for the next turn, spoken or typed - R-18) and shown in the preview box
## until that turn is answered (R-21).
##
## Owned by chat.gd, which clears it when the backend says so.

const Log := preload("res://scripts/log.gd")
const PreviewBox := preload("res://scripts/ui/preview_box.gd")
const Transcript := preload("res://scripts/ui/transcript.gd")

const IMAGE_EXTS = ["png", "jpg", "jpeg", "webp", "bmp", "gif"]
const IMAGE_MAX_BYTES := 2_000_000  # base64 must fit the backend's 4 MiB frame

## Path of the attached image; "" = nothing attached.
var pending: String = ""

var _label: Label
var _clear_btn: Button
var _tts: Node
var _preview: PreviewBox
var _transcript: Transcript


## `row` is the UI/Root/RightPanel/AttachmentRow container.
func _init(row: Node, tts: Node, preview: PreviewBox,
		transcript: Transcript) -> void:
	_label = row.get_node("AttachmentLabel")
	_clear_btn = row.get_node("ClearAttach")
	_tts = tts
	_preview = preview
	_transcript = transcript


func setup(window: Window) -> void:
	window.files_dropped.connect(on_files_dropped)
	_clear_btn.pressed.connect(remove)
	_update_ui()


func has_image() -> bool:
	return not pending.is_empty()


## Accept image files dropped onto the game window; the first readable,
## small-enough one becomes the attached image.
func on_files_dropped(files: PackedStringArray) -> void:
	var attached := false
	var saw_invalid_image := false
	for f in files:
		if not IMAGE_EXTS.has(f.get_extension().to_lower()):
			continue
		if attach(f):
			attached = true
			break
		saw_invalid_image = true
	if attached:
		return
	if saw_invalid_image:
		_transcript.append("", ("(i) dropped image was not readable or too "
			+ "large (max %.1f MB)") % (IMAGE_MAX_BYTES / 1e6))
	elif not files.is_empty():
		_transcript.append("", "(i) only image files can be attached "
			+ "(png/jpg/jpeg/webp/bmp/gif)")


## Validate and attach one dropped file; false = not usable.
func attach(path: String) -> bool:
	if not FileAccess.file_exists(path):
		Log.log("UI: dropped image missing: %s" % path)
		return false
	var fh := FileAccess.open(path, FileAccess.READ)
	if fh == null:
		Log.log("UI: cannot open dropped image: %s" % path)
		return false
	var size := fh.get_length()
	if size > IMAGE_MAX_BYTES:
		Log.log("UI: dropped image too large (%d bytes): %s" % [size, path])
		return false
	pending = path
	_update_ui()
	_preview.show_image(path)   # the preview shows it until it is answered (R-21)
	_tts.attach_image(read_b64())
	Log.log("UI: attached image %s (%d bytes)" % [path, size])
	return true


## The Remove button: the image must not reach the model at all.
func remove() -> void:
	_tts.detach_image()
	clear()


## The turn that carried the image is being answered: forget it here.
func clear() -> void:
	if pending.is_empty():
		return
	Log.log("UI: attachment cleared (%s)" % pending.get_file())
	pending = ""
	_tts.clear_attachment()
	_update_ui()
	_preview.hide_image()   # the preview goes back to the live capture (R-21)


## The attached file as base64, or "" (with a transcript notice) when it
## can no longer be read.
func read_b64() -> String:
	var fh := FileAccess.open(pending, FileAccess.READ)
	if fh == null:
		_transcript.append("", "(i) cannot re-open image: %s" % pending)
		return ""
	return Marshalls.raw_to_base64(fh.get_buffer(fh.get_length()))


func _update_ui() -> void:
	var has := not pending.is_empty()
	_label.visible = has
	_clear_btn.visible = has
	if has:
		_label.text = "Image: %s" % pending.get_file()
		_label.tooltip_text = pending
