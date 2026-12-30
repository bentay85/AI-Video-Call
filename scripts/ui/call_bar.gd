extends RefCounted
## The button bar at the bottom of the call (R-20): one round button per item
## with its name under it. Item = a container with "Button" and "Label".

const CallOptions := preload("res://scripts/ui/call_options.gd")

## How an item looks: microphone, camera and sharing are ON (blue: working) or
## OFF (red: not working); a panel is ON while open, else NORMAL (gray).
const NORMAL := "RoundButton"
const ON := "RoundOn"
const OFF := "RoundOff"


static func look(item: Node, text: String, icon: Texture2D, style: String,
		tooltip: String) -> void:
	var button: Button = item.get_node("Button")
	button.icon = icon
	button.theme_type_variation = style
	button.tooltip_text = tooltip
	(item.get_node("Label") as Label).text = text


## The camera's button; gray, and not to be pressed, without a camera (R-28).
static func look_camera(item: Node, on: bool, tooltip: String) -> void:
	(item.get_node("Button") as Button).disabled = not CallOptions.has_camera
	if not CallOptions.has_camera:
		look(item, "No camera", preload("res://assets/icons/camera_off.svg"),
			OFF, "No camera is connected. This button works once you plug one "
			+ "in")
	elif on:
		look(item, "Stop camera", preload("res://assets/icons/camera.svg"), ON,
			tooltip)
	else:
		look(item, "Camera", preload("res://assets/icons/camera_off.svg"), OFF,
			tooltip)
