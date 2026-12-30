extends PanelContainer
## The settings (R-20, R-32): a box in the middle of either page. The list on
## its left picks a model, the rest shows what can be changed about it. In a
## call a first page, General, has the user's name, microphone, speakers and what
## to share;
## on the Setup page those are on the page itself.
##
## The values live in settings_panel.gd. The host places the box, shows and
## hides it (`visible`) and does so too on `closed`.

signal closed

const AppTheme := preload("res://scripts/ui/app_theme.gd")
const SettingsPanel := preload("res://scripts/ui/settings_panel.gd")
const Requirements := preload("res://scripts/setup/requirements.gd")

const ToolServers := preload("res://scripts/ui/tool_servers.gd")

const AdvancedPage := preload("res://scripts/ui/advanced_page.gd")

const FULL_SIZE := Vector2(720, 620)
const MARGIN := 16.0
const SIDEBAR_WIDTH := 150
const LABEL_WIDTH := 170
const CONTROL := Vector2(130, 28)

const GENERAL := "general"
const QWEN := "qwen"
const TOOLS := "tools"
const ADVANCED := "advanced"

## One page per model, and one for the logs. A row edits settings[section][key]; the default there
## says what kind of control it gets, SettingsStore.RANGES its limits.
const MODELS := [
	{"id": QWEN, "name": "Qwen4",
	"about": "Writes the replies and looks at the pictures. "
		+ "A change counts from the next reply on.",
	"rows": [
		{"section": "sampling", "key": "temperature", "label": "Temperature",
		"step": 0.05, "tip": "How varied the replies are: 0 = the same "
			+ "wording every time, higher = more surprising"},
		{"section": "sampling", "key": "top_p", "label": "Top P",
		"step": 0.01, "tip": "Only the likeliest words that together reach "
			+ "this share are considered. Lower = safer wording, 1 = off"},
		{"section": "sampling", "key": "top_k", "label": "Top K",
		"step": 1, "tip": "Only this many of the likeliest words are "
			+ "considered. 0 = no limit"},
		{"section": "sampling", "key": "min_p", "label": "Min P",
		"step": 0.01, "tip": "Leaves out words less likely than this share of "
			+ "the likeliest one. 0 = off"},
		{"section": "sampling", "key": "repeat_penalty",
		"label": "Repeat penalty", "step": 0.05,
		"tip": "Makes words that were just used less likely. 1 = off"},
		{"section": "sampling", "key": "presence_penalty",
		"label": "Presence penalty", "step": 0.1,
		"tip": "Pushes towards new words and topics, and makes replies "
			+ "longer than asked for. Raise it if the avatar repeats itself. 0 = off"},
		{"section": "sampling", "key": "max_tokens", "label": "Max tokens",
		"step": 1, "tip": "Longest allowed reply, roughly 0.75 words per "
			+ "token. A longer one is cut off"},
		{"section": "vision", "key": "megapixels", "label": "Picture size",
		"step": 0.1, "suffix": "MP", "tip": "Larger pictures of your camera, "
			+ "your screen or an image you drop are shrunk to this many "
			+ "megapixels. More = smaller text can be read, but slower "
			+ "replies"},
	]},
	{"id": "memory", "name": "Memory",
	"about": "How much of the conversation Qwen4 remembers. The transcript "
		+ "keeps everything.",
	"rows": [
		{"section": "context", "key": "length", "label": "Context length",
		"choices": [[8192, "8,192 tokens"], [16384, "16,384 (+0.2 GB)"],
			[32768, "32,768 (+0.6 GB)"], [65536, "65,536 (+1.4 GB)"],
			[131072, "131,072 (+3 GB)"]],
		"tip": "How much of the conversation Qwen4 can hold: words, "
			+ "pictures and its reply. A token is about 0.75 words. Longer "
			+ "takes more graphics memory.\nQwen4 is loaded again for it: on "
			+ "the Setup page when you close the settings, in a call after it"},
		{"section": "context", "key": "history", "label": "Forget old turns",
		"choices": [["full", "When it is full"], ["turns", "After a number"]],
		"tip": "What you and the avatar said first is forgotten first: "
			+ "only when the context is full, or after the number of turns "
			+ "below"},
		{"section": "context", "key": "turns", "label": "Turns remembered",
		"step": 1, "tip": "A turn is what you said and the reply to it. "
			+ "Older ones are forgotten"},
		{"section": "context", "key": "pictures", "label": "Pictures kept",
		"choices": [[1, "Only the latest"], [2, "2"], [3, "3"], [5, "5"],
			[10, "10"], [0, "As many as fit"]],
		"tip": "How many pictures Qwen4 can look back at. Each takes as much "
			+ "room as about 400 words (at 0.5 MP). When the context is full, old "
			+ "pictures go before old words"},
	]},
	{"id": "cohere", "name": "Cohere",
	"about": "Writes down what you say.",
	"rows": [
		{"section": "stt", "key": "device", "label": "Runs on",
		"choices": [["gpu", "Graphics card"], ["cpu", "Processor"]],
		"tip": "The processor frees 1.6 GB of graphics memory, but is slow: "
			+ "about 2.5 s more to wait for every second you spoke. A change "
			+ "takes a few seconds"},
	]},
	{"id": "kokoro", "name": "Kokoro",
	"about": "Speaks the replies. Its voice is chosen under AI Avatar "
		+ "Settings on the Setup page and stays for the whole call.",
	"rows": [
		{"section": "tts", "key": "speed", "label": "Speaking speed",
		"step": 0.05, "suffix": "x",
		"tip": "1 = normal. Counts from the next sentence on"},
	]},
	{"id": "silero", "name": "Silero",
	"about": "Listens for speech: when you start, and when you are done.",
	"rows": [
		{"section": "vad", "key": "threshold", "label": "Speech threshold",
		"step": 0.01, "tip": "How clear your speech must be to count as "
			+ "speaking. Raise it when noises interrupt the avatar, lower it "
			+ "when it does not hear you"},
		{"section": "vad", "key": "min_speech_ms", "label": "Shortest speech",
		"step": 32, "suffix": "ms", "tip": "A sound must last this long to "
			+ "count as speech. Too long and a short \"no\" is missed, too "
			+ "short and typing on the keyboard interrupts the avatar"},
		{"section": "vad", "key": "min_silence_ms",
		"label": "Pause that ends a turn", "step": 50, "suffix": "ms",
		"tip": "So much silence means that you are done. Shorter = faster "
			+ "replies, but a pause for thought cuts you off"},
		{"section": "vad", "key": "max_utterance_s", "label": "Longest turn",
		"step": 1, "suffix": "s", "tip": "After this long without a pause "
			+ "the avatar answers what you said so far"},
		{"section": "echo", "key": "enabled", "label": "Cancel echo",
		"tip": "Takes out of the microphone what the speakers play, so that "
			+ "the avatar does not hear itself and stop. With headphones it "
			+ "changes nothing"},
		{"section": "wake", "key": "enabled", "label": "Wait for its name",
		"tip": "The avatar answers only after you said its name, which you "
			+ "choose on the Setup page. It then goes on answering until you "
			+ "say goodbye with its name, such as \"Bye, Jane\". Before that, "
			+ "nothing you say is kept"},
	]},
	{"id": TOOLS, "name": "Tools",
	"about": "What the avatar can use besides talking. It decides itself when "
		+ "a tool helps, and the transcript shows every use.",
	"rows": [
		{"section": "tools", "key": "search", "label": "Web search",
		"tip": "The avatar searches the web and reads pages when it needs to. "
			+ "The search words and the addresses of the pages leave this PC: "
			+ "they go to Exa (exa.ai), free and without a login. Exa can "
			+ "refuse when it is asked too often; the avatar then says so"},
	]},
	{"id": ADVANCED, "name": "Advanced", "setup_only": true,
	"about": "Newer versions than this app was tested with, and other language "
		+ "models. They are loaded when you close the settings.",
	"rows": [
		{"section": "advanced", "key": "enabled", "label": "Advanced mode",
		"tip": "Off: everything runs in the tested versions, which always stay "
			+ "on this PC"},
	]},
	{"id": "logs", "name": "Logs",
	"about": "Files in the folder \"logs\" of this app, for finding out why "
		+ "something does not work. They stay on this PC.",
	"rows": [
		{"section": "logs", "key": "enabled", "label": "Write logs",
		"tip": "Counts from the next start of the app on. The logs contain "
			+ "what you and the avatar say. Every start deletes those of "
			+ "the one before, also when this is off"},
	]},
]

