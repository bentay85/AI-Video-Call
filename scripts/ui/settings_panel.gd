extends RefCounted
## The persisted settings (R-12), which settings_window.gd shows: system prompt,
## name and the values of each model. Also what the avatar can
## be shown (R-18), which the call bar switches. Owns the settings dictionary, its
## file path and the debounced save (B-16). Audio devices are deliberately
## not stored here (R-21). The Setup page edits the same file: name, camera,
## avatar and voice (call_card.gd, avatar_card.gd).
##
## Lifecycle (chat.gd): new(path) in _enter_tree, so the saved avatar is
## known before the rig is built; start(host) first thing in _ready.

const AvatarCatalog := preload("res://scripts/avatar_catalog.gd")
const Log := preload("res://scripts/log.gd")
const Languages := preload("res://scripts/ui/languages.gd")

## Emitted after the camera or sharing was switched, so
## the host can push it to the backend and refresh what depends on it.
signal vision_changed()
## The system prompt (at once) or a value of a model (debounced like the
## save) changed, so the host can push them to the live conversation.
signal conversation_changed()
## How Cohere runs changed (at once): it is no part of a conversation, and
## can be changed before one starts.
signal stt_changed()
## The tool servers or web search changed (at once, R-36): shared by both pages.
signal tools_changed()
## Another version or model was chosen (R-38): the Setup page loads it.
signal engines_changed()
## The user's name changed (at once, for the initials).
signal name_changed()

## Editor/repo layout default. "" = in-memory only: headless runs that did
## not choose a file never read or write the user's real settings.json.
const SETTINGS_FILE := "res://settings.json"
## Spin boxes fire per tick; saves are debounced (B-16) and flushed on exit.
const SAVE_DEBOUNCE_S := 0.4

## What the avatar can be shown (R-18), by the ids the backend understands.
const SCREEN := "desktop"
const CAMERA := "webcam"

## What the avatar is told to be until the user writes something else (R-12).
## Its name is not in here: the backend adds avatar_name() (R-16).
const DEFAULT_PROMPT := "You are a friendly and concise companion in a video call."
## Always added to it (R-29): {user} is the name, or "the user".
const CALL_FACTS := "You are in a video call with {user}. You talk live: " \
	+ "they hear your voice and see you on their screen. You see {user} only " \
	+ "while their webcam is on, and what is on their screen only while they " \
	+ "share it. They can switch both on and off at any time.{call}"
const CALL_BY_NAME := " The user's name is {user}. As in any talk between two " \
	+ "people, almost all your replies do not contain it. Say it only when " \
	+ "it is natural, such as in a greeting or when they ask for it."
## With a location (R-40)
const PLACE := " {user} is in {place}: they told you, so you know it without a " \
	+ "picture, and say it when they ask where they are. Use that for what depends on the place, " \
	+ "such as the weather, the news or what is nearby, also in what you " \
	+ "search for. Do not ask where they are, and do not bring it up otherwise."
const MAX_NAME := 40
const MAX_LOCATION := 80
## What the backend calls the web search (tools.py), so no server can.
const SEARCH := "Web search"

var path: String
var settings: Dictionary = SettingsStore.DEFAULTS.duplicate(true)
var save_timer: Timer
var apply_timer: Timer

## The monitor being shared: x, y, width, height in desktop pixels (R-27).
var share_area := {}
## The window to share instead, {id, name, app}; {} = the whole monitor. For
## this run only, so static: it outlasts a call.
static var shared_window := {}

var _shown := {}   # SCREEN / CAMERA -> true while on; never stored (R-26)


func _init(settings_path: String) -> void:
	path = settings_path
	if not path.is_empty():
		settings = SettingsStore.load_settings(path)


