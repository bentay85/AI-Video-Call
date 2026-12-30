extends RefCounted
## The Kokoro voice dropdown (R-16). The catalog comes from the backend
## ("voices" request), limited to the voices of the chosen avatar's gender and,
## unless it is Automatic, of its language (AvatarCatalog.offers, R-33). The voice in use is selected
## (AvatarCatalog.voice_for): the stored pick, one for each avatar, or
## the avatar's default.
##
## Owned by avatar_card.gd: setup() once, refresh() when the avatar changed.

const Log := preload("res://scripts/log.gd")
const AvatarCatalog := preload("res://scripts/avatar_catalog.gd")
const Languages := preload("res://scripts/ui/languages.gd")
const SettingsPanel := preload("res://scripts/ui/settings_panel.gd")

## Kokoro voice-id naming: first letter = accent, second = gender (m/f).
const VOICE_ACCENTS := {"a": "American", "b": "British", "z": "Chinese",
	"j": "Japanese", "e": "Spanish", "f": "French", "i": "Italian",
	"p": "Brazilian", "h": "Hindi"}

## Everything the backend can speak, also what is not offered; empty until it answers.
var catalog := PackedStringArray()
## Voice ids behind the picker items (order matches the OptionButton).
var voice_ids := PackedStringArray()

var _picker: OptionButton
var _settings: SettingsPanel


func _init(picker: OptionButton, settings: SettingsPanel) -> void:
	_picker = picker
	_settings = settings


func setup() -> void:
	_picker.item_selected.connect(on_selected)
	refresh()


func on_voice_list(voices: PackedStringArray) -> void:
	catalog = voices
	refresh()


## List the voices the avatar can have, the English ones first, then by accent and name. Before
## the backend has answered that is only the one in use.
func refresh() -> void:
	var avatar := AvatarCatalog.index_for(String(_settings.settings["avatar"]))
	var language := _settings.avatar_language()
	var picked := _settings.picked_voice()
	if not picked.is_empty() and (not AvatarCatalog.offers(avatar, picked, language)
			or not (catalog.is_empty() or catalog.has(picked))):
		Log.log("Setup: voice %s does not fit or is gone, back to the default" % picked)
		picked = ""
		_settings.pick_voice("")
	var in_use := AvatarCatalog.voice_for(avatar, picked, language)
	var known := [in_use] if catalog.is_empty() else Array(catalog)
	var order := known.filter(func(v: String) -> bool:
		return AvatarCatalog.offers(avatar, v, language))
	order.sort_custom(_compare_voices)
	voice_ids = PackedStringArray(order)
	_picker.clear()
	for v in voice_ids:
		_picker.add_item(voice_label(v))
	_picker.selected = voice_ids.find(in_use)


func on_selected(item: int) -> void:
	_settings.pick_voice(voice_ids[item])
	Log.log("Setup: voice -> %s" % voice_ids[item])


## Dropdown label from the Kokoro voice id: "American - Adam". The gender is
## not repeated: the Gender row above already says it.
static func voice_label(voice: String) -> String:
	return "%s - %s" % [_accent(voice), _voice_pretty_name(voice)]


## Unknown prefixes fall back to the raw upper-cased letter.
static func _accent(voice: String) -> String:
	return VOICE_ACCENTS.get(voice.left(1), voice.left(1).to_upper())


static func _voice_pretty_name(voice: String) -> String:
	var parts: PackedStringArray = voice.split("_", true, 1)
	var name: String = parts[1] if parts.size() > 1 else voice
	return name.replace("_", " ").to_pascal_case()


## English first, then by accent, then by name.
static func _compare_voices(a: String, b: String) -> bool:
	return [not Languages.speaks("en", a), _accent(a), _voice_pretty_name(a)] \
		< [not Languages.speaks("en", b), _accent(b), _voice_pretty_name(b)]
