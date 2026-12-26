extends RefCounted
## The conversation transcript in the right panel (R-12/R-18): the last
## MAX_LINES "You:" / "Avatar:" / notice lines, with the streaming
## bookkeeping that keeps one line per speaker turn:
## the "You: (...)" placeholder a mic turn fills in later, the locally
## echoed typed line (B-7), and the open "Avatar:" line that reply
## sentences keep extending.

## Something went wrong or was refused, "(!) ..." or "(i) ...": the page also
## says it while the transcript is closed.
signal noticed(text: String)

const Log := preload("res://scripts/log.gd")

const MAX_LINES := 24
# B-13: this header line is why bbcode stays enabled on the Transcript
# label; refresh() regenerates it above the lines (the chat.tscn text only
# covers the empty state).
const HEADER := "[color=#9aa]Conversation[/color]"

var lines: PackedStringArray = PackedStringArray()
## Index of the "You: (...)" placeholder awaiting its transcript (-1 = none).
var you_placeholder := -1
## True when the placeholder line is a locally echoed typed message (B-7):
## it is already the final text, unlike the mic turn's "(...)" stand-in.
var you_placeholder_typed := false
## The voice turn whose "Avatar:" line is still open for sentence parts.
var reply_turn := -1

var _label: RichTextLabel


func _init(label: RichTextLabel) -> void:
	_label = label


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
	while lines.size() > MAX_LINES:
		lines.remove_at(0)
		if you_placeholder >= 0:
			you_placeholder -= 1  # trim shifted the placeholder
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


func on_reply(turn: int, text: String) -> void:
	Log.log("voice turn %d reply: \"%s\"" % [turn, text.left(120)])
	if reply_turn == turn:
		return  # the sentence parts already showed it
	append("Avatar", text)


func refresh() -> void:
	# bbcode stays on for the header line, so user/model brackets must be
	# escaped or "[b]"-like text renders as markup. Godot's escape is
	# [lb], NOT a backslash: "\[b]" printed the stray slash AND still
	# applied bold (B-13). The header is regenerated here
	# because assigning .text used to erase the one shipped in chat.tscn
	# on the very first message.
	var body := HEADER
	for l in lines:
		var line := String(l).replace("[", "[lb]")
		if line.begins_with("You: "):
			line = "[color=#8db8f5]%s[/color]" % line
		elif l.begins_with("("):   # notices
			line = "[color=#98a2b0]%s[/color]" % line
		body += "\n" + line
	_label.text = body