## Where settings live for this run. Exported build: res:// is inside the
## read-only .pck, so per-user settings move to user://.
## Editor runs keep the repo-root settings.json; headless runs (the test
## suite) that did not pick a scratch file stay in memory.
## TALKAVATAR_SETTINGS names a file for tests that go through both pages.
static func resolve_path(requested: String) -> String:
	var scratch := OS.get_environment("TALKAVATAR_SETTINGS")
	if scratch != "" and requested == SETTINGS_FILE:
		return scratch
	if not OS.has_feature("editor"):
		return "user://settings.json"
	if DisplayServer.get_name() == "headless" and requested == SETTINGS_FILE:
		return ""   # tests: never touch the user's settings.json
	return requested


static func log_settings(text: String) -> void:
	Log.log("settings: " + text)


## Create the debounce timer under `host` (it needs to be in the tree).
func start(host: Node) -> void:
	save_timer = Timer.new()
	save_timer.one_shot = true
	save_timer.timeout.connect(flush)
	host.add_child(save_timer)
	apply_timer = Timer.new()
	apply_timer.one_shot = true
	apply_timer.timeout.connect(func() -> void: conversation_changed.emit())
	host.add_child(apply_timer)


## Set one top-level key (voice, avatar) and schedule a save.
func put(key: String, value: Variant) -> void:
	settings[key] = value
	save()


## Debounced (B-16): spin boxes fire once per tick, so a drag used to rewrite
## the file dozens of times. The last change wins after SAVE_DEBOUNCE_S;
## flush_pending() on exit writes a save that is still waiting.
func save() -> void:
	if path.is_empty():
		return
	if save_timer == null or not save_timer.is_inside_tree():
		flush()
		return
	save_timer.start(SAVE_DEBOUNCE_S)


## Same debounce for the live conversation: one update per edit, not one per
## spin box tick.
func _save_and_apply() -> void:
	save()
	if apply_timer != null:   # not on the Setup page: no conversation yet
		apply_timer.start(SAVE_DEBOUNCE_S)


## Write settings now (debounce timer, exit, tests).
func flush() -> void:
	if save_timer != null:
		save_timer.stop()
	if path.is_empty():
		return
	if not SettingsStore.save_settings(path, settings):
		push_warning("chat: could not persist settings.json")


func flush_pending() -> void:
	if save_timer != null and not save_timer.is_stopped():
		flush()   # a debounced save still pending


# -------------------------------------------------------------------- vision

func vision_opts() -> Dictionary:
	var opts: Dictionary = (settings["vision"] as Dictionary).duplicate(true)
	opts["source"] = vision_source()
	opts["self_view"] = shows(CAMERA)
	opts.merge(share_area)
	opts["window"] = int(shared_window.get("id", 0))
	return opts


## The one picture the model gets. Two would slow every reply down, so the
## screen goes before the camera (R-26).
func vision_source() -> String:
	return SCREEN if shows(SCREEN) else CAMERA if shows(CAMERA) else "off"


func shows(source: String) -> bool:
	return _shown.has(source)


## Switch the camera or screen sharing on or off, independent of each other.
func set_shown(source: String, on: bool) -> void:
	if on == shows(source):
		return
	if on:
		_shown[source] = true
	else:
		_shown.erase(source)
	log_settings("%s %s, the model gets: %s" % [source,
		"on" if on else "off", vision_source()])
	vision_changed.emit()


## Which camera, as the backend counts them (R-28).
func set_camera(index: int) -> void:
	if index == int(settings["vision"]["camera"]):
		return
	settings["vision"]["camera"] = index
	save()


## The device picked last, by name: "camera", "microphone" or "speakers"; "" =
## the default one (R-21).
func device(kind: String) -> String:
	return settings["devices"][kind]


func set_device(kind: String, name: String) -> void:
	if name != device(kind):
		settings["devices"][kind] = name
		save()


## One-line description of a source (tooltip, tile and log).
func vision_summary(source: String) -> String:
	if source == CAMERA:
		return "webcam %d" % int(settings["vision"]["camera"])
	if not shared_window.is_empty():   # not its title: that can be private
		return "window of %s" % shared_window["app"]
	return "monitor of %dx%d at %d,%d" % [share_area.get("width", 0),
		share_area.get("height", 0), share_area.get("x", 0),
		share_area.get("y", 0)]