## Set on the General page only.
var name_edit: LineEdit
var location_edit: LineEdit
var language_picker: OptionButton
var mic_picker: OptionButton
var speaker_picker: OptionButton
var share_picker: OptionButton
var audio_warning: Label

var servers: ToolServers
var advanced: AdvancedPage   # null in a call
var prompt_edit: TextEdit
var prompt_update: Button
var controls := {}   # "section/key" -> its control
var tabs := {}       # page id -> its button in the sidebar
var pages := {}      # page id -> its rows
var page := ""       # the open one

var _settings: SettingsPanel
var _filling := false
var _fit_warning: Label   # the context is too long for the graphics card
var _area := Rect2()
var _title := _label("", "Heading")
var _about := _label("", "Dim")
var _scroll := ScrollContainer.new()
var _page_box := VBoxContainer.new()
var _sidebar := VBoxContainer.new()
var _group := ButtonGroup.new()


func _init(settings: SettingsPanel, in_call := false) -> void:
	_settings = settings
	name = "SettingsWindow"
	visible = false
	theme_type_variation = "Dialog"
	_build_frame()
	if in_call:
		_add_general()
	for model: Dictionary in MODELS:
		if in_call and model.has("setup_only"):
			continue
		var box := _add_page(model["id"], model["name"], model["about"])
		if model["id"] == QWEN:
			_add_prompt(box)
		for row: Dictionary in model["rows"]:
			_add_row(box, row["label"], _make_control(row), row["tip"])
			if row["section"] == "context" and row["key"] == "length":
				_add_fit_warning(box)
		if model["id"] == ADVANCED:
			advanced = AdvancedPage.new(settings)
			box.add_child(advanced)
		elif model["id"] == TOOLS:
			box.add_child(_label("Off: nothing you say leaves this PC. On: what "
				+ "it searches for does", "Dim"))
			box.get_child(-1).mouse_filter = MOUSE_FILTER_PASS
			box.get_child(-1).tooltip_text = "Your voice, camera and screen " \
				+ "are never sent"
			servers = ToolServers.new(settings)
			box.add_child(servers)
		else:
			_add_reset(box, model)
	_fill()
	_fill_prompt()
	minimum_size_changed.connect(_fit)
	open_page(GENERAL if in_call else QWEN)


