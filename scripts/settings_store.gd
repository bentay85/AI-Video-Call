class_name SettingsStore
extends RefCounted
## User settings persisted in `settings.json` at the project root (R-12).
##
## What is restorable between runs: chosen avatar, the avatars' names and Kokoro voices, system
## prompt, the settings of each model, which camera, microphone and speakers, and the
## transcript's width.
## Saves are atomic (temp file + rename, B-16) and loaded numbers are
## clamped to RANGES, so a crash mid-save or a hand edit cannot leave the
## app running on garbage. A stored device that is not connected is replaced
## by the default one (audio_devices.gd, camera_picker.gd). The file is gitignored; a
## missing file is created with the defaults (R-21) and a corrupt one falls
## back to them (they mirror the backend's own defaults, see
## backend/src/llm.py and voice.py), so first run and hand-edited
## files are both safe.

const Log := preload("res://scripts/log.gd")
const AvatarCatalog := preload("res://scripts/avatar_catalog.gd")
const Languages := preload("res://scripts/ui/languages.gd")

const DEFAULTS := {
	"version": 3,           # of the defaults, see OLD_SILENCE_MS and below it
	"avatar": "",           # avatar id from chat.gd AVATARS; "" = default (B-17)
	# R-33: codes of languages.gd, "" = Automatic
	"user_language": "",
	"avatar_language": "",
	# The voice and the name of each avatar, by its id (R-16); "" = the one in
	# AvatarCatalog
	"voices": {
		"man_v2": "",
		"woman_v2": "",
	},
	"avatar_names": {
		"man_v2": "",
		"woman_v2": "",
	},
	"user_name": "User",    # what the avatar calls the user; "" = no name
	"location": "",         # where the user is, in their words; "" = not told (R-40)
	"system_prompt": "",    # "" = the default for the avatar on stage
	"sampling": {
		"temperature": 0.7,
		"top_p": 0.8,
		"top_k": 20,
		"min_p": 0.01,
		"repeat_penalty": 1.0,
		"presence_penalty": 0.0,
		"max_tokens": 300,
	},
	# What Qwen4 remembers (R-39)
	"context": {
		"length": 8192,     # tokens; llama-server reserves it at its start
		"history": "full",  # drop when it is full; "turns": after "turns" turns
		"turns": 6,
		"pictures": 1,      # with the latest; 0 = as many as fit
	},
	"vad": {
		"threshold": 0.5,
		"min_silence_ms": 200,
		"speech_pad_ms": 100,
		"min_speech_ms": 192,
		"max_utterance_s": 15,
	},
	"tools": {
		"search": false,    # web search through Exa (R-37)
	},
	# MCP servers (R-36): {"name", "target": address or command, "token", "ask"}
	"servers": [],
	# Newer versions and another model (R-38), see setup/newest.gd
	"advanced": {
		"enabled": false,
		"llama": false,     # the newest instead of the tested one
		"python": false,
		"model": "",        # path from the root, "" = the tested one
		"works": "",        # the last choice that passed the check, as JSON
	},
	"echo": {
		"enabled": true,    # takes the speakers out of the microphone (R-34)
	},
	"wake": {
		"enabled": false,   # answers only after its name was said (R-35)
	},
	"stt": {
		"device": "gpu",    # or "cpu"
	},
	"tts": {
		"speed": 1.0,
	},
	"ui": {
		"transcript_width": 280,
	},
	"logs": {
		"enabled": false,   # counts from the next start on (R-9)
	},
	# Vision (R-18): the index of the webcam and the largest picture the model
	# gets (R-21). Whether it or screen sharing is
	# on is not stored (R-26).
	"vision": {
		"camera": 0,
		"megapixels": 0.5,
	},
	# What was picked last, by name (R-21); "" = the default one.
	"devices": {
		"camera": "",
		"microphone": "",
		"speakers": "",
	},
}

## The sampling defaults that were written to every settings.json while the
## app ran on Gemma. Nobody chose them, and greedy decoding makes a small Qwen4
## quant repeat itself: load them as unset. A file with top_k is newer: there
## the user did choose them.
const OLD_SAMPLING := {"temperature": 0.0, "top_p": 1.0}