# ------------------------------------------------------- system prompt (R-12)

## The prompt in use. Only one the user wrote is stored.
func prompt() -> String:
	var own := String(settings["system_prompt"])
	return own if not own.is_empty() else DEFAULT_PROMPT


## What the backend gets: the prompt above and what is true of every call.
func full_prompt() -> String:
	var name := user_name()
	return prompt() + "\n\n" + (CALL_FACTS.format({
		"call": CALL_BY_NAME if name != "" else ""})
		+ (PLACE if location() != "" else "")).format({
		"user": name if name != "" else "the user", "place": location()})


## The next turn uses this one; an empty one stands for the default.
func update_prompt(text: String) -> void:
	_store_prompt(text)
	log_settings("system prompt -> %d chars%s" % [prompt().length(),
		" (default)" if String(settings["system_prompt"]).is_empty() else ""])
	conversation_changed.emit()


func _store_prompt(text: String) -> void:
	text = text.strip_edges()
	if text == DEFAULT_PROMPT:
		text = ""
	if text != String(settings["system_prompt"]):
		put("system_prompt", text)


# ------------------------------------------------------- avatar's name and voice (R-16)

## What the chosen avatar is called.
func avatar_name() -> String:
	var own := String(settings["avatar_names"][_avatar()["id"]])
	return own if not own.is_empty() else default_avatar_name()


func default_avatar_name() -> String:
	return String(_avatar()["name"])


## Another avatar, with the name last used for it. Whoever was called by the new
## one's default name got it before the gender was picked: it was not for them.
func set_avatar(index: int) -> void:
	var before: String = _avatar()["id"]
	var next: Dictionary = AvatarCatalog.AVATARS[index]
	if before != next["id"] and String(settings["avatar_names"][before]) \
			.nocasecmp_to(String(next["name"])) == 0:
		settings["avatar_names"][before] = ""
		log_settings("\"%s\" is not kept as the name of %s" % [next["name"], before])
	put("avatar", String(next["id"]))


## The default name, and an empty one, are stored as "".
func set_avatar_name(text: String) -> void:
	text = _clean_name(text)
	if text == default_avatar_name():
		text = ""
	var id: String = _avatar()["id"]
	if text != String(settings["avatar_names"][id]):
		settings["avatar_names"][id] = text
		save()


## What the avatar always answers in (R-33), "" = Automatic.
func avatar_language() -> String:
	var code := String(settings["avatar_language"])
	return code if Languages.spoken().has(code) else Languages.AUTOMATIC


func set_avatar_language(code: String) -> void:
	put("avatar_language", code)


## The only language the avatar listens for (R-33), "" = Automatic.
func user_language() -> String:
	var code := String(settings["user_language"])
	return code if Languages.heard().has(code) else Languages.AUTOMATIC


## The dropdown on either page.
func bind_user_language(picker: OptionButton) -> void:
	picker.tooltip_text = "The language you speak.\nAutomatic: the avatar " \
		+ "recognizes it, and you can change it at any time.\nA language: it " \
		+ "understands only that one. Helps when short sentences are misheard " \
		+ "as another language"
	Languages.fill(picker, Languages.heard(), user_language())
	picker.item_selected.connect(func(item: int) -> void:
		set_user_language(picker.get_item_metadata(item)))


func set_user_language(code: String) -> void:
	if code == user_language():
		return
	settings["user_language"] = code
	log_settings("user language -> %s" % (code if code != "" else "automatic"))
	_save_and_apply()


## The voice picked for the chosen avatar, "" = its default (R-16).
func picked_voice() -> String:
	return String(settings["voices"][_avatar()["id"]])


func pick_voice(voice: String) -> void:
	settings["voices"][_avatar()["id"]] = voice
	save()


func _avatar() -> Dictionary:
	return AvatarCatalog.AVATARS[
		AvatarCatalog.index_for(String(settings["avatar"]))]


