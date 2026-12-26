extends RefCounted
## Audio input/output pickers (R-12, R-21): the microphone list comes from
## the backend (it captures), the speaker list from Godot's AudioServer (it
## plays), and a Bluetooth profile clash between the two is flagged under
## the pickers. Picks live for THIS run only (both pages share them): they are deliberately not
## written to settings.json, because a stored device name goes stale when a
## headset is unplugged or switches Bluetooth profile and then silently
## means silence.
##
## Owned by chat.gd and call_card.gd: setup() in _ready, start_playback() once
## the rest of the Chat page exists, poll(delta) every frame.

## Another microphone is wanted now: the user picked one, or the picked one is
## gone and the system default takes over.
signal mic_changed()

const Log := preload("res://scripts/log.gd")
const SettingsPanel := preload("res://scripts/ui/settings_panel.gd")

## How often to re-query Godot's output-device list (R-12): the speaker
## picker otherwise only reflects the devices present when the audio driver
## initialized, so a late-connected headset stays hidden.
const SPEAKER_POLL_S := 1.0

## "" on both = the system default microphone and speakers.
static var mic_choice: String = ""
static var speaker_choice: String = ""
## Last seen AudioServer output-device list: the speaker picker is refreshed
## once a second, but only rebuilt when this list actually changes, so an
## open dropdown never flickers.
var speaker_devs: PackedStringArray = PackedStringArray()

var _mic_picker: OptionButton
var _speaker_picker: OptionButton
var _warn: Label
var _clash := ""          # the two lines _warn can show
var _mic_warning := ""
var _speaker_poll_t := 0.0


func _init(mic_picker: OptionButton, speaker_picker: OptionButton,
		warn: Label) -> void:
	_mic_picker = mic_picker
	_speaker_picker = speaker_picker
	_warn = warn


func setup() -> void:
	_mic_picker.item_selected.connect(on_mic_selected)
	populate_mic_picker([])  # shows the system-default entry right away
	_speaker_picker.item_selected.connect(on_speaker_selected)
	speaker_devs = AudioServer.get_output_device_list()
	populate_output_picker(speaker_devs)


## Audio devices are never restored from settings.json (R-21): playback
## starts on the system default or on what the user picked on the Setup page
## in this run. Then one diagnostics line and the clash check.
func start_playback(gen: AudioStreamGenerator) -> void:
	apply_output_device(speaker_choice)
	log_audio_state(gen)
	update_clash_warning()


## Per-frame tick from the host's _process: re-query the speakers once every
## SPEAKER_POLL_S.
func poll(delta: float) -> void:
	_speaker_poll_t += delta
	if _speaker_poll_t >= SPEAKER_POLL_S:
		_speaker_poll_t = 0.0
		refresh_speaker_devices(AudioServer.get_output_device_list())


## Audio-path state at startup: one log line so a silent
## avatar can be triaged without running anything - wrong mix rate, muted
## master bus or an unexpected output device show up here immediately.
func log_audio_state(gen: AudioStreamGenerator) -> void:
	# The whole message is the format string: without the parentheses the %
	# operator binds to the last fragment only and the format fails.
	Log.log(("audio: device=\"%s\" mix_rate=%s output_latency=%.0f ms "
		+ "muted=%s master_volume_db=%.1f") % [
			AudioServer.get_output_device(),
			str(gen.mix_rate) if gen != null else "?",
			AudioServer.get_output_latency() * 1000.0,
			str(AudioServer.is_bus_mute(AudioServer.get_bus_index("Master"))),
			AudioServer.get_bus_volume_db(
				AudioServer.get_bus_index("Master"))])