## Centered in `area`, smaller where that has no room for it.
func place(area: Rect2) -> void:
	_area = area
	_fit()


## Again whenever the least size changes: a text that wraps asks for far too
## much height until it knows its width, and a box does not shrink by itself.
func _fit() -> void:
	if not _area.has_area():
		return
	size = FULL_SIZE.min(_area.size - Vector2.ONE * 2 * MARGIN)
	position = (_area.get_center() - size / 2).round()


func open_page(id: String) -> void:
	page = id
	for other: String in pages:
		pages[other].visible = other == id
		tabs[other].set_pressed_no_signal(other == id)
	var tab: Button = tabs[id]
	_title.text = tab.text
	_about.text = tab.tooltip_text
	_scroll.scroll_vertical = 0


func _unhandled_key_input(event: InputEvent) -> void:
	if visible and event.is_action_pressed("ui_cancel"):
		get_viewport().set_input_as_handled()
		closed.emit()


# --------------------------------------------------------------------- parts

func _build_frame() -> void:
	var columns := HBoxContainer.new()
	columns.add_theme_constant_override("separation", 0)
	var side := PanelContainer.new()
	var look := AppTheme.box(AppTheme.BG, 0, Color.TRANSPARENT, 10, 14)
	look.corner_radius_top_left = 9
	look.corner_radius_bottom_left = 9
	side.add_theme_stylebox_override("panel", look)
	side.custom_minimum_size.x = SIDEBAR_WIDTH
	_sidebar.add_theme_constant_override("separation", 4)
	side.add_child(_sidebar)
	columns.add_child(side)

	var main := MarginContainer.new()
	main.size_flags_horizontal = SIZE_EXPAND_FILL
	for edge in ["left", "top", "right", "bottom"]:
		main.add_theme_constant_override("margin_" + edge, int(MARGIN))
	var lines := VBoxContainer.new()
	lines.add_theme_constant_override("separation", 10)
	var head := HBoxContainer.new()
	_title.add_theme_font_size_override("font_size", 18)
	_title.size_flags_horizontal = SIZE_EXPAND_FILL
	head.add_child(_title)
	var close := Button.new()
	close.name = "Close"
	close.icon = preload("res://assets/icons/close.svg")
	close.icon_alignment = HORIZONTAL_ALIGNMENT_CENTER
	close.custom_minimum_size = Vector2(30, 28)
	close.tooltip_text = "Close the settings (Esc). Every change is saved"
	close.pressed.connect(func() -> void: closed.emit())
	head.add_child(close)
	lines.add_child(head)
	_about.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_about.custom_minimum_size.x = 400   # wraps to this until it is laid out
	lines.add_child(_about)
	_scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	_scroll.size_flags_vertical = SIZE_EXPAND_FILL
	_page_box.size_flags_horizontal = SIZE_EXPAND_FILL
	_scroll.add_child(_page_box)
	lines.add_child(_scroll)
	main.add_child(lines)
	columns.add_child(main)
	add_child(columns)


