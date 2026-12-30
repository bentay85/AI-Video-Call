extends RefCounted
## The one look of both pages (R-25): colors, fonts and control styles.
## build() returns the shared Theme; its type variations are
##   PrimaryButton  the next step      DangerButton  stops something
##   RoundButton / RoundOn / RoundOff   the call bar (call_bar.gd)
##   SideButton     an entry of a list, blue while it is the open one
##   Card           a raised panel     Heading / Dim  label styles
##   Dialog         a box over the page (no name of a Godot class: refused)

const FONT_SIZE := 13

const BG := Color("14171c")
const SURFACE := Color("1b1f26")
const RAISED := Color("262c36")
const HOVER := Color("303845")
const BORDER := Color("333b47")
const TEXT := Color("e6e9ee")
const DIM := Color("98a2b0")
const DISABLED := Color("5f6875")
const ACCENT := Color("3b7ddd")
const LINK := Color("7fb0f5")
const DANGER := Color("b3383c")

static var _theme: Theme


static func build() -> Theme:
	if _theme == null:
		_theme = _make()
	return _theme


static func font(weight := 400) -> Font:
	var f := SystemFont.new()
	f.font_names = PackedStringArray(["Segoe UI", "Open Sans", "sans-serif"])
	f.font_weight = weight
	return f


static func box(color: Color, radius := 5, border := Color.TRANSPARENT,
		pad_x := 10, pad_y := 4) -> StyleBoxFlat:
	var s := StyleBoxFlat.new()
	s.bg_color = color
	s.set_corner_radius_all(radius)
	if border.a > 0.0:
		s.border_color = border
		s.set_border_width_all(1)
	s.content_margin_left = pad_x
	s.content_margin_right = pad_x
	s.content_margin_top = pad_y
	s.content_margin_bottom = pad_y
	return s


static func _make() -> Theme:
	var t := Theme.new()
	t.default_font = font()
	t.default_font_size = FONT_SIZE
	t.set_color("font_color", "Label", TEXT)
	t.set_color("default_color", "RichTextLabel", TEXT)
	for type in ["Button", "OptionButton"]:
		_button(t, type, RAISED, HOVER, BORDER)
	for variation in [["PrimaryButton", ACCENT], ["DangerButton", DANGER]]:
		var color: Color = variation[1]
		t.set_type_variation(variation[0], "Button")
		_button(t, variation[0], color, color.lightened(0.12), color)
		t.set_font("font", variation[0], font(600))
	for variation in [["RoundButton", RAISED], ["RoundOn", ACCENT],
			["RoundOff", DANGER]]:
		var color: Color = variation[1]
		t.set_type_variation(variation[0], "Button")
		_button(t, variation[0], color, color.lightened(0.12), color)
		for state in ["normal", "hover", "pressed", "disabled", "focus"]:
			var style: StyleBoxFlat = t.get_stylebox(state, variation[0])
			style.set_corner_radius_all(24)
			style.content_margin_left = 4
			style.content_margin_right = 4
	t.set_type_variation("SideButton", "Button")
	_button(t, "SideButton", Color.TRANSPARENT, HOVER, Color.TRANSPARENT)
	for state in ["pressed", "hover_pressed"]:
		t.set_stylebox(state, "SideButton", box(ACCENT, 5))
	for state in ["normal", "hover", "pressed", "hover_pressed", "disabled"]:
		t.set_stylebox(state, "CheckButton",
			box(Color.TRANSPARENT, 5, Color.TRANSPARENT, 0))
	# room for the arrow
	for state in ["normal", "hover", "pressed", "disabled"]:
		t.get_stylebox(state, "OptionButton").content_margin_left = 8
		t.get_stylebox(state, "OptionButton").content_margin_right = 4

	t.set_stylebox("normal", "LineEdit", box(BG, 5, BORDER, 8))
	t.set_stylebox("read_only", "LineEdit", box(SURFACE, 5, BORDER, 8))
	t.set_stylebox("focus", "LineEdit", _outline())
	t.set_color("font_color", "LineEdit", TEXT)
	t.set_color("font_placeholder_color", "LineEdit", DISABLED)

	t.set_stylebox("normal", "TextEdit", box(BG, 5, BORDER, 8, 6))
	t.set_stylebox("focus", "TextEdit", _outline())
	t.set_color("font_color", "TextEdit", TEXT)
	t.set_constant("line_spacing", "TextEdit", 3)

	t.set_type_variation("Card", "PanelContainer")
	t.set_stylebox("panel", "Card", box(SURFACE, 8, BORDER, 14, 12))
	t.set_type_variation("Dialog", "PanelContainer")
	var window := box(SURFACE, 10, BORDER, 1, 1)
	window.shadow_color = Color(0, 0, 0, 0.45)
	window.shadow_size = 18
	t.set_stylebox("panel", "Dialog", window)
	t.set_type_variation("Notice", "PanelContainer")
	t.set_stylebox("panel", "Notice", box(RAISED, 8, BORDER, 14, 8))
	t.set_type_variation("Heading", "Label")
	t.set_font("font", "Heading", font(600))
	t.set_color("font_color", "Heading", TEXT)
	t.set_type_variation("Dim", "Label")
	t.set_color("font_color", "Dim", DIM)

	t.set_color("font_color", "LinkButton", LINK)
	t.set_color("font_hover_color", "LinkButton", LINK.lightened(0.25))
	t.set_color("font_pressed_color", "LinkButton", LINK)
	t.set_stylebox("focus", "LinkButton", _outline())

	t.set_stylebox("background", "ProgressBar", box(BG, 4, BORDER, 0, 0))
	t.set_stylebox("fill", "ProgressBar", box(ACCENT, 4, Color.TRANSPARENT, 0, 0))

	t.set_stylebox("panel", "PopupMenu", box(RAISED, 6, BORDER, 6, 6))
	t.set_stylebox("hover", "PopupMenu", box(ACCENT, 4))
	t.set_color("font_color", "PopupMenu", TEXT)
	t.set_constant("v_separation", "PopupMenu", 6)
	t.set_stylebox("panel", "TooltipPanel", box(RAISED, 6, BORDER, 12, 10))
	t.set_color("font_color", "TooltipLabel", TEXT)

	for bar in ["VScrollBar", "HScrollBar"]:
		t.set_stylebox("scroll", bar, box(Color.TRANSPARENT, 4, Color.TRANSPARENT, 4, 4))
		t.set_stylebox("grabber", bar, box(BORDER, 4, Color.TRANSPARENT, 4, 4))
		for state in ["grabber_highlight", "grabber_pressed"]:
			t.set_stylebox(state, bar, box(DISABLED, 4, Color.TRANSPARENT, 4, 4))
	return t


static func _button(t: Theme, type: String, color: Color, hover: Color,
		border: Color) -> void:
	t.set_stylebox("normal", type, box(color, 5, border))
	t.set_stylebox("hover", type, box(hover, 5, border))
	t.set_stylebox("pressed", type, box(color.darkened(0.2), 5, border))
	t.set_stylebox("disabled", type, box(SURFACE, 5, BORDER))
	t.set_stylebox("focus", type, _outline())
	t.set_constant("h_separation", type, 8)
	for state in ["font_color", "font_hover_color", "font_pressed_color",
			"font_focus_color", "font_hover_pressed_color"]:
		t.set_color(state, type, TEXT)
	t.set_color("font_disabled_color", type, DISABLED)


## Keyboard focus: a line around the control, nothing filled.
static func _outline() -> StyleBoxFlat:
	var s := box(Color.TRANSPARENT, 5, LINK)
	s.draw_center = false
	return s
