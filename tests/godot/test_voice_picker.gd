extends SceneTree
# Headless test for the Avatar card on the Setup page (R-16): voice names, the
# list from a simulated backend "voices" reply, the gender rule (the male
# avatar offers male voices only, the female one female ones, each keeps its
# own pick), the languages, what is stored,
# and that the Chat page uses
# exactly that and offers no way to change it.
# Run: Godot --headless --path . --script res://tests/godot/test_voice_picker.gd

const VoicePicker := preload("res://scripts/ui/voice_picker.gd")
const AvatarCatalog := preload("res://scripts/avatar_catalog.gd")
const SettingsPanel := preload("res://scripts/ui/settings_panel.gd")

const Languages := preload("res://scripts/ui/languages.gd")

const SCRATCH := "user://test_voice_picker_scratch.json"
const MANIFEST := "user://test_voice_picker_list.json"

const SAMPLE_VOICES: Array[String] = [
	"af_heart", "zm_odd", "am_adam", "bf_emma", "jf_tomoka", "bm_daniel"]

var _failures: int = 0
var _frames: int = 0
var _page: Control
var _gender: OptionButton
var _voice: OptionButton

func _initialize() -> void:
	# Isolated from the user's real settings.json; nothing is started.
	OS.set_environment("TALKAVATAR_NO_SPAWN", "1")
	OS.set_environment("TALKAVATAR_SETTINGS", SCRATCH)
	_clean()
	FileAccess.open(MANIFEST, FileAccess.WRITE).store_string('{"items": []}')

func _process(_delta: float) -> bool:
	# Guard: a SCRIPT_ERROR mid-run aborts _process before quit(), which
	# would otherwise spin headless forever. Fail fast on repeated visits.
	_frames += 1
	if _frames > 1:
		print("TEST FAIL: did not reach quit (script error?)")
		quit(1)
		return true
	_test_labels()
	_test_voice_for()
	_open_setup()
	_test_male()
	_test_female()
	_test_language()
	_test_before_the_backend_answers()
	_test_the_call()
	_clean()
	print("TEST: voice picker %s" % ("OK" if _failures == 0
		else "FAIL (%d)" % _failures))
	quit(0 if _failures == 0 else 1)
	return true

func _open_setup() -> void:
	if _page != null:
		_page.free()
	_page = load("res://scenes/setup.tscn").instantiate()
	_page.manifest = MANIFEST
	root.add_child(_page)
	_gender = _page._avatar.get_node("Lines/GenderRow/GenderPicker")
	_voice = _page._avatar.get_node("Lines/VoiceRow/VoicePicker")

func _list_voices() -> void:
	_page._call._tts.voice_list_received.emit(PackedStringArray(SAMPLE_VOICES))

func _stored(key: String) -> String:
	return String(SettingsStore.load_settings(SCRATCH)[key])

## [his, hers]
func _stored_voices() -> Array:
	return SettingsStore.load_settings(SCRATCH)["voices"].values()

func _pick(picker: OptionButton, index: int) -> void:
	picker.select(index)
	picker.item_selected.emit(index)

func _test_male() -> void:
	_expect_eq(_page._avatar.get_node("Lines").get_children().map(
		func(n: Node) -> String: return n.name),
		["Title", "NameRow", "GenderRow", "LanguageRow", "VoiceRow"], "the name comes first")
	_expect_eq(_items(_gender), ["Male", "Female"], "gender choices")
	_expect_eq(_gender.selected, 0, "male at first")
	_expect_eq(_items(_voice), ["American - Adam"], "only his default yet")
	_expect_eq(_stored_voices(), ["", ""], "which is not a pick")
	_list_voices()
	# male voices only, by accent
	_expect_eq(_items(_voice), ["American - Adam",
		"British - Daniel", "Chinese - Odd"], "male voices listed, English first")
	_expect_eq(_voice.selected, 0, "the default at first")
	_pick(_voice, 1)
	_expect_eq(_stored_voices(), ["bm_daniel", ""], "the pick is stored")
	_list_voices()   # the backend restarted
	_expect_eq(_voice.selected, 1, "a new list keeps the pick")

