extends RefCounted
## One line over the avatar for what the user must know while the transcript
## is closed (R-20): a passing notice, or a warning that stays until it is
## over (the microphone delivers no sound).

const SHOW_S := 8.0

var _box: Control
var _label: Label
var _warning := ""
var _left := 0.0


## `box` is UI/Root/Notice.
func _init(box: Control) -> void:
	_box = box
	_label = box.get_node("Label")
	_update("")


func show(text: String) -> void:
	_left = SHOW_S
	_update(text)


## "" = over.
func set_warning(text: String) -> void:
	_warning = text
	if _left <= 0.0:
		_update(_warning)


func poll(delta: float) -> void:
	if _left > 0.0:
		_left -= delta
		if _left <= 0.0:
			_update(_warning)


func _update(text: String) -> void:
	_label.text = text.trim_prefix("(!) ").trim_prefix("(i) ")
	_box.visible = not text.is_empty()