## The pause that ended a turn by default (R-31), written to every settings.json
## before the files had a version: load it as unset there.
const OLD_SILENCE_MS := 500
## Up to version 1 old turns were dropped after this many by default (R-39).
const OLD_TURNS := 6
## Up to version 2 this was the default; it made the replies go on (R-44).
const OLD_PRESENCE := 1.5

## Allowed [min, max] for numeric settings, also of the controls in
## settings_window.gd. Out-of-range stored values are
## clamped on load (B-16) instead of reaching the backend raw.
const RANGES := {
	"sampling": {
		"temperature": [0.0, 2.0],
		"top_p": [0.0, 1.0],
		"top_k": [0, 200],
		"min_p": [0.0, 1.0],
		"repeat_penalty": [1.0, 2.0],
		"presence_penalty": [0.0, 2.0],
		"max_tokens": [32, 2048],
	},
	"context": {
		"length": [8192, 131072],
		"turns": [1, 200],
		"pictures": [0, 20],
	},
	"vad": {
		"threshold": [0.05, 0.95],
		"min_silence_ms": [200, 2000],
		"speech_pad_ms": [0, 1000],
		"min_speech_ms": [32, 512],
		"max_utterance_s": [5, 60],
	},
	"tts": {
		"speed": [0.5, 2.0],
	},
	"ui": {
		"transcript_width": [240, 900],
	},
	"vision": {
		"camera": [0, 16],
		"megapixels": [0.1, 2.0],
	},
}


## Did the user switch logs on (R-9)? Asked before there is a log, so it says
## nothing about a missing or broken file: load_settings() does.
static func logs_enabled(path: String) -> bool:
	if path.is_empty() or not FileAccess.file_exists(path):
		return false
	var json := JSON.new()
	if json.parse(FileAccess.get_file_as_string(path)) != OK \
			or not (json.data is Dictionary):
		return false
	var logs: Variant = json.data.get("logs")
	return logs is Dictionary and logs.get("enabled") is bool \
		and logs["enabled"]


## Load with defaults filled in for anything missing or of the wrong type.
## A missing file is written out with the defaults, so the user can inspect
## and hand-edit it after the first run (R-21). Keys in the file that are not
## in DEFAULTS (for example from an older build) are
## dropped on the next save.
static func load_settings(path: String) -> Dictionary:
	var out: Dictionary = DEFAULTS.duplicate(true)
	if not FileAccess.file_exists(path):
		if save_settings(path, out):
			Log.log("SettingsStore: created %s with the defaults" % path)
		else:
			push_warning(("SettingsStore: %s does not exist and could not be "
				+ "created; using defaults for this run only") % path)
		return out
	var f := FileAccess.open(path, FileAccess.READ)
	if f == null:
		push_warning("SettingsStore: cannot open %s (error %d); using defaults"
			% [path, FileAccess.get_open_error()])
		return out
	var text := f.get_as_text()
	f.close()
	var parsed: Variant = JSON.parse_string(text)
	if not (parsed is Dictionary):
		push_warning("SettingsStore: %s is not a JSON object; using defaults"
			% path)
		return out
	var data: Dictionary = parsed
	for key in DEFAULTS:
		var want: Variant = DEFAULTS[key]
		if not data.has(key):
			continue
		var got: Variant = data[key]
		if want is Dictionary:
			if got is Dictionary:
				for sub in want:
					if got.has(sub):
						out[key][sub] = _clamp(key, sub,
							_coerce(got[sub], want[sub]))
		else:
			out[key] = _coerce(got, want)
	out["servers"] = _servers(out["servers"])
	var sampling: Dictionary = out["sampling"]
	var stored: Variant = data.get("sampling")
	if stored is Dictionary and not stored.has("top_k") \
			and sampling["temperature"] == OLD_SAMPLING["temperature"] \
			and sampling["top_p"] == OLD_SAMPLING["top_p"]:
		sampling["temperature"] = DEFAULTS["sampling"]["temperature"]
		sampling["top_p"] = DEFAULTS["sampling"]["top_p"]
		Log.log("SettingsStore: old default sampling replaced by %s" % sampling)
	if not data.has("version") and out["vad"]["min_silence_ms"] == OLD_SILENCE_MS:
		out["vad"]["min_silence_ms"] = DEFAULTS["vad"]["min_silence_ms"]
		Log.log("SettingsStore: the old default pause of %d ms is now %d ms"
			% [OLD_SILENCE_MS, out["vad"]["min_silence_ms"]])
	var context: Dictionary = out["context"]
	if int(out["version"]) < 2 and context["history"] == "turns" \
			and context["turns"] == OLD_TURNS:
		context["history"] = DEFAULTS["context"]["history"]
		Log.log("SettingsStore: old turns are now dropped when the context is "
			+ "full, not after %d" % OLD_TURNS)
	if int(out["version"]) < 3 \
			and is_equal_approx(out["sampling"]["presence_penalty"], OLD_PRESENCE):
		out["sampling"]["presence_penalty"] = DEFAULTS["sampling"]["presence_penalty"]
		Log.log("SettingsStore: the presence penalty is now off, not %.1f"
			% OLD_PRESENCE)
	if data.has("language"):
		_split_language(out, data)
	out["version"] = DEFAULTS["version"]
	return out


