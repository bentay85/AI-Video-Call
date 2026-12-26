extends RefCounted
## The button bar at the bottom of the call (R-20): one round button per item
## with its name under it. Item = a container with "Button" and "Label".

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
