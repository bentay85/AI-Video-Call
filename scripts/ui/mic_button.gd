extends RefCounted
## The mute button of the call bar (R-18, R-20): one look per microphone state, the live
## details (state, level, what went wrong) in the tooltip. chat.gd decides
## what a press does.

const CallBar := preload("res://scripts/ui/call_bar.gd")
const ICON_ON := preload("res://assets/icons/mic.svg")
const ICON_OFF := preload("res://assets/icons/mic_off.svg")

## Why the microphone could not be opened; "" = nothing wrong.
var problem := ""

var _item: Node
var _tts: Node
var _voice_state := "idle"
var _level := 0.0


func _init(item: Node, tts: Node) -> void:
	_item = item
	_tts = tts


func setup() -> void:
	_tts.voice_state_changed.connect(func(state: String) -> void:
		_voice_state = state
		refresh())
	_tts.mic_state_changed.connect(func(on: bool) -> void:
		if on:
			problem = ""
		refresh())
	_tts.voice_level.connect(func(level: float) -> void:
		_level = level
		refresh())
	refresh()


## Also carries failures that have nothing to do with the microphone (a turn
## the LLM did not answer): with the microphone open those are not about it.
func on_failed(message: String) -> void:
	if not _tts.is_mic_active():
		problem = message
	refresh()


## Not muted, but the microphone did not open: a press tries again.
func failed() -> bool:
	return _tts.wants_mic() and not _tts.is_mic_active() \
		and not problem.is_empty()


func refresh() -> void:
	var muted: bool = not _tts.wants_mic()
	if failed():
		CallBar.look(_item, "Retry mic", ICON_OFF, CallBar.OFF,
			"The microphone did not open: %s. Click to try again" % problem)
	elif muted:
		CallBar.look(_item, "Unmute", ICON_OFF, CallBar.OFF,
			"The microphone is off and nothing is heard. Click to talk again. "
			+ "Typing works either way")
	elif _tts.is_mic_active():
		CallBar.look(_item, "Mute", ICON_ON, CallBar.ON, ("The microphone is on, just talk "
			+ "(%s, level %d%%). Click to mute it")
			% [_voice_state, roundi(_level * 100.0)])
	else:
		CallBar.look(_item, "Mute", ICON_ON, CallBar.ON,
			"The microphone is being opened. Click to mute it")

