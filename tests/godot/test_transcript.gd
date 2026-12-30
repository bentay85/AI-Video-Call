extends SceneTree
# Headless test for the transcript panel (R-20): where the Save button stands
# while the text is short and once it fills the panel, scrolling, selecting
# text while new text comes in, the saved file, and the line that asks the
# user to wait for the microphone (R-18).
# Run: Godot --headless --path . --script res://tests/godot/test_transcript.gd

const Notice := preload("res://scripts/ui/notice.gd")
const OUT := "user://test_transcript.txt"

var _failures := 0
var _main: Node
var _t: RefCounted
var _label: RichTextLabel
var _save: Button

func _initialize() -> void:
	_main = load("res://scenes/chat.tscn").instantiate()
	var sup := _main.get_node("Supervisor")
	sup.start_backend = false
	sup.start_llama = false
	root.add_child(_main)
	root.size = Vector2i(1280, 720)
	await _frames()
	_t = _main._transcript
	_label = _t._label
	_save = _t._save
	_expect(not _save.is_visible_in_tree(), "nothing to save yet")
	_t.append("You", "Hello")
	await _frames()
	var first := _save.global_position.y
	_expect(_save.is_visible_in_tree() and _below(), "below the first message")
	_expect(_centred(), "in the middle of the panel")
	_expect(_label.get_cursor_shape(Vector2(20, 30)) == Control.CURSOR_IBEAM
		and _save.get_cursor_shape() != Control.CURSOR_IBEAM,
		"the pointer shows that the text can be selected")
	_t.append("Avatar", "Hi! " + "A longer answer that needs some lines. " .repeat(3))
	await _frames()
	_expect(_save.global_position.y > first and _below()
		and not _label.get_v_scroll_bar().visible, "moves down with the text")
	for i in 60:
		_t.append("You", "message %d" % i)
	await _frames()
	for size in [Vector2i(1280, 720), Vector2i(760, 600), Vector2i(1600, 1200)]:
		root.size = size
		await _frames()
		_expect(_below() and _in_panel() and _centred(), "full panel, still in sight at %s" % size)
	root.size = Vector2i(1280, 720)
	await _frames()
	_expect(_at_end(), "the last message is shown")

	var bar := _label.get_v_scroll_bar()
	bar.value = 40
	await _frames()
	_t.append("You", "while reading older ones")
	await _frames()
	_expect(is_equal_approx(bar.value, 40), "scrolled up: it stays (%s)" % bar.value)
	bar.value = bar.max_value
	await _frames()
	_t.append("You", "at the end again")
	await _frames()
	_expect(_at_end(), "at the end it follows")

	_expect(_label.selection_enabled and _label.context_menu_enabled, "can be copied")
	_label.select_all()
	_t.append("Avatar", "new text")
	_t.poll(0.1)
	_expect(not _label.get_selected_text().is_empty()
		and not _label.text.contains("new text"), "a selection is not taken away")
	_t.poll(_t.HOLD_S)
	_expect(_label.text.contains("new text"), "but new text does not wait for ever")
	_label.select_all()
	_t.append("Avatar", "more")
	_label.deselect()
	_t.poll(0.1)
	_expect(_label.text.contains("more"), "nor once nothing is selected")

	await _test_sources()
	_t.append("Avatar", "\u4f60\u597d [b]")
	_t.begin_mic_turn()
	_t.save_to(OUT)
	var saved := FileAccess.get_file_as_string(OUT)
	_expect(saved.begins_with("Conversation of 20") and saved.contains("\nYou: Hello\n")
		and saved.ends_with("Avatar: \u4f60\u597d [b]\n") and _save.text == "Saved",
		"all of it is saved, as plain text")
	_t.poll(_t.SAVED_S)
	_expect(_save.text == "Save transcript", "and can be again")
	DirAccess.remove_absolute(ProjectSettings.globalize_path(OUT))
	_t.save_to("user://no/such/folder/x.txt")
	_expect(_t.lines[-1].begins_with("(!) the transcript could not be saved"),
		"a failure is said")
	_test_notice()
	_main.free()
	print("TEST: transcript %s" % ("OK" if _failures == 0 else "FAIL (%d)" % _failures))
	quit(0 if _failures == 0 else 1)

