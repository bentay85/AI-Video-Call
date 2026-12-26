extends Control
## The edge of a side panel, to drag it wider or narrower (R-20): a strip that
## changes the mouse pointer, with a line that lights up under it. The host
## does the resizing.

## Where the mouse is now, in window pixels, while the edge is dragged.
signal dragged(x: float)

const AppTheme := preload("res://scripts/ui/app_theme.gd")

var _held := false


func _ready() -> void:
	mouse_default_cursor_shape = CURSOR_HSIZE
	mouse_entered.connect(queue_redraw)
	mouse_exited.connect(queue_redraw)
	hidden.connect(func() -> void: _held = false)


func _gui_input(event: InputEvent) -> void:
	if event is InputEventMouseButton \
			and event.button_index == MOUSE_BUTTON_LEFT:
		_held = event.pressed
		queue_redraw()
		accept_event()
	elif event is InputEventMouseMotion and _held:
		dragged.emit(event.global_position.x)
		accept_event()


func _draw() -> void:
	if _held or Rect2(Vector2.ZERO, size).has_point(get_local_mouse_position()):
		draw_rect(Rect2(size.x / 2 - 1, 0, 2, size.y), AppTheme.ACCENT)
