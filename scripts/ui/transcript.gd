extends RefCounted
## The conversation transcript in the right panel (R-12/R-18/R-20): the
## "You:" / "Avatar:" / notice lines, the button that saves them, and the streaming
## bookkeeping that keeps one line per speaker turn:
## the "You: (...)" placeholder a mic turn fills in later, the locally
## echoed typed line (B-7), and the open "Avatar:" line that reply
## sentences keep extending.

## Something went wrong or was refused, "(!) ..." or "(i) ...": the page also
## says it while the transcript is closed.
signal noticed(text: String)

const Log := preload("res://scripts/log.gd")
const AppTheme := preload("res://scripts/ui/app_theme.gd")

## Of the lines, the last ones that are shown; all of them are saved.
const SHOWN := 200
## New text would take a selection away, so it waits, but not for ever.
const HOLD_S := 10.0
const GAP := 8.0
const SAVED_S := 3.0   # the button says so
# B-13: this header line is why bbcode stays enabled on the Transcript
# label; refresh() regenerates it above the lines (the chat.tscn text only
# covers the empty state).
const HEADER := "[color=#9aa]Conversation[/color]"
## A line of `lines` with this in front is a page: its title, then its address
## on the next line (R-42).
const SOURCE := "Source: "

var lines: PackedStringArray = PackedStringArray()
## Index of the "You: (...)" placeholder awaiting its transcript (-1 = none).
var you_placeholder := -1
## True when the placeholder line is a locally echoed typed message (B-7):
## it is already the final text, unlike the mic turn's "(...)" stand-in.
var you_placeholder_typed := false
## The voice turn whose "Avatar:" line is still open for sentence parts.
var reply_turn := -1

var open_link := OS.shell_open   # tests put something else here
var _label: RichTextLabel
var _save: Button
var _dialog: FileDialog
var _began := Time.get_datetime_string_from_system(false, true)
var _selected := ""
var _hold := 0.0
var _waiting := false   # there is text that is not shown yet
var _saved := 0.0


## `save` is the label's sibling: both are placed here, in their parent.
func _init(label: RichTextLabel, save: Button) -> void:
	_label = label
	_save = save
	_save.pressed.connect(_ask_where)
	(_label.get_parent() as Control).resized.connect(_fit)
	_label.meta_underlined = false
	_label.meta_clicked.connect(_open)
	_label.meta_hover_started.connect(
		func(url: Variant) -> void: _label.tooltip_text = str(url))
	_label.meta_hover_ended.connect(
		func(_url: Variant) -> void: _label.tooltip_text = "")


## Per-frame tick from the page.
func poll(delta: float) -> void:
	if _saved > 0.0:
		_saved -= delta
		if _saved <= 0.0:
			_save.text = "Save transcript"
	var selected := _label.get_selected_text()
	if selected != _selected:
		_selected = selected
		_hold = HOLD_S
	_hold -= delta
	if _waiting and (selected.is_empty() or _hold <= 0.0):
		_show()


## A speaker line ("You: ...", "Avatar: ...") or, with an empty speaker, a
## bare notice line. Blank text adds nothing.
func append(speaker: String, text: String) -> void:
	text = text.strip_edges()
	if text.is_empty():
		return
	var line := text if speaker.is_empty() else "%s: %s" % [speaker, text]
	add_line(line)
	if line.begins_with("(!)") or line.begins_with("(i)"):
		noticed.emit(line)


func add_line(line: String) -> void:
	lines.append(line)
	refresh()


## B-7: a typed message is echoed immediately as its own "You:" line. The
## backend's voice_user for this turn only arrives once the turn starts. The
## placeholder lets on_user_said match the
## backend's frame up with this line.
func echo_typed(text: String) -> void:
	close_pending()
	var shown := text.strip_edges()
	you_placeholder = lines.size()
	you_placeholder_typed = true
	add_line("You: %s" % (shown if not shown.is_empty() else "(image)"))


## Mic turn began; its transcript follows when speech-to-text is done, so
## show the line now and fill it in then.
func begin_mic_turn() -> void:
	close_pending()
	you_placeholder = lines.size()
	you_placeholder_typed = false
	add_line("You: (...)")