## There was one language, the predominant one, and a switch to keep to it. The
## avatar keeps the voice it had with them (R-33).
static func _split_language(out: Dictionary, data: Dictionary) -> void:
	var old := str(data["language"])
	if not Languages.ALL.has(old):
		old = "en"
	var spoken := old if Languages.spoken().has(old) else "en"
	for i in AvatarCatalog.AVATARS.size():
		var id: String = AvatarCatalog.AVATARS[i]["id"]
		var voice := AvatarCatalog.voice_for(i, out["voices"][id], spoken)
		out["voices"][id] = "" if voice == AvatarCatalog.default_voice(i) \
			else voice
	var languages: Variant = data.get("languages")
	if languages is Dictionary and languages.get("one") is bool \
			and languages["one"]:
		out["user_language"] = old if Languages.heard().has(old) else ""
		out["avatar_language"] = spoken
	Log.log("SettingsStore: the language %s is now: user \"%s\", avatar \"%s\", voices %s"
		% [old, out["user_language"], out["avatar_language"], out["voices"]])


## Atomic save (B-16): write <path>.tmp, then rename it over <path>. A crash
## mid-write leaves the old file intact instead of a truncated one that the
## next load would silently replace with defaults.
static func save_settings(path: String, settings: Dictionary) -> bool:
	var tmp := path + ".tmp"
	var f := FileAccess.open(tmp, FileAccess.WRITE)
	if f == null:
		push_error("SettingsStore: cannot write %s (error %d)"
			% [tmp, FileAccess.get_open_error()])
		return false
	f.store_string(JSON.stringify(settings, "  ") + "\n")
	f.close()  # Windows cannot rename an open file; close explicitly
	var err := DirAccess.rename_absolute(tmp, path)
	if err != OK:
		push_error("SettingsStore: cannot replace %s (%s)"
			% [path, error_string(err)])
		DirAccess.remove_absolute(tmp)
		return false
	return true


static func _clamp(section: String, key: String, value: Variant) -> Variant:
	var r: Variant = (RANGES.get(section, {}) as Dictionary).get(key)
	if r == null or not (value is int or value is float):
		return value
	var lo: Variant = r[0]
	var hi: Variant = r[1]
	if value < lo or value > hi:
		var fixed: Variant = clampf(value, lo, hi) if value is float \
			else clampi(value, lo, hi)
		push_warning("SettingsStore: %s.%s=%s out of range, using %s"
			% [section, key, value, fixed])
		return fixed
	return value


## Keep stored values usable: JSON turns everything into float/string, and
## hand-edited files can hold anything. Defaults win on mismatch.
## The usable entries of a hand-edited list, with every field.
static func _servers(stored: Array) -> Array:
	var out := []
	for entry: Variant in stored:
		if not (entry is Dictionary):
			continue
		var server := {"name": _coerce(entry.get("name"), ""),
			"target": _coerce(entry.get("target"), ""),
			"token": _coerce(entry.get("token"), ""),
			"ask": _coerce(entry.get("ask"), true)}
		if server["name"] != "" and server["target"] != "" and not out.any(
				func(s: Dictionary) -> bool: return s["name"] == server["name"]):
			out.append(server)
	return out


static func _coerce(got: Variant, want: Variant) -> Variant:
	if want is String:
		return got if got is String else want
	if want is bool:
		return got if got is bool else want
	if want is Array:
		return got if got is Array else want.duplicate()
	if want is int:
		if got is int or got is float:
			return int(got)
		return want
	if want is float:
		if got is int or got is float:
			return float(got)
		return want
	return got