func _add_page(id: String, title: String, about: String) -> VBoxContainer:
	var tab := Button.new()
	tab.name = id
	tab.text = title
	tab.tooltip_text = about
	tab.theme_type_variation = "SideButton"
	tab.alignment = HORIZONTAL_ALIGNMENT_LEFT
	tab.custom_minimum_size.y = 34
	tab.toggle_mode = true
	tab.button_group = _group
	tab.pressed.connect(open_page.bind(id))
	_sidebar.add_child(tab)
	tabs[id] = tab
	var box := VBoxContainer.new()
	box.name = id
	box.add_theme_constant_override("separation", 8)
	_page_box.add_child(box)
	pages[id] = box
	return box


func _add_general() -> void:
	var box := _add_page(GENERAL, "General", "You, your microphone, your "
		+ "speakers and what you share. To change the avatar, its name, language or voice, end the call.")
	name_edit = LineEdit.new()
	_settings.bind_name(name_edit)
	_add_row(box, "Your name", name_edit, "What the avatar calls you, from the "
		+ "next turn on. Your initials stand in your tile while the camera is "
		+ "off", true)
	location_edit = LineEdit.new()
	_settings.bind_location(location_edit)
	_add_row(box, "Location", location_edit, location_edit.tooltip_text, true)
	language_picker = _picker()
	_settings.bind_user_language(language_picker)
	_add_row(box, "User language", language_picker, language_picker.tooltip_text, true)
	mic_picker = _picker()
	_add_row(box, "Audio input", mic_picker, "The microphone. "
		+ "One you connect now appears here by itself", true)
	speaker_picker = _picker()
	_add_row(box, "Audio output", speaker_picker, "Speakers or headphones the "
		+ "avatar talks through", true)
	share_picker = _picker()
	_add_row(box, "Share", share_picker, "What the avatar sees when you press "
		+ "the share button: the whole monitor this app is on, or one window. "
		+ "Of a window it sees nothing else, also when others lie over it, "
		+ "but it must not be minimised. For this run only", true)
	audio_warning = _label("", "")
	audio_warning.visible = false
	audio_warning.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	audio_warning.mouse_filter = MOUSE_FILTER_PASS
	audio_warning.tooltip_text = "Windows shows a Bluetooth headset as two " \
		+ "devices: Hands-Free for the microphone and another for music.\n" \
		+ "Opening the microphone can silence the speakers. Use another " \
		+ "microphone, or the Hands-Free output"
	box.add_child(audio_warning)


