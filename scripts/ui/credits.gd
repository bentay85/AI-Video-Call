extends PanelContainer
## Credits on the Setup page (R-30) for what is part of the app itself. What it
## downloads has its license in its own row, and the licenses here stand in the
## same column (requirement_row.gd).

const AppTheme := preload("res://scripts/ui/app_theme.gd")
const Row := preload("res://scripts/ui/requirement_row.gd")

const VTUBEME := "https://vtubeme.com"
const CC_BY := "https://creativecommons.org/licenses/by/4.0/"
const MAKER_WIDTH := 140
## CC BY asks for the maker, a link, the license and what was changed.
const PARTS := [
	{"name": "Avatars: \"Nova\" and \"Ember\"",
		"by": "VTubeMe", "url": VTUBEME,
		"license": "CC BY 4.0", "license_url": CC_BY,
		"note": "Modified for this app: the 15 mouth shapes were renamed and "
			+ "registered as expressions for better lipsync. The geometry "
			+ "is unchanged."},
	{"name": "Godot Engine", "by": "Godot contributors",
		"url": "https://godotengine.org",
		"license": "MIT", "license_url": "https://godotengine.org/license"},
	{"name": "godot-vrm, loads the avatars", "by": "V-Sekai",
		"url": "https://github.com/V-Sekai/godot-vrm",
		"license": "MIT", "license_url":
			"https://github.com/V-Sekai/godot-vrm/blob/master/addons/vrm/LICENSE"},
	{"name": "Godot MToon shader", "by": "V-Sekai, Masataka SUMI",
		"url": "https://github.com/V-Sekai/Godot-MToon-Shader",
		"license": "MIT", "license_url":
			"https://github.com/V-Sekai/godot-vrm/blob/master/addons/Godot-MToon-Shader/LICENSE"},
]


## One line; what was changed is under the mouse.
class Part extends PanelContainer:
	var license: LinkButton
	var slot: Control   # as wide as the buttons in the sections above

	func _init(part: Dictionary) -> void:
		mouse_filter = MOUSE_FILTER_PASS
		tooltip_text = String(part.get("note", ""))
		Row.light_up_under_mouse(self)
		var line := HBoxContainer.new()
		line.add_theme_constant_override("separation", Row.GAP)
		line.custom_minimum_size.y = Row.BUTTON.y
		var title := Row._label(part["name"], "")
		title.size_flags_horizontal = SIZE_EXPAND_FILL
		title.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		var maker := _link(part["by"], part["url"],
			"Made by %s\n%s" % [part["by"], part["url"]], MAKER_WIDTH)
		license = _link("License", part["license_url"],
			"Read the license: %s" % part["license"], Row.LICENSE_WIDTH)
		slot = _space(Row.BUTTON.x)
		for c in [_space(Row.LIGHT.x), title, maker, license,
				_space(Row.STATE_WIDTH), slot]:
			line.add_child(c)
		add_child(line)

	func _make_custom_tooltip(for_text: String) -> Object:
		var label := Row.wrapped(for_text)
		label.theme = AppTheme.build()
		return label

	static func _space(width: float) -> Control:
		var space := Control.new()
		space.custom_minimum_size.x = width
		space.mouse_filter = MOUSE_FILTER_IGNORE
		return space

	static func _link(text: String, url: String, tip: String,
			width: float) -> LinkButton:
		var link := LinkButton.new()
		link.text = text
		link.uri = url
		link.tooltip_text = tip
		link.underline = LinkButton.UNDERLINE_MODE_ON_HOVER
		link.custom_minimum_size.x = width
		link.size_flags_vertical = SIZE_SHRINK_CENTER
		return link


var parts: Array[Part] = []


func _init() -> void:
	name = "Credits"
	theme_type_variation = "Card"
	mouse_filter = MOUSE_FILTER_PASS
	var lines := VBoxContainer.new()
	lines.add_theme_constant_override("separation", 2)
	var title := Row._label("Credits", "Heading")
	title.add_theme_font_size_override("font_size", 15)
	lines.add_child(title)
	for entry: Dictionary in PARTS:
		var part := Part.new(entry)
		parts.append(part)
		lines.add_child(part)
	add_child(lines)


## The sections above have a column of buttons, or not.
func show_button_column(on: bool) -> void:
	for part in parts:
		part.slot.visible = on
