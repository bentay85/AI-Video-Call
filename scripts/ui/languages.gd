extends RefCounted
## The languages to choose from (R-33). backend/src/languages.py has the
## same codes and says what is heard and spoken for each.

## The choice to leave it to the avatar
const AUTOMATIC := ""

## In the order they are offered: first those that are heard and spoken.
## "voices": first letters of the Kokoro voices that speak it, "" = none does.
## "heard": false where speech-to-text does not know it.
const ALL := {
	"en": {"name": "English", "voices": "ab"},
	"zh": {"name": "Chinese", "voices": "z"},
	"ja": {"name": "Japanese", "voices": "j"},
	"es": {"name": "Spanish", "voices": "e"},
	"fr": {"name": "French", "voices": "f"},
	"it": {"name": "Italian", "voices": "i"},
	"pt": {"name": "Portuguese", "voices": "p"},
	"hi": {"name": "Hindi", "voices": "h", "heard": false},
	"de": {"name": "German", "voices": ""},
	"nl": {"name": "Dutch", "voices": ""},
	"pl": {"name": "Polish", "voices": ""},
	"el": {"name": "Greek", "voices": ""},
	"ko": {"name": "Korean", "voices": ""},
	"vi": {"name": "Vietnamese", "voices": ""},
	"ar": {"name": "Arabic", "voices": ""},
}


## What the user can speak
static func heard() -> Array:
	return ALL.keys().filter(
		func(code: String) -> bool: return ALL[code].get("heard", true))


## What the avatar can speak
static func spoken() -> Array:
	return ALL.keys().filter(
		func(code: String) -> bool: return ALL[code]["voices"] != "")


## Is it a voice of this language, or with Automatic of any?
static func speaks(code: String, voice: String) -> bool:
	if code == AUTOMATIC:
		return spoken().any(
			func(one: String) -> bool: return speaks(one, voice))
	return voice != "" and String(ALL[code]["voices"]).contains(voice.left(1))


## Automatic and `codes`; the code is the metadata of its item.
static func fill(picker: OptionButton, codes: Array, chosen: String) -> void:
	picker.clear()
	for code: String in [AUTOMATIC] + codes:
		picker.add_item("Automatic" if code == AUTOMATIC
			else String(ALL[code]["name"]))
		picker.set_item_metadata(-1, code)
		if code == chosen:
			picker.select(picker.item_count - 1)