func _add_prompt(box: VBoxContainer) -> void:
	var tip := "Who the avatar is and how it answers. Always added: its name " \
		+ "(under AI Avatar Settings on the Setup page), that this is a video call\n" \
		+ "with you, by name, where the pictures come from, and the rules " \
		+ "that keep replies short and speakable.\nEmpty it and " \
		+ "press Update to go back to the default"
	var heading := _label("System prompt", "Heading")
	heading.mouse_filter = MOUSE_FILTER_PASS
	heading.tooltip_text = tip
	box.add_child(heading)
	prompt_edit = TextEdit.new()
	prompt_edit.custom_minimum_size.y = 92
	prompt_edit.custom_maximum_size.y = 220
	prompt_edit.wrap_mode = TextEdit.LINE_WRAPPING_BOUNDARY
	prompt_edit.scroll_fit_content_height = true
	prompt_edit.tooltip_text = tip
	prompt_edit.text_changed.connect(_refresh_prompt_button)
	box.add_child(prompt_edit)
	prompt_update = Button.new()
	prompt_update.text = "Update"
	prompt_update.theme_type_variation = "PrimaryButton"
	prompt_update.custom_minimum_size = Vector2(90, 28)
	prompt_update.size_flags_horizontal = SIZE_SHRINK_END
	prompt_update.tooltip_text = "Use this system prompt from the next turn " \
		+ "on. Gray = it is in use"
	prompt_update.pressed.connect(func() -> void:
		_settings.update_prompt(prompt_edit.text)
		_fill_prompt())
	box.add_child(prompt_update)


func _add_row(box: VBoxContainer, text: String, control: Control, tip: String,
		wide := false) -> void:
	var row := HBoxContainer.new()
	row.add_theme_constant_override("separation", 10)
	var label := _label(text, "")
	label.custom_minimum_size.x = LABEL_WIDTH
	label.mouse_filter = MOUSE_FILTER_PASS
	label.tooltip_text = tip
	control.tooltip_text = tip
	control.custom_minimum_size = CONTROL
	if wide:
		control.size_flags_horizontal = SIZE_EXPAND_FILL
	row.add_child(label)
	row.add_child(control)
	box.add_child(row)


func _make_control(row: Dictionary) -> Control:
	var section: String = row["section"]
	var key: String = row["key"]
	var default: Variant = SettingsStore.DEFAULTS[section][key]
	var control: Control
	if default is bool:
		var check := CheckButton.new()
		check.toggled.connect(func(on: bool) -> void: _store(section, key, on))
		control = check
	elif row.has("choices"):
		var picker := _picker()
		for choice: Array in row["choices"]:
			picker.add_item(choice[1])
			picker.set_item_metadata(-1, choice[0])
		picker.item_selected.connect(func(i: int) -> void:
			_store(section, key, picker.get_item_metadata(i)))
		control = picker
	else:
		var spin := SpinBox.new()
		var limits: Array = SettingsStore.RANGES[section][key]
		spin.step = row["step"]
		spin.min_value = limits[0]
		spin.max_value = limits[1]
		spin.suffix = row.get("suffix", "")
		spin.value_changed.connect(func(v: float) -> void:
			_store(section, key, int(v) if default is int else v))
		control = spin
	controls[section + "/" + key] = control
	return control


