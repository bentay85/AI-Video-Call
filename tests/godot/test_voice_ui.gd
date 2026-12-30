extends SceneTree
# Headless test for the voice-conversation UI (R-12, R-18): the mute
# button (on by default, one look per state, details in its tooltip), notices
# about services that stop, the transcript, barge-in frame handling and the
# played-report bookkeeping. Backend frames are pushed straight into
# TtsClient._on_text_frame, so no backend or microphone is needed.
# R-18: the microphone gate has its own mic_state frame, and typed turns are
# gated by the conversation session, not by the microphone.
# llama.cpp/backend are never spawned (R-15 suppression).
# Run: Godot --headless --path . --script res://tests/godot/test_voice_ui.gd

const MicButton := preload("res://scripts/ui/mic_button.gd")
const CallOptions := preload("res://scripts/ui/call_options.gd")

var _main: Node
var _tts: Node
var _btn: Button
var _transcript: RichTextLabel
var _failures: int = 0
var _frames: int = 0

func _initialize() -> void:
	_main = load("res://scenes/chat.tscn").instantiate()
	var sup := _main.get_node_or_null("Supervisor")
	if sup != null:
		sup.start_backend = false
		sup.start_llama = false
	_expect_eq(_main.mic_at_start, false, "tests do not listen to the room")
	_main.mic_at_start = true   # no backend here: only the wish is recorded
	root.add_child(_main)
	_tts = _main.get_node("Tts")
	_btn = _main.get_node("UI/Root/BarBg/Bar/Mic/Button")
	_transcript = _main.get_node("UI/Root/RightPanel/Conversation/Transcript")

