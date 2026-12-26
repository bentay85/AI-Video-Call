extends RefCounted
## The app's window (R-21). It starts maximised (project.godot) and resizes
## freely. Both pages call `setup()`; size and place carry over between them.

const TITLE := "AI Video Call"
const MIN_SIZE := Vector2i(760, 600)
## While the screen is shared (R-27).
const SMALL_SIZE := Vector2i(340, 420)
const SMALL_MIN := Vector2i(240, 300)
const SMALL_MARGIN := 16


static func setup(win: Window) -> void:
	win.min_size = MIN_SIZE
	# Not Window.title: that adds "(DEBUG)" when the app runs from the editor
	# build of Godot, which is how it is started today.
	DisplayServer.window_set_title(TITLE)


## The monitor the app is on as {x, y, width, height}, in the pixels the
## backend grabs: 0,0 is the primary monitor's corner. Godot counts from the
## leftmost and topmost monitor instead.
static func monitor_area(win: Window) -> Dictionary:
	var at := DisplayServer.screen_get_position(win.current_screen) \
		- DisplayServer.screen_get_position(DisplayServer.get_primary_screen())
	var size := DisplayServer.screen_get_size(win.current_screen)
	return {"x": at.x, "y": at.y, "width": size.x, "height": size.y}


## A small window in the corner of its monitor, over all others and not in any
## picture of the screen. Returns what grow() needs to undo it.
static func shrink(win: Window) -> Dictionary:
	var before := {"mode": win.mode, "size": win.size, "position": win.position}
	var area := DisplayServer.screen_get_usable_rect(win.current_screen)
	win.exclude_from_capture = true
	win.mode = Window.MODE_WINDOWED
	win.min_size = SMALL_MIN
	win.size = SMALL_SIZE
	win.position = area.end - SMALL_SIZE - Vector2i.ONE * SMALL_MARGIN
	win.always_on_top = true
	return before


## Back to how it was, on the monitor the small window is on now.
static func grow(win: Window, before: Dictionary) -> void:
	win.always_on_top = false
	win.min_size = MIN_SIZE
	if before["mode"] == Window.MODE_WINDOWED:
		win.size = before["size"]
		win.position = before["position"]
	else:
		# the size it has when the user leaves the maximised state
		var area := DisplayServer.screen_get_usable_rect(win.current_screen)
		win.size = Vector2i(
			ProjectSettings.get_setting("display/window/size/viewport_width"),
			ProjectSettings.get_setting("display/window/size/viewport_height"))
		win.position = area.position + (area.size - win.size) / 2
		win.mode = before["mode"]
	win.exclude_from_capture = false