## Bluetooth profile clash warning: a headset mic is
## Hands-Free (HFP) while the same earbuds' speakers are A2DP - opening
## the HFP mic makes Windows silence the A2DP output. The names differ
## ("Headset (X)" vs "Headphones (X)") but share the model in the last
## parentheses, so compare those. Shown as one line under the pickers.
func update_clash_warning() -> void:
	var mic := ""
	if _mic_picker.item_count > 0 and _mic_picker.selected >= 0:
		mic = String(_mic_picker.get_item_metadata(_mic_picker.selected))
	var spk := ""
	if _speaker_picker.item_count > 0 and _speaker_picker.selected >= 0:
		spk = String(_speaker_picker.get_item_metadata(_speaker_picker.selected))
	var model := shared_device_model(mic, spk)
	if model.is_empty():
		_clash = ""
		_show_warnings()
		return
	_clash = ("(!) mic and output share \"%s\": Windows may "
		+ "silence it while the mic is open - see Audio input/output "
		+ "tooltips") % model
	_show_warnings()
	_log("audio clash: mic \"%s\" and output \"%s\" share \"%s\""
		% [mic, spk, model])


## What the backend noticed while listening (the webcam gave no picture); "" once that is over.
func set_mic_warning(message: String) -> void:
	_mic_warning = "" if message.is_empty() else "(!) " + message
	_show_warnings()


func _show_warnings() -> void:
	_warn.text = "\n".join(PackedStringArray([_mic_warning, _clash])).strip_edges()
	_warn.visible = not _warn.text.is_empty()


## The model name both devices share (last-parenthesis text, case
## insensitive), or "" when the two devices are unrelated.
static func shared_device_model(mic: String, speaker: String) -> String:
	if mic.is_empty() or speaker.is_empty():
		return ""
	var a := model_of(mic)
	var b := model_of(speaker)
	return a if (not a.is_empty() and a.to_lower() == b.to_lower()) else ""


static func model_of(name: String) -> String:
	var open := name.rfind("(")
	var close := name.rfind(")")
	if open < 0 or close <= open:
		return ""
	return name.substr(open + 1, close - open - 1).strip_edges()


## Mic catalog from the backend (enumerated on the backend host, which is
## this machine), sent on connect and whenever a microphone comes or goes. Item 0 is always the system default. Audio devices are not
## persisted (R-21): every run starts on the default, and a pick lives only
## until the app restarts.
func on_mic_list(mics: Array) -> void:
	var before := mic_choice
	populate_mic_picker(mics)
	if mic_choice != before:
		mic_changed.emit()


func populate_mic_picker(mics: Array) -> void:
	_mic_picker.clear()
	_mic_picker.add_item("<system default microphone>")
	_mic_picker.set_item_metadata(0, "")
	var selected := 0
	for m in mics:
		var d: Dictionary = m
		var name := String(d.get("name", ""))
		var display := short_device_name(name) \
			+ (" (default)" if bool(d.get("default")) else "")
		_mic_picker.add_item(display)
		var i := _mic_picker.item_count - 1
		_mic_picker.set_item_metadata(i, name)  # full name: what the backend matches
		_mic_picker.set_item_tooltip(i, name)
		if mic_choice == name:
			selected = i
	if selected == 0 and not mic_choice.is_empty() and not mics.is_empty():
		# Chosen this run but now gone (unplugged, or a reconnect that
		# re-enumerated): fall back to the default and say so. Only once a
		# REAL list arrived - the startup call passes [] before the backend
		# has answered "mics".
		_log("microphone \"%s\" not present; using system default"
			% mic_choice)
		mic_choice = ""
	_mic_picker.selected = selected
	update_clash_warning()


## Collapse Windows driver-path device names (typical for Bluetooth HFP
## microphones) into something readable:
## "Headset (@System32\drivers\bthhfenum.sys,#2;%1 Hands-Free%0\r\n;(EarFun Air Pro 4))"
## -> "Headset (EarFun Air Pro 4)". Names without the driver blob pass through.
static func short_device_name(name: String) -> String:
	if not (name.contains("@System32") or name.contains("\\drivers\\")):
		return name
	var head := name.split("(", true, 1)[0].strip_edges()  # e.g. "Headset"
	var open := name.rfind("(")
	var close := name.rfind(")")
	if open < 0 or close <= open:
		return head
	var model := name.substr(open + 1, close - open - 1).rstrip(")").strip_edges()
	if model.is_empty() or model.contains("@System32") or model.contains("\\drivers\\"):
		return head
	return "%s (%s)" % [head, model]