func _process(_delta: float) -> bool:
	# Guard against a mid-run script error spinning headless forever.
	_frames += 1
	if _frames > 5:
		print("TEST FAIL: did not reach quit (script error?)")
		quit(1)
		return true

	_expect_eq(_tts.wants_mic(), true, "R-18: not muted from the start")
	_looks("Mute", MicButton.ICON_ON, "RoundOn", "starting")
	for gone in ["StatusLights", "ToneButton", "TopBarBg"]:
		_expect(not _main.has_node("UI/Root/" + gone), "no " + gone)
	_expect(_transcript.text.contains("Conversation"),
		"B-13: header shown before any messages")
	_expect_eq(_tts.is_mic_active(), false, "and not open before the backend answers")
	_expect_eq(_tts.can_send_turn(), false,
		"no typed turn before the backend answers")
	# R-18: typed messages are model turns whether or not the microphone is
	# open - the backend's conversation session gates them, not the mic.
	_tts._conversation_ready = true
	_expect_eq(_tts.can_send_turn(), true,
		"typed turn ready with the microphone closed")
	_tts._conversation_ready = false

	# No connection here, so only the wish is recorded (the client sends it
	# with voice_start whenever the backend comes back).
	_btn.pressed.emit()
	_expect_eq(_tts._voice_start_cmd()["mic"], false, "a press mutes")
	_looks("Unmute", MicButton.ICON_OFF, "RoundOff", "muted")
	_btn.pressed.emit()
	_expect_eq(_tts._voice_start_cmd()["mic"], true, "the next unmutes")
	_looks("Mute", MicButton.ICON_ON, "RoundOn", "unmuted")

	# R-18: the microphone has its own state frame. The turn state alone
	# never opens it - a typed-only conversation runs with the mic closed.
	_feed({"type": "voice_state", "state": "listening"})
	_expect_eq(_tts.is_mic_active(), false,
		"voice_state alone does not open the microphone")
	_feed({"type": "mic_state", "on": true})
	_feed({"type": "voice_state", "state": "listening"})
	_expect_eq(_tts.is_mic_active(), true, "mic_state opens the microphone")
	_feed({"type": "voice_level", "level": 0.42})
	_expect(_btn.tooltip_text.contains("42%"), "the tooltip shows the level")

	_feed({"type": "voice_user", "turn": 1, "text": "hello there"})
	_expect(_transcript.text.contains("You: hello there"), "transcript: user line")
	_feed({"type": "voice_reply", "turn": 1, "text": "Hi! How can I help?"})
	_expect(_transcript.text.contains("Avatar: Hi! How can I help?"),
		"transcript: avatar line")

	# Played reporting: an "end" that arrives while nothing
	# is playing must flush voice_played right away - the completion check
	# never runs again then. (The during-playback path is covered by
	# tests/godot/test_playback_lifecycle.gd.)
	_feed({"type": "end", "id": "voice-1", "segments": 2, "audio_seconds": 1.5})
	_expect(_tts._played_pending.is_empty(),
		"end while not playing flushes the played report")

	# Barge-in: the backend cancels the turn's audio.
	_feed({"type": "voice_interrupted", "turn": 2})
	_expect(_transcript.text.contains("(interrupted)"), "transcript: interrupt note")
	_feed({"type": "cancel", "id": "voice-1"})
	_expect_eq(_tts.is_speaking(), false, "cancel cleared playback")

	# Streaming transcript: a mic turn shows the You
	# placeholder immediately, the transcript fills it in, reply sentences
	# append to ONE Avatar line, and the full voice_reply does not duplicate.
	_feed({"type": "voice_user_pending"})
	_expect(_transcript.text.contains("You: (...)"), "transcript: You placeholder")
	_feed({"type": "voice_user", "turn": 3, "text": "what time is it"})
	_expect(not _transcript.text.contains("You: (...)"),
		"transcript: placeholder replaced by heard text")
	_expect(_transcript.text.contains("You: what time is it"),
		"transcript: placeholder filled")
	_feed({"type": "voice_reply_part", "turn": 3, "text": "It is noon."})
	_feed({"type": "voice_reply_part", "turn": 3, "text": "Anything else?"})
	_feed({"type": "voice_reply", "turn": 3, "text": "It is noon. Anything else?"})
	var lines: PackedStringArray = _main._transcript.lines
	var avatar_lines := 0
	for l in lines:
		if String(l).begins_with("Avatar: "):
			avatar_lines += 1
	_expect_eq(avatar_lines, 2, "one Avatar line per turn; parts append, " \
		+ "full reply not duplicated")
	_expect_eq(String(lines[lines.size() - 1]),
		"Avatar: It is noon. Anything else?",
		"transcript: reply parts landed on one line")

	# R-18: pictures are sent all the time; the transcript has the words only.
	var count := lines.size()
	_main._transcript.echo_typed("")   # an image alone
	_feed({"type": "voice_user", "turn": 3, "text": ""})
	_feed({"type": "voice_user_pending"})
	_feed({"type": "voice_user", "turn": 4, "text": "how do I look"})
	lines = _main._transcript.lines
	_expect_eq(Array(lines).slice(count),
		["You: (image)", "You: how do I look"], "transcript: only the words")

	# B-7: typed turns echo "You:" immediately (the backend's voice_user
	# only arrives after the reply streams), land BEFORE the Avatar line,
	# and are not duplicated when voice_user echoes the same text back.
	# The real client needs a live backend to send, so swap in a double.
	# set_script() re-initialises the member variables, so re-establish the
	# state the sections above left behind: the microphone is still wanted,
	# but no live session exists without a websocket.
	_tts.set_script(preload("res://tests/godot/mock_tts_client.gd"))
	_tts._mic_wanted = true
	_tts._conversation_ready = true
	_main.get_node("UI/Root/RightPanel/InputRow/TextInput").text_changed.emit("w")
	_expect_eq(_tts.prepares, 1, "R-12: typing gets the model ready")
	_main._on_text_submitted("what is on my screen")
	_expect_eq(_tts.sent_turns.size(), 1, "typed turn reaches the client")
	_expect_eq(String(_main._transcript.lines[
			_main._transcript.lines.size() - 1]),
		"You: what is on my screen", "B-7: typed line echoed immediately")
	_feed({"type": "voice_reply_part", "turn": 4, "text": "A browser window."})
	var typed_idx := -1
	var reply_idx := -1
	for i in _main._transcript.lines.size():
		var l := String(_main._transcript.lines[i])
		if l == "You: what is on my screen":
			typed_idx = i
		if l.begins_with("Avatar: A browser"):
			reply_idx = i
	_expect(typed_idx >= 0 and reply_idx > typed_idx,
		"B-7: typed You line precedes the reply, not follows it")
	_feed({"type": "voice_user", "turn": 4, "text": "what is on my screen"})
	var echoes := 0
	for l in _main._transcript.lines:
		if String(l) == "You: what is on my screen":
			echoes += 1
	_expect_eq(echoes, 1, "B-7: voice_user matches up, no duplicate line")
	_expect_eq(_main._transcript.you_placeholder, -1, "typed placeholder retired")

	# Typing over a spoken turn that is still being answered: the backend
	# closes the spoken turn with an empty voice_user AFTER the typed line
	# was echoed. The "(...)" line resolves and the typed line stays single.
	_feed({"type": "voice_user_pending"})
	_main._on_text_submitted("never mind")
	_expect(not _transcript.text.contains("You: (...)"),
		"typing over a spoken turn resolves its placeholder")
	_feed({"type": "voice_user", "turn": 4, "text": ""})
	_feed({"type": "voice_reply_part", "turn": 5, "text": "Okay."})
	_feed({"type": "voice_user", "turn": 5, "text": "never mind"})
	_expect_eq(_transcript.text.count("You: never mind"), 1,
		"the typed line is not repeated after the reply")

	# B-8: an empty voice_user (the turn failed before any transcript
	# existed, or a noise) must take the mic "(...)" stand-in back.
	var you_lines := _transcript.text.count("You:")
	_feed({"type": "voice_user_pending"})
	_feed({"type": "voice_user", "turn": 5, "text": ""})
	_expect(not _transcript.text.contains("You: (...)"),
		"B-8: empty voice_user clears the placeholder")
	_expect(not _transcript.text.contains("no transcript")
		and _transcript.text.count("You:") == you_lines,
		"a sound without words leaves no line behind")
	# B-13: user/model text with markup-looking content must land in the
	# label with Godot's real bbcode escape ([lb]) - a backslash is not
	# an escape, so the old "\[" both showed a stray slash AND still let
	# [b] render as bold. And the "Conversation" header survives the
	# first message instead of being overwritten.
	_feed({"type": "voice_reply", "turn": 6,
		"text": "[b]bold[/b] and [1]"})
	_expect(_transcript.text.contains(
		"Avatar: [lb]b]bold[lb]/b] and [lb]1]"),
		"B-13: brackets escaped with [lb], not backslash")
	_expect(not _transcript.text.contains("\\["),
		"B-13: no backslash escapes in the transcript")
	_expect(_transcript.text.begins_with(
		"[color=#9aa]Conversation[/color]"),
		"B-13: header regenerated above the lines")

	# R-20: the button with the arrow sends as well; the box has no tooltip.
	var box: LineEdit = _main.get_node("UI/Root/RightPanel/InputRow/TextInput")
	var send: Button = _main.get_node("UI/Root/RightPanel/InputRow/Send")
	_expect(box.tooltip_text.is_empty()
		and not box.placeholder_text.contains("Enter") and send.icon != null,
		"a text box and a send button")
	var turns: int = _tts.sent_turns.size()
	send.pressed.emit()
	_expect_eq(_tts.sent_turns.size(), turns, "nothing to send yet")
	box.text = "sent with the button"
	send.pressed.emit()
	_expect_eq(_tts.sent_turns[-1]["text"], "sent with the button",
		"the button sends what is in the box")
	_expect(box.text.is_empty() and box.has_focus(), "ready for the next line")
	box.text = "sent with Enter"
	box.text_submitted.emit(box.text)
	_expect_eq(_tts.sent_turns.size(), turns + 2, "Enter still sends, too")

	# Back to the section below's premise: with the real (never-connected)
	# client there is no live backend session for typed turns.
	_tts._conversation_ready = false

	# A service that stops is said once in the conversation, and so is its
	# return (R-20: there is no status display).
	var sup := _main.get_node("Supervisor")
	var said: int = _main._transcript.lines.size()
	sup.service_ready.emit("llama-server", true)
	_expect_eq(_main._transcript.lines.size(), said, "nothing to say when all is well")
	sup.details["llama-server"] = "stopped"
	sup.service_ready.emit("llama-server", false)
	sup.service_ready.emit("llama-server", false)
	_expect_eq(_transcript.text.count("(!) the language model does not work: stopped"),
		1, "a dead service is reported once")
	sup.service_ready.emit("llama-server", true)
	_expect(_transcript.text.contains("the language model works again"),
		"and so is its return")
	_main.set_open(_main.TRANSCRIPT, false)
	_tts.server_disconnected.emit()
	_expect(_transcript.text.contains("(!) the connection to the speech service"),
		"a lost link is reported")

	# With the transcript closed such a line also stands over the avatar for
	# a while.
	var notice: Control = _main.get_node("UI/Root/Notice")
	_expect(notice.visible and notice.get_node("Label").text.begins_with(
		"the connection to the speech service"), "and seen without the transcript")
	_main._notice.poll(60.0)
	_expect(not notice.visible, "for a while")

	# A turn that fails while the microphone is open says nothing about it.
	_feed({"type": "mic_state", "on": true})
	_feed({"type": "voice_error", "message": "llama-server not reachable"})
	_looks("Mute", MicButton.ICON_ON, "RoundOn", "after a failed turn")
	_expect(_transcript.text.contains("(!) llama-server not reachable"),
		"transcript shows voice error")

	# A warning is non-fatal and kept OUT of the transcript
	# (the panel shows only the conversation); it stands at the audio settings
	# until the user is heard.
	var warn: Label = _main._settings_window.audio_warning
	_feed({"type": "voice_warning",
		"message": "could not capture the webcam picture"})
	_expect(warn.visible and warn.text.contains("could not capture"),
		"a missing picture is reported at the audio settings")
	_main._notice.poll(60.0)
	_expect(notice.visible and notice.get_node("Label").text.contains("could not capture"),
		"and over the avatar, however long it lasts")
	_expect(not _transcript.text.contains("could not capture"),
		"transcript keeps the warning out")
	_feed({"type": "voice_user_pending"})
	_expect(not warn.visible and not notice.visible, "gone once the user is heard")
	_feed({"type": "voice_user", "turn": 7, "text": "hello"})

	# Not muted, but the microphone does not open: the button offers to try
	# again, and a newly connected one is tried by itself.
	_feed({"type": "mic_state", "on": false})
	_feed({"type": "voice_state", "state": "idle"})
	_feed({"type": "voice_error", "message": "no such device"})
	_looks("Retry mic", MicButton.ICON_OFF, "RoundOff", "failed")
	_expect(_btn.tooltip_text.contains("no such device"), "and says why")
	_btn.pressed.emit()
	_expect_eq(_tts.wants_mic(), true, "a press tries again, not mutes")
	_looks("Mute", MicButton.ICON_ON, "RoundOn", "trying again")
	_feed({"type": "voice_error", "message": "no such device"})
	_feed({"type": "mics", "list": [
		{"index": 1, "name": "Headset", "default": true}]})
	_looks("Mute", MicButton.ICON_ON, "RoundOn", "a new microphone is tried")
	_expect_eq(_tts.can_send_turn(), false,
		"typed turns wait while the link is down")

	# R-20: all lines are kept to be saved, the last ones are shown.
	for i in 250:
		_feed({"type": "voice_user", "turn": i, "text": "line %d" % i})
	_expect(_main._transcript.as_text().contains("You: line 0\n")
		and _transcript.text.contains("line 249")
		and not _transcript.text.contains("line 49["), "200 lines are shown")
	# R-18: a microphone that is open but gives no sound yet
	_feed({"type": "mic_state", "on": true, "hears": false})
	_expect(_tts.is_mic_active() and not _tts._mic_hears, "open, but not heard yet")
	_feed({"type": "mic_state", "on": true, "hears": true})
	_expect(_tts._mic_hears, "now it is")

	# Mute (R-18): only the microphone closes; the backend's conversation
	# session (and the text box) stays alive.
	_feed({"type": "mic_state", "on": true})
	_feed({"type": "voice_state", "state": "listening"})
	_btn.pressed.emit()
	_expect_eq(_tts._mic_wanted, false, "muted")
	_feed({"type": "mic_state", "on": false})
	_expect_eq(_tts.is_mic_active(), false, "mic_state off closes the microphone")
	_feed({"type": "voice_state", "state": "idle"})
	_looks("Unmute", MicButton.ICON_OFF, "RoundOff", "muted again")
	_expect_eq(_tts.cancels, 0, "R-18: muting lets the reply finish")
	# R-28: joining the call as chosen on the Setup page.
	CallOptions.muted = true
	_main._join()
	_expect(not _tts.wants_mic() and _tts._voice_opts.has("system_prompt"),
		"joined muted: the microphone stays closed, typing works")
	CallOptions.muted = false
	_main._join()
	_expect(_tts.wants_mic(), "joined with the microphone on")
	_tts.stop_voice()
	_main._mic.refresh()

	# R-18 vision frames: log-only diagnostics, they must not disturb the
	# transcript or the mute button.
	_feed({"type": "voice_attached", "image": [640, 480]})
	_feed({"type": "voice_captured", "turn": 7, "source": "desktop",
		"image": [1280, 720]})
	_looks("Unmute", MicButton.ICON_OFF, "RoundOff", "vision frames")

	# B-9: a reply under way does not go on after the call.
	_main._on_end()
	_expect_eq(_tts.cancels, 1, "B-9: End call cancels the turn")

	if _failures > 0:
		print("TEST FAIL: %d problem(s)" % _failures)
		quit(1)
		return true
	print("TEST: voice UI OK")
	_main.free()
	quit(0)
	return true

func _looks(text: String, icon: Texture2D, variation: String,
		when: String) -> void:
	_expect(_btn.get_node("../Label").text == text and _btn.icon == icon
		and _btn.theme_type_variation == variation,
		"%s: \"%s\" and its icon" % [when, text])

func _feed(msg: Dictionary) -> void:
	_tts._on_text_frame(JSON.stringify(msg))

func _expect(ok: bool, what: String) -> void:
	if not ok:
		print("TEST FAIL (%s)" % what)
		_failures += 1
	else:
		print("TEST OK (%s)" % what)

func _expect_eq(got: Variant, want: Variant, what: String) -> void:
	if str(got) != str(want):
		print("TEST FAIL (%s): got %s, want %s" % [what, got, want])
		_failures += 1
	else:
		print("TEST OK (%s): %s" % [what, got])