func _test_female() -> void:
	_page._call._settings.put("system_prompt", "You are John. Be brief.")
	_test_name()
	_expect_eq(_stored("avatar"), "woman_v2", "the avatar is stored")
	_expect_eq(_items(_voice), ["American - Heart",
		"British - Emma", "Japanese - Tomoka"], "female voices listed")
	_expect_eq([_voice.selected, _stored_voices()], [0, ["bm_daniel", ""]],
		"her default, and his pick is kept")
	_expect_eq(_stored("system_prompt"), "You are John. Be brief.",
		"the user's own prompt stays as it is")
	_pick(_voice, 1)
	_expect_eq(_stored_voices(), ["bm_daniel", "bf_emma"], "both are stored")
	_pick(_gender, 0)
	_expect_eq(_voice.get_item_text(_voice.selected), "British - Daniel",
		"he has his voice again")
	_pick(_gender, 1)
	_expect_eq(_voice.get_item_text(_voice.selected), "British - Emma",
		"and she hers")
	_pick(_voice, 0)
	_expect_eq(_stored_voices(), ["bm_daniel", "af_heart"],
		"her default can be picked, too")
	_pick(_voice, 1)

## R-16: each avatar has a name of its own. Leaves her chosen, called Ada.
func _test_name() -> void:
	var edit: LineEdit = _page._avatar.get_node("Lines/NameRow/NameEdit")
	var settings: RefCounted = _page._call._settings
	_expect_eq(edit.text, "John", "his name at first")
	_name(edit, "  Max   Power ")
	_expect_eq(settings.avatar_name(), "Max Power", "a new name for him")
	_pick(_gender, 1)
	_expect_eq(edit.text, "Jane", "she has her own")
	_name(edit, "Ada")
	_pick(_gender, 0)
	_expect_eq(edit.text, "Max Power", "his is kept")
	_name(edit, " ")
	_expect_eq([settings.avatar_name(), edit.placeholder_text],
		["John", "John"], "an empty field stands for the default")
	edit.focus_exited.emit()
	_expect_eq(edit.text, "John", "which is shown on leaving it")
	# her name, written before she was picked
	_name(edit, "jane")
	_pick(_gender, 1)
	_expect_eq(edit.text, "Ada", "she is still called what she was last")
	_pick(_gender, 0)
	_expect_eq(edit.text, "John", "he is not called Jane")
	_pick(_gender, 1)
	_name(edit, "John")
	_pick(_gender, 0)
	_pick(_gender, 1)
	_expect_eq(edit.text, "Jane", "nor is she called John")
	_name(edit, "Ada")
	settings.flush_pending()
	_expect_eq(SettingsStore.load_settings(SCRATCH)["avatar_names"],
		{"man_v2": "", "woman_v2": "Ada"}, "stored")

func _name(edit: LineEdit, text: String) -> void:
	edit.text = text
	edit.text_changed.emit(text)

## R-33: a language decides which voices there are. Leaves Automatic and the
## picks as they were.
func _test_language() -> void:
	var language: OptionButton = _page._avatar.get_node(
		"Lines/LanguageRow/LanguagePicker")
	_expect_eq([language.selected, language.item_count, language.get_item_text(0)],
		[0, 9, "Automatic"], "Automatic at first")
	_pick(language, 3)
	_expect_eq([_stored("avatar_language"), _items(_voice)],
		["ja", ["Japanese - Alpha", "Japanese - Tomoka"]]
		if _items(_voice).size() == 2 else ["ja", ["Japanese - Tomoka"]],
		"Japanese voices only")
	_pick(language, 1)
	_expect_eq([language.text, _items(_voice)],
		["English", ["American - Heart", "British - Emma"]], "English voices only")
	_pick(language, 0)
	_expect_eq(_voice.item_count, 3, "all of hers again")
	_pick(_voice, 1)
	_expect_eq(_stored_voices(), ["bm_daniel", "bf_emma"], "back to Automatic")

func _test_before_the_backend_answers() -> void:
	_open_setup()
	_expect_eq([_gender.selected, _items(_voice), _voice.selected],
		[1, ["British - Emma"], 0],
		"the stored choices show at once")
	_page._call._tts.voice_list_received.emit(PackedStringArray())
	_expect_eq(_stored_voices(), ["bm_daniel", "bf_emma"], "an empty list drops nothing")
	_page._call._tts.voice_list_received.emit(PackedStringArray(["af_heart"]))
	_expect_eq([_voice.selected, _stored_voices()], [0, ["bm_daniel", ""]],
		"a voice that is gone goes back to the default, his is left alone")
	_page._call._settings.pick_voice("zm_odd")   # a hand-edited file
	_open_setup()
	_expect_eq([_items(_voice), _stored_voices()],
		[["American - Heart"], ["bm_daniel", ""]], "his voice is not for her")
	_list_voices()
	_pick(_voice, 1)
	_page.free()
	_page = null