static func _clean_name(text: String, longest := MAX_NAME) -> String:
	return " ".join(text.split(" ", false)).left(longest)


# ---------------------------------------------------------- user's name (R-29)

func user_name() -> String:
	return String(settings["user_name"])


## The field on either page: every key press counts.
func bind_name(edit: LineEdit) -> void:
	edit.max_length = MAX_NAME
	edit.text = user_name()
	edit.text_changed.connect(set_user_name)


func set_user_name(text: String) -> void:
	text = _clean_name(text)
	if text == user_name():
		return
	settings["user_name"] = text
	_save_and_apply()
	name_changed.emit()


## Where the user is, "" = not told (R-40).
func location() -> String:
	return String(settings["location"])


## The field on either page, like the one for the name.
func bind_location(edit: LineEdit) -> void:
	edit.max_length = MAX_LOCATION
	edit.placeholder_text = "Not told, for example Singapore"
	edit.tooltip_text = "Where you are now, for questions like \"What is the " \
		+ "weather today?\".\nCounts from the next turn on. With web search " \
		+ "on, it can be part of what is searched for"
	edit.text = location()
	edit.text_changed.connect(set_location)


func set_location(text: String) -> void:
	text = _clean_name(text, MAX_LOCATION)
	if text == location():
		return
	settings["location"] = text
	_save_and_apply()


## "John" -> "J", "Mary Ann Tay" -> "MT", as video calls show who has no picture.
func initials() -> String:
	var words := user_name().split(" ", false)
	if words.is_empty():
		return "You"
	var text := words[0].left(1)
	if words.size() > 1:
		text += words[-1].left(1)
	return text.to_upper()


# --------------------------------------------------------------- other settings


## One value of a model: "sampling" and "context" (Qwen4), "stt" (Cohere), "tts" (Kokoro),
## "vad" (Silero) or "vision" (the pictures for Qwen4). Also "logs".
func set_value(section: String, key: String, value: Variant) -> void:
	if settings[section][key] == value:
		return
	settings[section][key] = value
	log_settings("%s %s -> %s" % [section, key, value])
	if section == "vision":
		save()
		vision_changed.emit()   # has a message of its own
		return
	if section == "advanced":
		save()
		engines_changed.emit()
		return
	if section == "logs":
		save()   # for the next start, no part of a conversation
		return
	_save_and_apply()
	if section == "stt":
		stt_changed.emit()
	if section == "tools":
		tools_changed.emit()


# --------------------------------------------------------- tool servers (R-36)

func tools_opts() -> Dictionary:
	return {"search": settings["tools"]["search"],
		"servers": (settings["servers"] as Array).duplicate(true)}


func can_add_server(name: String, target: String) -> bool:
	name = name.strip_edges()
	return name != "" and target.strip_edges() != "" and name != SEARCH \
		and not settings["servers"].any(
			func(s: Dictionary) -> bool: return s["name"] == name)


func add_server(name: String, target: String, token: String) -> void:
	if can_add_server(name, target):
		settings["servers"].append({"name": name.strip_edges(),
			"target": target.strip_edges(), "token": token.strip_edges(),
			"ask": true})
		_servers_changed("added")


func remove_server(name: String) -> void:
	settings["servers"] = settings["servers"].filter(
		func(s: Dictionary) -> bool: return s["name"] != name)
	_servers_changed("removed")


func set_server_asks(name: String, on: bool) -> void:
	for server: Dictionary in settings["servers"]:
		if server["name"] == name:
			server["ask"] = on
	_servers_changed("asks first" if on else "does not ask")


## Never logs an address or command: a key can be in it.
func _servers_changed(what: String) -> void:
	log_settings("tool server %s, %d now" % [what, settings["servers"].size()])
	save()
	tools_changed.emit()


## How wide the user made the transcript (R-20).
func set_transcript_width(width: int) -> void:
	if settings["ui"]["transcript_width"] != width:
		settings["ui"]["transcript_width"] = width
		save()