## Take back a "You: (...)" line whose transcript will never come: there were
## no words in the sound, the user typed over the spoken turn, or the backend
## link dropped.
func close_pending() -> void:
	if you_placeholder >= 0 and you_placeholder < lines.size() \
			and not you_placeholder_typed:
		lines.remove_at(you_placeholder)
		refresh()
	you_placeholder = -1


func on_user_said(turn: int, text: String) -> void:
	Log.log("voice turn %d heard: \"%s\"" % [turn, text.left(120)])
	if text.is_empty() and you_placeholder >= 0 and you_placeholder_typed:
		# The spoken turn this typed line interrupted is being closed (its
		# line already is). Retiring the typed line here made its own echo
		# show up as a second "You:" line after the reply. An image without
		# words has no text either: its "You: (image)" stays as it is.
		return
	if text.is_empty():
		close_pending()
		return
	if you_placeholder >= 0 and you_placeholder < lines.size():
		var idx := you_placeholder
		var line := String(lines[idx])
		you_placeholder = -1
		if you_placeholder_typed:
			# B-7: a typed line was already echoed at submit time; the
			# backend echoes the same text back, so just retire the
			# placeholder - unless this fills an "(image)"-only turn.
			if line == "You: (image)":
				lines[idx] = "You: %s" % text
				refresh()
		elif line.begins_with("You: ("):
			# Mic turn: fill the "(...)" stand-in.
			lines[idx] = "You: %s" % text
			refresh()
		return
	append("You", text)


## One reply sentence: appended to the turn's single "Avatar:" line as it
## streams, instead of waiting for the full reply.
func on_reply_part(turn: int, text: String) -> void:
	if reply_turn == turn and not lines.is_empty() \
			and String(lines[lines.size() - 1]).begins_with("Avatar: "):
		lines[lines.size() - 1] += " " + text
		refresh()
		return
	reply_turn = turn
	append("Avatar", text)


## The avatar uses a tool (R-36): what leaves the conversation is shown.
func on_tool(use: Dictionary) -> void:
	var tool := String(use.get("tool", ""))
	var args: Variant = JSON.parse_string(String(use.get("arguments", "")))
	var text := "%s %s of %s: %s" % ["wants to use" if use.get("asks", false)
		else "uses", tool, use.get("server", ""), use.get("arguments", "")]
	if tool == "web_search_exa" and args is Dictionary:
		text = "searches the web for \"%s\"" % args.get("query", "")
	elif tool == "web_fetch_exa" and args is Dictionary \
			and args.get("urls") is Array:
		text = "opens %s" % ", ".join(args["urls"].map(str))
	add_line("(%s)" % text)


func on_reply(turn: int, text: String) -> void:
	Log.log("voice turn %d reply: \"%s\"" % [turn, text.left(120)])
	if reply_turn == turn:
		return  # the sentence parts already showed it
	append("Avatar", text)


## The pages behind the reply that has just been written (R-42).
func on_sources(pages: Array) -> void:
	for page: Variant in pages:
		if page is not Dictionary:
			continue
		var url := String(page.get("url", ""))
		if _is_web(url):
			var title := String(page.get("title", "")).replace("\n", " ").strip_edges()
			lines.append("%s%s\n%s" % [SOURCE,
				_site(url) if title.is_empty() else title, url])
	refresh()


## The address comes from the web, and the system would open anything: a file
## or a program as well.
static func _is_web(url: String) -> bool:
	return RegEx.create_from_string("^https?://[^\\s\\\\\"]+$").search(url) != null


static func _site(url: String) -> String:
	var host := url.get_slice("://", 1).get_slice("/", 0).get_slice("?", 0) \
		.get_slice("#", 0)
	return host.get_slice("@", host.get_slice_count("@") - 1).trim_prefix("www.")


func _open(meta: Variant) -> void:
	var url := str(meta)
	if not _is_web(url):
		return
	Log.log("UI: opens a source on %s" % _site(url))
	var error: int = open_link.call(url)
	if error != OK:
		append("", "(!) the page could not be opened: %s" % error_string(error))


