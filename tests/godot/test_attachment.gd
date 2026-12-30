extends SceneTree
# Headless test for dropped-image attachments (R-20, R-18): files_dropped
# accepts only image files, size/validity limits, the chip UI state, an
# unsent message keeping its attachment (no plain-TTS fallback any more),
# and the base64 read for conversation submits carrying the file bytes.
# Run: Godot --headless --path . --script res://tests/godot/test_attachment.gd

const CallOptions := preload("res://scripts/ui/call_options.gd")
var _main: Node
var _tts: Node
var _png := "user://attach_test.png"
var _chip: Label
var _clear_btn: Button
var _transcript: RichTextLabel
var _failures: int = 0

func _initialize() -> void:
	CallOptions.camera_on = false
	_main = load("res://scenes/chat.tscn").instantiate()
	var sup := _main.get_node_or_null("Supervisor")
	if sup != null:
		sup.start_backend = false
		sup.start_llama = false
	root.add_child(_main)
	_tts = _main.get_node("Tts")
	_chip = _main.get_node("UI/Root/RightPanel/AttachmentRow/AttachmentLabel")
	_clear_btn = _main.get_node("UI/Root/RightPanel/AttachmentRow/ClearAttach")
	_transcript = _main.get_node("UI/Root/RightPanel/Conversation/Transcript")
	# A tiny PNG-named file on disk to drop (Godot never parses its content).
	var fh := FileAccess.open(_png, FileAccess.WRITE)
	fh.store_buffer(PackedByteArray([0x89, 0x50, 0x4E, 0x47, 1, 2, 3, 4]))
	fh = null

func _process(_delta: float) -> bool:
	# Non-image drops are refused with a note, nothing attaches.
	_main._attachment.on_files_dropped(PackedStringArray(["C:\\x\\notes.txt"]))
	_expect_eq(_main._attachment.pending, "", "non-image drop ignored")
	_expect(_transcript.text.contains("only image files"), "note for non-image")
	_expect_eq(_chip.visible, false, "chip hidden with no attachment")

	# Valid image attach (extension case-insensitive; an earlier unreadable
	# image is skipped, not fatal): chip + Remove button show.
	_main._attachment.on_files_dropped(PackedStringArray(["C:\\pics\\photo.PNG", _png]))
	_expect_eq(_main._attachment.pending, _png, "png drop attached (ext case ok)")
	_expect_eq(_chip.visible, true, "chip visible after attach")
	_expect_eq(_clear_btn.visible, true, "Remove button visible")
	_main._attachment.clear()
	_expect_eq(_main._attachment.pending, "", "clear empties the attachment")
	_expect_eq(_chip.visible, false, "chip hidden after clear")

	# Missing file: nothing attaches (note surfaces via log/transcript).
	_main._attachment.on_files_dropped(PackedStringArray(["C:\\pics\\gone.png"]))
	_expect_eq(_main._attachment.pending, "", "missing file not attached")

	# R-18: the text box is conversation input. With no backend conversation
	# the message is not sent, the attachment is kept for a retry, and the
	# old plain-TTS read-aloud path is gone (no "not connected" speak error).
	_main._attachment.on_files_dropped(PackedStringArray([_png]))
	_main._on_text_submitted("hello")
	_expect_eq(_main._attachment.pending, _png, "attachment kept while unsent")
	_expect(_transcript.text.contains("not reachable"),
		"note when the backend conversation is unavailable")
	_expect(not _transcript.text.contains("not connected"),
		"typed text never falls back to plain TTS")
	_expect(not _transcript.text.contains("images need voice mode"),
		"images no longer need the microphone (R-18)")

	# Conversation ready (the microphone may stay closed, R-18): the base64
	# read carries the file bytes; the send itself still fails without a
	# socket, so the attachment is kept for a retry.
	_tts._conversation_ready = true
	_main._attachment.on_files_dropped(PackedStringArray([_png]))
	var b64: String = _main._attachment.read_b64()
	_expect(not b64.is_empty(), "image read as base64 for the conversation")
	_expect_eq(Marshalls.base64_to_raw(b64).size(), 8, "b64 decodes to file bytes")
	_main._on_text_submitted("")  # send fails (not connected): keep attachment
	_expect_eq(_main._attachment.pending, _png, "attach kept while send impossible")
	_main._attachment.clear()
	_tts._conversation_ready = false

	# R-18: a drop is offered to the backend right away, so the next turn can
	# be a spoken one; the backend reports the capture it actually used.
	_main._attachment.on_files_dropped(PackedStringArray([_png]))
	_expect(not _tts._attach_b64.is_empty(),
		"dropped image handed to the backend at drop time")
	_expect_eq(Marshalls.base64_to_raw(_tts._attach_b64).size(), 8,
		"the backend copy carries the file bytes")
	# The turn that uses it may still be cut short: it stays until the backend
	# says that it is answered. Then the next turn captures again.
	_tts._on_text_frame(JSON.stringify({"type": "voice_user_pending"}))
	_expect(not _tts._attach_b64.is_empty() and _chip.visible,
		"the image stays while its turn is not answered")
	_tts._on_text_frame(JSON.stringify({"type": "voice_image_used"}))
	_expect_eq(_tts._attach_b64, "", "attachment released with the answer")
	_expect_eq(_main._attachment.pending, "", "chip cleared with that turn")
	_expect_eq(_chip.visible, false, "chip hidden with the answer")
	_expect(_transcript.text.contains("You: (...)"),
		"spoken turn shows its placeholder as before")
	_expect_eq(_tts._vision, {}, "no vision settings pushed while source is off")

	# Remove takes the image back from the backend too (it got a copy at drop
	# time); a sent message does not.
	_tts.set_script(preload("res://tests/godot/mock_tts_client.gd"))
	_main._attachment.on_files_dropped(PackedStringArray([_png]))
	_main._on_text_submitted("look")
	_expect_eq(_tts.sent_turns.size(), 1, "typed turn carries the image")
	_expect_eq(_tts.detaches, 0, "sending does not take the image back")
	_expect_eq(_main._attachment.pending, _png, "it stays until the answer")
	_main._attachment.on_files_dropped(PackedStringArray([_png]))
	_clear_btn.pressed.emit()
	_expect_eq(_tts.detaches, 1, "Remove takes the image back")
	_expect_eq(_main._attachment.pending, "", "Remove clears the chip")

	if _failures > 0:
		print("TEST FAIL: %d problem(s)" % _failures)
		quit(1)
		return true
	print("TEST: attachment OK")
	quit(0)
	return true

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