func _add_fit_warning(box: VBoxContainer) -> void:
	_fit_warning = _label("", "")
	_fit_warning.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_fit_warning.add_theme_color_override("font_color", Color(0.95, 0.80, 0.15))
	_fit_warning.visible = false
	_fit_warning.mouse_filter = MOUSE_FILTER_PASS
	_fit_warning.tooltip_text = "Counted with the other models and what " \
		+ "Windows itself takes"
	box.add_child(_fit_warning)


## Does this context fit beside the other models? They and the shortest one
## peak at 15,100 MiB; 1,024 tokens more take 25.6 (measured from 8,192 to
## 131,072).
static func context_fits(length: int, card_mib: int) -> bool:
	return 15100 + (length - 8192) / 1024.0 * 25.6 <= card_mib


func _refresh_fit_warning() -> void:
	var length: int = _settings.settings["context"]["length"]
	var card := 0
	if length > SettingsStore.DEFAULTS["context"]["length"]:
		card = int(Requirements.nvidia_smi("memory.total")[0])
	_fit_warning.visible = card > 0 and not context_fits(length, card)
	_fit_warning.text = ("This may not fit: the graphics card has %.0f GB. "
		+ "The replies then come much later, or Qwen4 does not load") \
		% (card / 1024.0)


func _add_reset(box: VBoxContainer, model: Dictionary) -> void:
	var button := Button.new()
	button.name = "Reset"
	button.text = "Reset to defaults"
	button.tooltip_text = "Puts the rows above back to what this app was " \
		+ "tested with" + (". The system prompt stays"
			if model["id"] == QWEN else "")
	button.custom_minimum_size.y = 28
	button.size_flags_horizontal = SIZE_SHRINK_BEGIN
	button.pressed.connect(func() -> void:
		for row: Dictionary in model["rows"]:
			_settings.set_value(row["section"], row["key"],
				SettingsStore.DEFAULTS[row["section"]][row["key"]])
		_fill())
	box.add_child(button)


# -------------------------------------------------------------------- values

func _store(section: String, key: String, value: Variant) -> void:
	if not _filling:
		_settings.set_value(section, key, value)
		if section == "context" and key == "length":
			_refresh_fit_warning()
		elif section == "context" and key == "history":
			_refresh_turns()


## The number of turns only counts when they are forgotten after a number.
func _refresh_turns() -> void:
	(controls["context/turns"] as Control).get_parent().visible = \
		_settings.settings["context"]["history"] == "turns"


## Show what is stored. A stored value between two steps is shown rounded but
## not changed, hence _filling.
func _fill() -> void:
	_filling = true
	for id: String in controls:
		var value: Variant = _settings.settings[id.get_slice("/", 0)][
			id.get_slice("/", 1)]
		var control: Control = controls[id]
		if control is SpinBox:
			control.value = value
		elif control is CheckButton:
			control.button_pressed = value
		else:
			var picker := control as OptionButton
			for i in picker.item_count:
				if picker.get_item_metadata(i) == value:
					picker.select(i)
	_filling = false
	_refresh_fit_warning()
	_refresh_turns()


func _fill_prompt() -> void:
	if prompt_edit.text != _settings.prompt():
		prompt_edit.text = _settings.prompt()
	_refresh_prompt_button()


func _refresh_prompt_button() -> void:
	prompt_update.disabled = \
		prompt_edit.text.strip_edges() == _settings.prompt()


static func _label(text: String, variation: String) -> Label:
	var label := Label.new()
	label.text = text
	label.theme_type_variation = variation
	return label


static func _picker() -> OptionButton:
	var picker := OptionButton.new()
	picker.clip_text = true
	picker.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	picker.fit_to_longest_item = false
	return picker