## R-16: the call takes the choices and keeps them.
func _test_the_call() -> void:
	var chat: Node = load("res://scenes/chat.tscn").instantiate()
	var sup := chat.get_node("Supervisor")
	sup.start_backend = false
	sup.start_llama = false
	root.add_child(chat)
	_expect_eq(chat.get_node("Avatar").scene_file_path,
		"res://assets/woman_v2.vrm", "the call has the chosen avatar")
	_expect_eq(chat._tts._voice_opts.get("voice", ""), "bf_emma",
		"and the chosen voice")
	_expect_eq(chat._voice_opts()["avatar_name"], "Ada", "and her name")
	chat._tts.voice_list_received.emit(PackedStringArray(SAMPLE_VOICES))
	_expect_eq(chat._tts.voice, "bf_emma", "which stays")
	var panel: Node = chat._settings_window
	var labels := panel.find_children("*", "Label", true, false).map(
		func(l: Label) -> String: return l.text)
	_expect_eq(["Avatar", "Gender", "Voice"].filter(
		func(t: String) -> bool: return labels.has(t)), [],
		"its settings do not offer the avatar")
	_expect_eq(panel.page, "general", "they start with the user's name")
	chat.free()

func _test_voice_for() -> void:
	_expect_eq(AvatarCatalog.voice_for(0, "", "en"), "am_adam", "his own voice")
	_expect_eq(AvatarCatalog.voice_for(1, "", "en"), "af_heart", "her own voice")
	_expect_eq(AvatarCatalog.voice_for(1, "bf_emma", "en"), "bf_emma", "a pick")
	_expect_eq(AvatarCatalog.voice_for(0, "bf_emma", "en"), "am_adam",
		"a stored voice of the other gender is ignored")
	_expect_eq(AvatarCatalog.voice_for(1, "jf_tomoka", "en"), "af_heart",
		"and so is one that reads English wrongly")
	_expect_eq([AvatarCatalog.voice_for(1, "jf_tomoka", "ja"),
		AvatarCatalog.voice_for(1, "bf_emma", "ja"),
		AvatarCatalog.voice_for(0, "", "zh"),
		AvatarCatalog.voice_for(0, "", "fr")],
		["jf_tomoka", "jf_alpha", "zm_yunxi", "ff_siwis"],
		"R-33: a voice of the language")
	_expect_eq([AvatarCatalog.voice_for(1, "jf_tomoka", ""),
		AvatarCatalog.voice_for(1, "", ""), AvatarCatalog.voice_for(0, "", ""),
		AvatarCatalog.voice_for(0, "ff_siwis", ""),
		AvatarCatalog.voice_for(0, "xm_none", "")],
		["jf_tomoka", "af_heart", "am_adam", "ff_siwis", "am_adam"],
		"any voice when it is Automatic")
	for code: String in Languages.spoken():
		for i in 2:
			var voice := AvatarCatalog.voice_for(i, "", code)
			_expect(Languages.speaks(code, voice)
				and AvatarCatalog.offers(i, voice, code),
				"%s has a voice for each avatar: %s" % [code, voice])
	var settings := SettingsPanel.new("")
	settings.settings["avatar_language"] = "de"
	settings.settings["user_language"] = "hi"
	_expect_eq([settings.avatar_language(), settings.user_language()], ["", ""],
		"a language without a voice, or not understood, is Automatic")

func _items(picker: OptionButton) -> Array:
	return range(picker.item_count).map(
		func(i: int) -> String: return picker.get_item_text(i))

func _test_labels() -> void:
	for pair in [["am_adam", "American - Adam"],
			["af_heart", "American - Heart"], ["bf_emma", "British - Emma"],
			["qx_test", "Q - Test"]]:
		_expect_eq(VoicePicker.voice_label(pair[0]), pair[1],
			"label " + pair[0])

func _clean() -> void:
	for path in [SCRATCH, MANIFEST]:
		if FileAccess.file_exists(path):
			DirAccess.remove_absolute(ProjectSettings.globalize_path(path))

func _expect(ok: bool, what: String) -> void:
	_expect_eq(ok, true, what)

func _expect_eq(got: Variant, want: Variant, what: String) -> void:
	if str(got) != str(want):
		print("TEST FAIL (%s): got %s, want %s" % [what, got, want])
		_failures += 1
	else:
		print("TEST OK (%s): %s" % [what, got])
