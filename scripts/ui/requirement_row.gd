extends PanelContainer
## One dependency or model on the Setup page (R-23): light, name, size, license
## link, state and button in one line, progress below it while it downloads.
## What it is for, where it comes from and where it goes is in the card that
## appears under the mouse.

signal pressed

const AppTheme := preload("res://scripts/ui/app_theme.gd")
const Requirements := preload("res://scripts/setup/requirements.gd")
const CARD_WIDTH := 460.0
## Columns that the credits below keep to as well (credits.gd).
const GAP := 12
const LIGHT := Vector2(10, 10)
const LICENSE_WIDTH := 56
const STATE_WIDTH := 110
const BUTTON := Vector2(92, 28)

var light := Panel.new()
var state := Label.new()
var button := Button.new()
var slot := Control.new()   # keeps the button's column when it is hidden
var license := LinkButton.new()
var bar := ProgressBar.new()
var note := Label.new()

var _item: Dictionary
var _folder: String   # as Windows shows it, "" = installed by NVIDIA's setup
var _problem := ""


func _init(item: Dictionary, folder: String) -> void:
	_item = item
	_folder = folder
	name = String(item["id"])
	mouse_filter = MOUSE_FILTER_PASS
	light_up_under_mouse(self)
	var lines := VBoxContainer.new()
	var head := HBoxContainer.new()
	head.add_theme_constant_override("separation", GAP)
	head.custom_minimum_size.y = BUTTON.y
	light.custom_minimum_size = LIGHT
	light.size_flags_vertical = SIZE_SHRINK_CENTER
	light.mouse_filter = MOUSE_FILTER_IGNORE
	var title := _label(String(item["name"]), "")
	title.size_flags_horizontal = SIZE_EXPAND_FILL
	title.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	var bytes := Requirements.download_size(item)
	var size_label := _label(
		Requirements.size_text(bytes) if bytes > 0 else "", "Dim")
	size_label.custom_minimum_size.x = 56
	size_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_RIGHT
	_make_license()
	state.custom_minimum_size.x = STATE_WIDTH
	button.custom_minimum_size = BUTTON
	button.pressed.connect(func() -> void: pressed.emit())
	slot.custom_minimum_size = BUTTON
	slot.mouse_filter = MOUSE_FILTER_IGNORE
	slot.add_child(button)
	for c in [light, title, size_label, license, state, slot]:
		head.add_child(c)
	bar.show_percentage = false
	bar.custom_minimum_size.y = 6
	bar.mouse_filter = MOUSE_FILTER_IGNORE
	bar.visible = false
	note.theme_type_variation = "Dim"
	note.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	note.visible = false
	for c in [head, bar, note]:
		lines.add_child(c)
	add_child(lines)
	set_state(AppTheme.DIM, "", "")


func set_state(color: Color, text: String, problem: String) -> void:
	light.add_theme_stylebox_override("panel", AppTheme.box(color, 5))
	set_place(color, text, problem)


## The words without the light, which is about the files: also where a loaded
## model runs (R-24). `why` is for the card.
func set_place(color: Color, text: String, why: String) -> void:
	_problem = why
	state.text = text
	state.add_theme_color_override("font_color", color)
	# also what makes Godot ask for the card
	tooltip_text = "\n".join(details().map(
		func(d: Array) -> String: return "%s: %s" % d))


## [caption, text] pairs, in the order the card shows them.
func details() -> Array:
	var out := [["About", String(_item["purpose"])]]
	if _item.has("tested_version"):
		var here := Requirements.driver_version()
		out.append(["Version", "%s installed, %s or newer needed" % [
			here if here != "" else "unknown", _item["tested_version"]]])
	for url in Requirements.urls(_item):
		out.append(["From", url])
	out.append(["To", _folder if _folder != ""
		else "Windows, by NVIDIA's own setup program"])
	if _problem != "":
		out.append(["Status", _problem])
	return out


func _make_custom_tooltip(_for_text: String) -> Object:
	var card := VBoxContainer.new()
	card.theme = AppTheme.build()
	card.add_theme_constant_override("separation", 8)
	card.add_child(_label(String(_item["name"]), "Heading"))
	var grid := GridContainer.new()
	grid.columns = 2
	grid.add_theme_constant_override("h_separation", 14)
	grid.add_theme_constant_override("v_separation", 6)
	for d in details():
		var caption := _label(d[0], "Dim")
		caption.size_flags_vertical = SIZE_SHRINK_BEGIN
		grid.add_child(caption)
		grid.add_child(wrapped(d[1]))
	card.add_child(grid)
	return card


## A tooltip is sized before its labels wrap, so the size is worked out here.
static func wrapped(text: String) -> Label:
	var label := _label(text, "")
	label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	var theme_used := AppTheme.build()
	label.custom_minimum_size = (theme_used.default_font
		.get_multiline_string_size(text, HORIZONTAL_ALIGNMENT_LEFT, CARD_WIDTH,
			AppTheme.FONT_SIZE, -1, TextServer.BREAK_MANDATORY
			| TextServer.BREAK_WORD_BOUND | TextServer.BREAK_ADAPTIVE)
		+ Vector2(2, 0)).ceil()
	return label


static func _label(text: String, variation: String) -> Label:
	var label := Label.new()
	label.text = text
	label.theme_type_variation = variation
	return label


## One license opens at once; several are offered in a list.
func _make_license() -> void:
	var all: Array = _item.get("licenses", [])
	license.text = "License" if all.size() == 1 else "Licenses"
	license.custom_minimum_size.x = LICENSE_WIDTH
	license.size_flags_vertical = SIZE_SHRINK_CENTER
	license.underline = LinkButton.UNDERLINE_MODE_ON_HOVER
	license.visible = not all.is_empty()
	if all.size() == 1:
		license.uri = all[0]["url"]
		license.tooltip_text = "Read the license: %s" % all[0]["name"]
		return
	license.tooltip_text = "Read the licenses of the %d parts" % all.size()
	var menu := PopupMenu.new()
	menu.name = "Menu"
	for l in all:
		menu.add_item(l["name"])
	menu.index_pressed.connect(
		func(i: int) -> void: OS.shell_open(all[i]["url"]))
	license.add_child(menu)
	license.pressed.connect(func() -> void:
		menu.popup(Rect2i(Vector2i(license.get_screen_position()
			+ Vector2(0, license.size.y)), Vector2i.ZERO)))


static func light_up_under_mouse(row: PanelContainer) -> void:
	var show := func(on: bool) -> void:
		row.add_theme_stylebox_override("panel", AppTheme.box(
			AppTheme.RAISED if on else Color.TRANSPARENT, 5,
			Color.TRANSPARENT, 8, 3))
	show.call(false)
	row.mouse_entered.connect(show.bind(true))
	row.mouse_exited.connect(show.bind(false))