## R-42: cards for the pages behind an answer.
func _test_sources() -> void:
	var opened: Array = []
	_t.open_link = func(url: String) -> int:
		opened.append(url)
		return OK
	var before: int = _t.lines.size()
	_main._tts._on_text_frame(JSON.stringify({"type": "voice_sources", "turn": 1,
		"sources": [{"title": "Facts [b]", "url": "https://www.a.com/x?y=[1]"},
			{"title": "", "url": "http://b.org"},
			{"title": "bad", "url": "file:///C:/Windows/notepad.exe"},
			{"title": "bad", "url": "C:\\Windows\\notepad.exe"},
			{"title": "bad", "url": "https://a.com\ncalc"}, "bad"]}))
	await _frames()
	_expect(_t.lines.slice(before) == PackedStringArray([
		"Source: Facts [b]\nhttps://www.a.com/x?y=[1]",
		"Source: b.org\nhttp://b.org"]), "a card for each web page, nothing else")
	var shown := _label.get_parsed_text()
	_expect(shown.contains("Facts [b]") and shown.contains("a.com")
		and not shown.contains("https://"), "with title and site")
	_expect(_below(), "it fits")
	_expect(_at_end(), "and is in sight")
	_expect(_click_link(), "found with the mouse")
	await _frames()
	_expect(opened == ["http://b.org"], "a click opens it (%s)" % [opened])
	_t._open("file:///C:/Windows/notepad.exe")
	_expect(opened.size() == 1, "nothing but web pages")
	_t.open_link = func(_url: String) -> int: return ERR_UNAVAILABLE
	_t._open("http://b.org")
	_expect(_t.lines[-1].begins_with("(!) the page could not be opened"),
		"a failure is said")

## Clicks on the last card: the lowest place with the pointing hand.
func _click_link() -> bool:
	for y in range(int(_label.size.y) - 1, 0, -3):
		var at := Vector2(24, y)
		if _label.get_cursor_shape(at) != Control.CURSOR_POINTING_HAND:
			continue
		for pressed in [true, false]:
			var click := InputEventMouseButton.new()
			click.button_index = MOUSE_BUTTON_LEFT
			click.pressed = pressed
			click.position = at + _label.global_position
			click.global_position = click.position
			root.push_input(click)
		return true
	return false

func _test_notice() -> void:
	var box: Control = _main.get_node("UI/Root/Notice")
	var notice := Notice.new(box)
	notice.set_status("wait")
	_expect(box.visible and box.get_node("Label").text == "wait", "asked to wait")
	notice.set_warning("no picture")
	_expect(box.get_node("Label").text == "no picture", "a warning is more important")
	notice.set_warning("")
	notice.set_status("")
	_expect(not box.visible, "over")

func _frames() -> void:
	for i in 4:
		await process_frame

func _below() -> bool:
	var gap := _save.global_position.y - _label.get_global_rect().end.y
	return is_equal_approx(gap, _t.GAP)

func _centred() -> bool:
	var panel := (_label.get_parent() as Control).get_global_rect()
	return absf(panel.get_center().x - _save.get_global_rect().get_center().x) <= 1.0

func _in_panel() -> bool:
	return (_label.get_parent() as Control).get_global_rect().grow(0.5).encloses(
		_save.get_global_rect())

func _at_end() -> bool:
	var bar := _label.get_v_scroll_bar()
	return bar.visible and bar.value >= bar.max_value - bar.page - 1.0

func _expect(ok: bool, what: String) -> void:
	print(("TEST OK (%s)" if ok else "TEST FAIL (%s)") % what)
	if not ok:
		_failures += 1