static func _card(line: String) -> String:
	var title := line.trim_prefix(SOURCE).get_slice("\n", 0).replace("[", "[lb]")
	var url := line.get_slice("\n", 1).replace("[", "%5B").replace("]", "%5D")
	return ("[table=1][cell expand=1 shrink=false bg=#%s border=#%s padding=10,6,10,6][url=%s]"
		+ "[color=#%s]%s[/color]\n[color=#%s]%s[/color][/url][/cell][/table]") % [
		AppTheme.RAISED.to_html(false), AppTheme.BORDER.to_html(false), url,
		AppTheme.LINK.to_html(false), title, AppTheme.DIM.to_html(false),
		_site(url).replace("[", "[lb]")]


func refresh() -> void:
	if _label.get_selected_text().is_empty():
		_show()
	else:
		_waiting = true


func _show() -> void:
	_waiting = false
	var bar := _label.get_v_scroll_bar()
	var at := bar.value
	var follow := not bar.visible or at >= bar.max_value - bar.page - 4.0
	# bbcode stays on for the header line, so user/model brackets must be
	# escaped or "[b]"-like text renders as markup. Godot's escape is
	# [lb], NOT a backslash: "\[b]" printed the stray slash AND still
	# applied bold (B-13). The header is regenerated here
	# because assigning .text used to erase the one shipped in chat.tscn
	# on the very first message.
	var body := HEADER
	for l in lines.slice(-SHOWN):
		if l.begins_with(SOURCE):
			body += "\n" + _card(l)
			continue
		var line := String(l).replace("[", "[lb]")
		if line.begins_with("You: "):
			line = "[color=#8db8f5]%s[/color]" % line
		elif l.begins_with("("):   # notices
			line = "[color=#98a2b0]%s[/color]" % line
		body += "\n" + line
	_label.scroll_following = follow
	_label.text = body
	_save.visible = not lines.is_empty()
	_fit()
	if not follow:
		bar.value = at


## The button stands below the last message; once the text fills the panel, at
## the bottom of it, and the text scrolls above.
func _fit() -> void:
	var box := (_label.get_parent() as Control).size
	var room := box.y
	if _save.visible:
		room -= _save.get_combined_minimum_size().y + GAP
	room = maxf(room, 0.0)
	_label.size = Vector2(box.x, room)
	if _save.visible:
		_label.size.y = minf(_label.get_content_height() + 2.0, room)
		_save.reset_size()
		_save.position = Vector2(
			maxf(roundf((box.x - _save.size.x) / 2.0), 0.0), _label.size.y + GAP)


# ------------------------------------------------------------- saving (R-20)

func _ask_where() -> void:
	if _dialog == null:
		_dialog = FileDialog.new()
		_dialog.use_native_dialog = true
		_dialog.access = FileDialog.ACCESS_FILESYSTEM
		_dialog.file_mode = FileDialog.FILE_MODE_SAVE_FILE
		_dialog.filters = PackedStringArray(["*.txt;Text"])
		_dialog.current_dir = OS.get_system_dir(OS.SYSTEM_DIR_DOCUMENTS)
		_dialog.file_selected.connect(save_to)
		_save.add_child(_dialog)
	_dialog.current_file = "Transcript %s.txt" % _began.replace(":", ".")
	_dialog.popup_centered()


func save_to(path: String) -> void:
	var file := FileAccess.open(path, FileAccess.WRITE)
	if file == null:
		append("", "(!) the transcript could not be saved: %s"
			% error_string(FileAccess.get_open_error()))
		return
	file.store_string(as_text())
	file.close()
	Log.log("UI: transcript saved, %d lines" % lines.size())
	_save.text = "Saved"
	_saved = SAVED_S


## The whole conversation, without what is still being written down.
func as_text() -> String:
	var said := Array(lines).filter(
		func(line: String) -> bool: return line != "You: (...)")
	return "Conversation of %s\n\n%s\n" % [_began, "\n".join(said)]
