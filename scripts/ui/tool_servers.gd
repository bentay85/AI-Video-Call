extends VBoxContainer
## The list of MCP servers on the page Tools of the settings (R-36): each with
## its state, whether it asks before it changes something, and Remove; below
## them the fields to add one. The values live in settings_panel.gd.

const SettingsPanel := preload("res://scripts/ui/settings_panel.gd")

const COLORS := {"ready": Color(0.45, 0.80, 0.45),
	"failed": Color(0.95, 0.45, 0.40), "connecting": Color(0.95, 0.80, 0.15)}
const LABEL_WIDTH := 170

var name_edit := LineEdit.new()
var target_edit := LineEdit.new()
var token_edit := LineEdit.new()
var add_button := Button.new()
var rows := VBoxContainer.new()

var _settings: SettingsPanel
var _states := {}    # name -> {"state", "message", "tools"} from the backend


func _init(settings: SettingsPanel) -> void:
	_settings = settings
	name = "Servers"
	add_theme_constant_override("separation", 8)
	var tip := "Programs that give the avatar tools through the Model Context " \
		+ "Protocol (MCP), such as your smart home, files or calendar.\n" \
		+ "A server gets what the avatar asks it, and a command runs with " \
		+ "your rights: only add what you trust"
	add_child(_text("Tool servers", "Heading", tip))
	rows.add_theme_constant_override("separation", 6)
	add_child(rows)
	_field("Name", name_edit, "What you call it", "Home")
	_field("Address or command", target_edit, "The address of a running "
		+ "server, or the command that starts one on this PC.\nVariables can "
		+ "stand before the command: API_KEY=abc npx -y some-server",
		"http://... or npx -y ...")
	_field("Access token", token_edit, "Only for an address that asks for one. "
		+ "It is stored on this PC in settings.json, readable for whoever "
		+ "can open that file", "none")
	token_edit.secret = true
	add_button.text = "Add"
	add_button.theme_type_variation = "PrimaryButton"
	add_button.custom_minimum_size = Vector2(90, 28)
	add_button.size_flags_horizontal = SIZE_SHRINK_END
	add_button.tooltip_text = "Connect to this server now. Gray = the name or " \
		+ "address is missing, or the name is taken"
	add_button.pressed.connect(_on_add)
	add_child(add_button)
	for edit: LineEdit in [name_edit, target_edit]:
		edit.text_changed.connect(func(_t: String) -> void: _refresh_button())
	_refresh_button()
	refresh()


## What the backend says about each server, web search included.
func show_states(servers: Array) -> void:
	_states.clear()
	for server: Dictionary in servers:
		_states[String(server.get("name", ""))] = server
	refresh()


func refresh() -> void:
	for row in rows.get_children():
		rows.remove_child(row)
		row.queue_free()
	if _settings.settings["tools"]["search"] and _states.has(SettingsPanel.SEARCH):
		rows.add_child(_row({"name": SettingsPanel.SEARCH}))
	for server: Dictionary in _settings.settings["servers"]:
		rows.add_child(_row(server))
	if rows.get_child_count() == 0:
		rows.add_child(_text("None yet", "Dim", "Add one below"))


func _row(server: Dictionary) -> Control:
	var id: String = server["name"]
	var own := server.has("target")   # not the built-in web search
	var state: Dictionary = _states.get(id, {})
	var kind := String(state.get("state", "connecting"))
	var tools: Array = state.get("tools", [])
	var row := HBoxContainer.new()
	row.add_theme_constant_override("separation", 10)
	var title := _text(id, "", String(server.get("target",
		"Exa, mcp.exa.ai")))
	title.custom_minimum_size.x = LABEL_WIDTH
	title.clip_text = true
	row.add_child(title)
	var what: String = {"ready": "%d tool%s" % [tools.size(),
		"" if tools.size() == 1 else "s"], "failed": "Does not work"}.get(
		kind, "Connecting")
	var status := _text(what, "", ", ".join(tools) if kind == "ready"
		and not tools.is_empty() else String(state.get("message", ""))
		+ ". It is tried again by itself" if kind == "failed"
		else "The first start of a command can take a minute")
	status.add_theme_color_override("font_color", COLORS.get(kind,
		COLORS["connecting"]))
	status.size_flags_horizontal = SIZE_EXPAND_FILL
	row.add_child(status)
	if not own:
		return row
	var ask := CheckBox.new()
	ask.name = "Ask"
	ask.text = "Ask first"
	ask.button_pressed = server["ask"]
	ask.tooltip_text = "The avatar asks for your yes before a tool that " \
		+ "changes something. Tools that say they only read are used at once"
	ask.toggled.connect(func(on: bool) -> void:
		_settings.set_server_asks(id, on))
	row.add_child(ask)
	var remove := Button.new()
	remove.name = "Remove"
	remove.text = "Remove"
	remove.tooltip_text = "Disconnect and forget this server"
	remove.pressed.connect(func() -> void:
		_settings.remove_server(id)
		refresh()
		_refresh_button())
	row.add_child(remove)
	return row


func _on_add() -> void:
	_settings.add_server(name_edit.text, target_edit.text, token_edit.text)
	for edit: LineEdit in [name_edit, target_edit, token_edit]:
		edit.text = ""
	refresh()
	_refresh_button()


func _refresh_button() -> void:
	add_button.disabled = not _settings.can_add_server(name_edit.text,
		target_edit.text)


func _field(text: String, edit: LineEdit, tip: String, hint: String) -> void:
	var row := HBoxContainer.new()
	row.add_theme_constant_override("separation", 10)
	var label := _text(text, "", tip)
	label.custom_minimum_size.x = LABEL_WIDTH
	row.add_child(label)
	edit.tooltip_text = tip
	edit.placeholder_text = hint
	edit.custom_minimum_size = Vector2(130, 28)
	edit.size_flags_horizontal = SIZE_EXPAND_FILL
	row.add_child(edit)
	add_child(row)


static func _text(text: String, variation: String, tip: String) -> Label:
	var label := Label.new()
	label.text = text
	label.theme_type_variation = variation
	label.mouse_filter = MOUSE_FILTER_PASS
	label.tooltip_text = tip
	return label