func on_mic_selected(index: int) -> void:
	if index < 0 or index >= _mic_picker.item_count:
		return
	var name := String(_mic_picker.get_item_metadata(index))
	if name == mic_choice:
		return
	mic_choice = name
	_log("microphone -> %s (this run only)"
		% (name if not name.is_empty() else "system default"))
	update_clash_warning()
	mic_changed.emit()


## Output device: the game engine owns playback, so the speaker list comes
## from AudioServer directly (its ids are human-readable on Windows and
## include a literal "Default"). Not persisted (R-21): playback always
## starts on the system default, a pick lives only for this run.
func populate_output_picker(devs: PackedStringArray) -> void:
	_speaker_picker.clear()
	if devs.is_empty():
		# Dummy audio driver (headless): nothing to enumerate.
		_speaker_picker.add_item("<system default speakers>")
		_speaker_picker.set_item_metadata(0, "")
		_speaker_picker.selected = 0
		return
	var selected := 0
	for id in devs:
		_speaker_picker.add_item(
			"<system default speakers>" if id == "Default" else String(id))
		var i := _speaker_picker.item_count - 1
		_speaker_picker.set_item_metadata(i, "" if id == "Default" else id)
		if speaker_choice == id:
			selected = i
	if selected == 0 and not speaker_choice.is_empty():
		# Chosen earlier in this run but not present right now (headset
		# unplugged): playback stays on the system default. The choice itself
		# is kept, unlike the microphone's, because an output device only ever
		# takes effect when the user picks it - so it can survive the unplug
		# and be reselected when the device comes back.
		_log("speakers \"%s\" not present; using system default"
			% speaker_choice)
	_speaker_picker.selected = selected
	update_clash_warning()


## Periodic speaker refresh (R-12, user request): Godot only enumerates the
## output devices present when its audio driver initialized, so a headset
## connected after launch stays hidden until we re-query. Refresh once a
## second, but only rebuild the picker when the list actually changed (so an
## open dropdown does not flicker). A device picked earlier in this run is
## reselected in the picker once it is detected again, but is deliberately
## NOT auto-applied to the audio stream: opening a specific render endpoint
## (e.g. a Bluetooth headset's WASAPI endpoint) can produce silence, so only
## an explicit user choice changes the live output device.
func refresh_speaker_devices(devs: PackedStringArray) -> void:
	var prev := speaker_devs
	if devs == prev:
		return
	speaker_devs = devs
	populate_output_picker(devs)
	if not speaker_choice.is_empty() and devs.has(speaker_choice) \
			and not prev.has(speaker_choice):
		_log("speakers \"%s\" detected again; selection restored"
			% speaker_choice)


func on_speaker_selected(index: int) -> void:
	if index < 0 or index >= _speaker_picker.item_count:
		return
	var id := String(_speaker_picker.get_item_metadata(index))
	if id == speaker_choice:
		return
	speaker_choice = id
	_log("speakers -> %s (this run only)"
		% (id if not id.is_empty() else "system default"))
	apply_output_device(id)
	update_clash_warning()


func apply_output_device(id: String) -> void:
	var devs := AudioServer.get_output_device_list()
	if devs.is_empty():
		Log.log("audio: no output devices to select (dummy driver?)")
		return
	var want := id if not id.is_empty() else "Default"
	if not devs.has(want):
		Log.log("audio: output device \"%s\" unavailable; using Default" % want)
		want = "Default"
	AudioServer.set_output_device(want)
	Log.log("audio: output device -> %s" % want)


static func _log(text: String) -> void:
	SettingsPanel.log_settings(text)
