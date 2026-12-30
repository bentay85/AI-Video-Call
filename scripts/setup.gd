extends Control
## The Setup page, the first of the app's two pages (R-23, R-24). Three steps:
## get every dependency and model onto this PC, load the models (by itself, as
## soon as nothing required is missing), start the call with the devices and
## the avatar as chosen here (ui/call_card.gd, R-28; ui/avatar_card.gd, R-16).
##
## Lights: red = not here, yellow = here but not the tested version, green =
## ready. Each row (ui/requirement_row.gd) has its license and its own
## Download / Update button, and shows under the mouse where its files come
## from and where they go.
##
## The services run under a Supervisor that lives beside the pages, so that the
## models stay loaded when Start Video Call opens the Chat page. The backend
## starts with this page, still without its models: the camera and the
## microphones are there at once. Loading starts the language model and has the
## backend load its own.

const Log := preload("res://scripts/log.gd")
const Requirements := preload("res://scripts/setup/requirements.gd")
const Unpacker := preload("res://scripts/setup/unpacker.gd")
const Newest := preload("res://scripts/setup/newest.gd")
const Installer := preload("res://scripts/setup/installer.gd")
const Supervisor := preload("res://scripts/process_supervisor.gd")
const AppTheme := preload("res://scripts/ui/app_theme.gd")
const Row := preload("res://scripts/ui/requirement_row.gd")
const AppWindow := preload("res://scripts/ui/app_window.gd")
const SettingsWindow := preload("res://scripts/ui/settings_window.gd")
const SettingsPanel := preload("res://scripts/ui/settings_panel.gd")

const CHAT_SCENE := "res://scenes/chat.tscn"
const MAX_WIDTH := 1160   # of the content; more is only margin
## Two columns need this much; in a narrower window they are stacked.
const COLUMNS_FROM := 1060
const Credits := preload("res://scripts/ui/credits.gd")
const MIN_MARGIN := 24
const GREEN := Color(0.20, 0.78, 0.28)
const YELLOW := Color(0.95, 0.80, 0.15)
const RED := Color(0.90, 0.25, 0.22)
const DIM := AppTheme.DIM
const START := "Start Video Call"
const CHECK_S := 90.0   # for trying out a new version
const TRY_AGAIN := "Try again"
const SECTIONS := {"dependencies": "Dependencies", "models": "Models"}
## What each service loads, as the user knows it.
const PYTHON := "python"   # the item the backend runs on
const SERVICE_NAMES := {"llama-server": "language model",
	"backend": "voice and speech-to-text"}

## Where a model runs, as its row says it (R-24).
const ON_GPU := "Graphics card"
const ON_CPU := "Processor"
const PARTLY := "Partly processor"
const IN_RAM := "Memory (RAM)"
const NOT_LOADED := "Not loaded"
## The one part of a model that belongs in memory: [text, reason].
const FIXED_PLACES := {
	"engram": [IN_RAM, "By design: it is too big for the graphics card"]}
## Less than this is only what a program needs to talk to the driver.
const HARDLY_ANY := 1 << 30

## Vars so that tests can point the page at a scratch folder, a manifest and
## a stand-in for the services.
var root := ""
var manifest := ""
var services: Node

var _not_unpacked := ""   # why the exe's files are not beside it (R-17)
var _items := {}      # id -> manifest item
var _rows := {}       # id -> its Row
var _counts := {}     # section -> Label "5 of 6 ready"
var _errors := {}     # id -> why the last download failed
var _batch := {}      # id -> bytes, everything in the running download
var _batch_done := {} # id -> bytes got so far
var _complete := false
var _loading := false
var _loaded := false
var _up := {}         # service -> true/false once its models are in or failed
var _why := {}        # service -> why they are not
var _asked := false   # the models were asked for
var _failed := false  # they did not load: only Try again does it again
var _places := {}     # id -> [color, text, reason], once everything is loaded
var _misplaced := {}  # id -> what to say about it in the footer
var _qwen_needs := 0  # bytes, see qwen_needs()
var _starting := false
var _checking := 0    # > 0: a new version is being tried out (R-38)
var _checks := 0
var _fell_back := ""  # what did not work, so the tested one is used
var _credits := Credits.new()
var _settings_window: SettingsWindow
var _legend := HBoxContainer.new()
var _beside_legend := Control.new()   # keeps both columns' cards level

@onready var _columns: BoxContainer = $Margin/Page/Scroll/Columns
@onready var _list: VBoxContainer = $Margin/Page/Scroll/Columns/List
@onready var _side: VBoxContainer = $Margin/Page/Scroll/Columns/Side
@onready var _summary: Label = $Margin/Page/Footer/Lines/Summary
@onready var _total_bar: ProgressBar = $Margin/Page/Footer/Lines/TotalBar
@onready var _download_btn: Button = $Margin/Page/Footer/Lines/Buttons/DownloadButton
@onready var _start_btn: Button = $Margin/Page/Footer/Lines/Buttons/StartButton
@onready var _settings_btn: Button = $Margin/Page/Header/SettingsButton
@onready var _installer: Installer = $Installer
@onready var _call: Node = $Margin/Page/Scroll/Columns/Side/Call
@onready var _avatar: Node = $Margin/Page/Scroll/Columns/Side/Avatar


func _enter_tree() -> void:
	Log.start(SettingsStore.logs_enabled(
		SettingsPanel.resolve_path(SettingsPanel.SETTINGS_FILE)))


func _ready() -> void:
	AppWindow.setup(get_window())
	theme = AppTheme.build()
	_add_legend()
	resized.connect(_fit_width)
	_fit_width()
	if root.is_empty():
		root = Supervisor.repo_root()
		if not OS.has_feature("editor"):
			_not_unpacked = Unpacker.unpack("res://", root)
	if manifest.is_empty():
		manifest = root + Requirements.MANIFEST
	_installer.root = root
	_installer.progress.connect(_on_progress)
	_installer.item_started.connect(func(id: String) -> void:
		if services != null and (id == PYTHON
				or id == Newest.PYTHON and _uses("python")):
			services.stop("backend")   # Windows locks the files of what runs
		check())
	_installer.item_done.connect(_on_item_done)
	_installer.finished.connect(_on_finished)
	_download_btn.pressed.connect(_on_download_all)
	_call.share_with(_avatar)
	_settings_window = SettingsWindow.new(_call.settings())
	add_child(_settings_window)
	_settings_window.closed.connect(_show_settings.bind(false))
	_call.tools_received.connect(_settings_window.servers.show_states)
	_call.models_checked.connect(_on_checked)
	_settings_window.advanced.wanted.connect(_get_newest)
	_settings_window.advanced.use_root(root)
	_settings_window.visibility_changed.connect(_on_settings_shown)
	_settings_btn.pressed.connect(func() -> void:
		_show_settings(not _settings_window.visible))
	_call.models_state_changed.connect(_on_models_state)
	_call.places_received.connect(_on_places)
	_start_btn.pressed.connect(_on_start)
	var items := Requirements.load_items(manifest)
	for section in SECTIONS:
		_add_section(section, items)
	_list.add_child(_credits)
	_qwen_needs = qwen_needs(_items)
	check()
	Log.log("Setup: %d requirements in %s, complete=%s" % [_items.size(), root,
		_complete])


func _exit_tree() -> void:
	if not _starting:
		Log.close_log()


## Back from a website or the Explorer: what changed on the disk meanwhile
## shows by itself.
func _notification(what: int) -> void:
	if what == NOTIFICATION_APPLICATION_FOCUS_IN and is_node_ready() \
			and not (_items.is_empty() or _installer.busy or _loading
				or _starting):
		if _rows.values().any(
				func(row: Row) -> bool: return row.button.visible):
			Requirements.forget()   # asking the driver takes a moment
		check()


func _show_settings(on: bool) -> void:
	_settings_window.visible = on
	_place_settings()
	Log.log("Setup: settings %s" % ("opened" if on else "closed"))


## In the middle of the page, below the button that opens and closes it.
func _place_settings() -> void:
	if _settings_window == null:
		return
	var top := _settings_btn.get_global_rect().end.y
	_settings_window.place(Rect2(0, top, size.x, size.y - top))


# ---------------------------------------------------------------- step 1: files

## Look at the disk again and set every light, note and button.
func check() -> void:
	var red := 0
	var yellow := 0
	var by_hand := 0
	var ready := {}
	var all := {}
	for id in _items:
		var item: Dictionary = _items[id]
		var problem := Requirements.problem(item, root)
		var row: Row = _rows[id]
		var section := String(item["section"])
		all[section] = int(all.get(section, 0)) + 1
		if problem == "":
			_errors.erase(id)
			ready[section] = int(ready.get(section, 0)) + 1
			row.set_state(GREEN, "Ready", "")
			if _loaded and _places.has(id):
				row.set_place.callv(_places[id])
		elif problem == Requirements.OUTDATED:
			yellow += 1
			row.set_state(YELLOW, "Not the latest", problem)
		elif bool(item.get("optional", false)):
			row.set_state(RED, "Missing (optional)", problem)
		elif problem == Requirements.MOVED:
			red += 1
			row.set_state(RED, "Folder was moved", problem)
		else:
			red += 1
			by_hand += int(Requirements.is_manual(item))
			row.set_state(RED, "Not installed" if Requirements.is_manual(item)
				else "Not downloaded", problem)
		_set_button(item, problem)
		if not _installer.has(id):
			row.bar.visible = false
			row.note.text = String(_errors.get(id, ""))
			row.note.visible = _errors.has(id)
	var to_do := _rows.values().any(
		func(row: Row) -> bool: return row.button.visible)
	for id in _rows:
		_rows[id].slot.visible = to_do
	_credits.show_button_column(to_do)
	for section in _counts:
		_counts[section].text = "%d of %d ready" % [ready.get(section, 0),
			all.get(section, 0)]
	_complete = red == 0 and not _items.is_empty() and _not_unpacked == ""
	_refresh_footer(red, yellow, by_hand)
	_go_on.call_deferred()   # not while the tree is being built


func _refresh_footer(red: int, yellow: int, by_hand: int) -> void:
	var busy := _installer.busy
	var bytes := 0
	for id in _fetchable():
		bytes += Requirements.download_size(_items[id])
	if busy:
		_download_btn.text = "Stop download"
	elif bytes > 0:
		_download_btn.text = "Download all (%s)" % Requirements.size_text(bytes)
	else:
		_download_btn.text = "Nothing to download"
	_download_btn.disabled = not busy and bytes == 0
	_total_bar.visible = busy or _loading
	if not _starting:
		_start_btn.text = TRY_AGAIN if _can_retry() else START
		_light_button(_start_btn, _loaded or _can_retry())
	if busy or _loading or _loaded or _failed:
		return   # these write their own summary
	if _not_unpacked != "":
		_say(_not_unpacked, RED)
	elif _items.is_empty():
		_say("The list of requirements cannot be read: %s" % manifest, RED)
	elif not _errors.is_empty():
		_say("Not everything was downloaded, see the messages above.", RED)
	elif by_hand > 0:
		_say("Install what is red from its website, then come back here.", RED)
	elif red > 0:
		_say("%d still to download." % red, RED)
	elif yellow > 0:
		_say("Everything is here, %d not the latest." % yellow, YELLOW)
	else:
		_say("Everything is here.", GREEN)


## Ids that a download would improve: the red and yellow ones we can fetch.
func _fetchable() -> Array:
	return _items.keys().filter(func(id: String) -> bool:
		return not Requirements.is_manual(_items[id]) \
			and Requirements.problem(_items[id], root) != "")


func _set_button(item: Dictionary, problem: String) -> void:
	var id := String(item["id"])
	var button: Button = _rows[id]["button"]
	button.visible = problem != ""
	button.disabled = _installer.has(id)
	if _installer.has(id):
		button.text = "Working" if id == _installer.current else "Waiting"
	elif Requirements.is_manual(item):
		button.text = "Website"
	else:
		button.text = "Update" if problem == Requirements.OUTDATED \
			else "Download"


func _on_row_button(id: String) -> void:
	if Requirements.is_manual(_items[id]):
		for url in Requirements.urls(_items[id]):
			OS.shell_open(url)
		return
	_download([id])


func _on_download_all() -> void:
	if _installer.busy:
		_download_btn.disabled = true
		_installer.stop()
	else:
		_download(_fetchable())


func _download(ids: Array) -> void:
	var todo: Array[Dictionary] = []
	if not _installer.busy:
		_batch.clear()
		_batch_done.clear()
	for id in ids:
		# what an item needs to be installed comes first (uv for Python)
		for dep in [_items[id].get("after", ""), id]:
			if _items.has(dep) and not _installer.has(dep) \
					and not todo.has(_items[dep]) \
					and Requirements.problem(_items[dep], root) != "":
				todo.append(_items[dep])
				_errors.erase(dep)
				_batch[dep] = Requirements.download_size(_items[dep])
				_batch_done.erase(dep)
	if not todo.is_empty() and _asked:
		_unload()
	_installer.add(todo)
	check()


func _on_progress(id: String, phase: String, done: int, total: int,
		rate: float) -> void:
	if not _rows.has(id):
		var state := "%s: %s" % [Newest.NAMES[id], phase]
		if total > 0:
			state += " %d%%" % int(100.0 * done / total) \
				+ _speed_text(rate, total - done)
			_total_bar.value = 100.0 * done / total
		_total_bar.indeterminate = total == 0
		_say(state, DIM)
		_settings_window.advanced.set_busy(true, state)
		return
	var row: Row = _rows[id]
	var bar := row.bar
	bar.visible = true
	bar.indeterminate = total == 0
	bar.value = 100.0 * done / total if total > 0 else 0.0
	var text := phase
	if total > 0:
		text += " %d%%, %s of %s" % [int(100.0 * done / total),
			Requirements.size_text(done), Requirements.size_text(total)]
	row["note"].visible = true
	row["note"].text = text + _speed_text(rate, total - done)
	if phase == "downloading":
		_batch_done[id] = done
	var got := 0
	var all := 0
	for key in _batch:
		all += int(_batch[key])
		got += int(_batch_done.get(key, 0))
	_total_bar.indeterminate = false
	_total_bar.value = 100.0 * got / maxi(all, 1)
	_say("Total: %d%%, %s of %s" % [int(_total_bar.value),
		Requirements.size_text(got), Requirements.size_text(all)]
		+ _speed_text(rate, all - got), DIM)


static func _speed_text(rate: float, left: int) -> String:
	if rate <= 0.0:
		return ""
	return ", %.1f MB/s, %s" % [rate / 1e6, Requirements.time_text(left / rate)]


func _on_item_done(id: String, error: String) -> void:
	if not _rows.has(id):
		if error == "":
			_fell_back = ""
			_call.settings().set_value("advanced",
				_settings_window.advanced.KEYS[id], true)
		_settings_window.advanced.set_busy(false, "%s: %s" % [Newest.NAMES[id],
			"%s is here" % Newest.build(id, root) if error == "" else error])
		_settings_window.advanced.refresh()
		check()
		return
	_batch_done[id] = _batch[id]
	if error != "" and error != Installer.STOPPED:
		_errors[id] = "Failed: " + error
	elif error == Installer.STOPPED:
		_errors[id] = "Stopped. The next download goes on from here."
	check()


func _on_finished() -> void:
	_batch.clear()
	_batch_done.clear()
	_failed = false   # what was missing may be here now
	check()
	_use_engines()


# --------------------------------------------------------------- step 2: models

## What can be done without the user: the backend for the camera and the
## microphones, and the models as soon as nothing required is missing (R-24).
func _go_on() -> void:
	if _loading:
		return   # both are on their way
	_start_backend()
	if _complete and not (_installer.busy or _loaded or _failed or _starting) \
			and OS.get_environment("TALKAVATAR_NO_SPAWN") != "1":
		_load()


## The camera and the microphones are the backend's: it runs as soon as its
## Python packages are here, before any model is.
func _start_backend() -> void:
	if _starting or not _items.has(PYTHON) or _installer.has(PYTHON) \
			or OS.get_environment("TALKAVATAR_NO_SPAWN") == "1":
		return
	if Requirements.problem(_items[PYTHON], root) in [
			Requirements.MISSING, Requirements.MOVED]:
		_call.set_problem("Download the Python packages first")
		return
	_get_services()
	if _installer.has(Newest.PYTHON) and _uses("python"):
		return
	if not _loaded:
		_apply_engines()
	if services.states.get("backend") == false:
		return   # it does not work: only when the user tries again
	services.start_llama = false
	services.start()   # does nothing for one that runs
	if services.states.get("backend", false):   # since the last call
		_call.set_problem("")
		_call.link_up()


func _get_services() -> void:
	if services == null:   # still there after a call
		services = get_tree().root.get_node_or_null(Supervisor.SHARED)
		if services != null:
			# Last children leave first: the services must stop before this
			# page closes the log.
			get_tree().root.move_child.call_deferred(services, -1)
	if services == null:
		services = Supervisor.new()
		services.name = Supervisor.SHARED
		services.autostart = false
		services.start_llama = false
		services.backend_waits = true
		get_tree().root.add_child(services)
	if not services.service_ready.is_connected(_on_service_ready):
		services.service_ready.connect(_on_service_ready)
		services.service_detail.connect(func(_n: String, _t: String) -> void:
			_show_loading())


func _load() -> void:
	Log.log("Setup: loading the models")
	_loading = true
	_asked = true
	_up.clear()
	_forget_places()
	_get_services()
	_apply_engines()
	if services.states.get("llama-server", false):
		_up["llama-server"] = true   # up since the last try
	services.start_llama = true
	services.start()
	_call.load_models()
	check()
	_show_loading()


func _context_length() -> int:
	return _call.settings().settings["context"]["length"]


## Another context length (R-39), version or model (R-38) needs what it is about
## loaded again: once the settings are closed, not at every choice in them.
func _on_settings_shown() -> void:
	if _settings_window.visible:
		_settings_window.advanced.refresh()
	else:
		_use_engines()


func _use_engines() -> void:
	if services == null or _starting or _installer.busy \
			or not (_loaded or _loading or _failed) \
			or services.context_length == _context_length() \
			and services.engines == _engines():
		return
	_loaded = false
	_failed = false
	_load()


func _engines() -> Dictionary:
	return Newest.choice(_call.settings().settings["advanced"], root)


## Is something else than the tested one in use, or about to be?
func _uses(what: String) -> bool:
	return services != null and services.engines.get(what, "") != ""


## Tell the services what to run; what runs with something else is stopped.
func _apply_engines() -> void:
	var use := _engines()
	var had: Dictionary = services.engines
	var differs := func(key: String) -> bool:
		return use[key] != had.get(key, "")
	if services.context_length != _context_length() or differs.call("llama") \
			or differs.call("model") or differs.call("mmproj"):
		Log.log("Setup: the language model gets %d tokens, llama.cpp \"%s\", "
			% [_context_length(), use["llama"]] + "model \"%s\"" % use["model"])
		services.stop("llama-server")
	if differs.call("python"):
		Log.log("Setup: Python packages \"%s\"" % use["python"])
		services.stop("backend")
	services.context_length = _context_length()
	services.engines = use
	_checking = 0
	_qwen_needs = qwen_needs(_items)
	for model in Newest.models(root) if use["model"] != "" else []:
		if model["path"] == use["model"]:
			_qwen_needs = int(model["mib"] * 0.85) << 20


func _get_newest(id: String) -> void:
	if _installer.busy:
		return
	Log.log("Setup: getting the newest %s" % Newest.NAMES[id])
	if _asked and _uses(_settings_window.advanced.KEYS[id]):
		_unload()   # its files are replaced
	_settings_window.advanced.set_busy(true)
	_installer.add([Newest.item(id)] as Array[Dictionary])
	check()


## A choice that has not passed the check yet?
func _is_new() -> bool:
	return services.engines.values().any(
			func(v: String) -> bool: return v != "") \
		and _call.settings().settings["advanced"]["works"] \
			!= JSON.stringify(services.engines)


## That it starts does not mean that it works: the backend has it speak,
## listen, look and answer.
func _start_check() -> void:
	_checks += 1
	_checking = _checks
	Log.log("Setup: trying out %s" % services.engines)
	_say("Trying out what is new...", YELLOW)
	_total_bar.indeterminate = true
	_call.check_models(Supervisor.LLAMA_PORT)
	var mine := _checking
	get_tree().create_timer(CHECK_S).timeout.connect(func() -> void:
		if _checking == mine:
			_on_checked("", "it does not answer"))


func _on_checked(speech: String, llm: String) -> void:
	if _checking == 0:
		return
	_checking = 0
	Log.log("Setup: tried out: speech \"%s\", language model \"%s\"" % [speech,
		llm])
	if speech == "" and llm == "":
		_call.settings().set_value("advanced", "works",
			JSON.stringify(services.engines))
	if speech != "":
		_up["backend"] = false
		_why["backend"] = speech
	if llm != "":
		_up["llama-server"] = false
		_why["llama-server"] = llm
	_end_loading()


## Back to the tested version of what failed, if it was something newer; of
## several, those that never worked. False: there is nothing to go back to.
func _fall_back() -> bool:
	var used := []
	for service: String in {"llama-server": ["llama", "model"],
			"backend": ["python"]}:
		if _up.get(service) == false:
			used += {"llama-server": ["llama", "model"],
				"backend": ["python"]}[service].filter(_uses)
	if used.is_empty():
		return false
	var settings := _call.settings() as SettingsPanel
	var stored: String = settings.settings["advanced"]["works"]
	var parsed: Variant = JSON.parse_string(stored) if stored != "" else null
	var worked: Dictionary = parsed if parsed is Dictionary else {}
	var fresh := used.filter(func(what: String) -> bool:
		return services.engines[what] != worked.get(what, ""))
	var names := PackedStringArray()
	for what: String in fresh if not fresh.is_empty() else used:
		names.append({"llama": "llama.cpp %s", "python": "Python packages of %s",
			"model": "%s"}[what] % String(services.engines[what]).get_file())
		settings.set_value("advanced", what, "" if what == "model" else false)
	var why := PackedStringArray()
	for service in _up:
		if not _up[service]:
			why.append(_why[service])
	_fell_back = "%s did not work (%s), so the tested version is used" % [
		" and ".join(names), "; ".join(why)]
	push_warning("Setup: " + _fell_back)
	_settings_window.advanced.note.text = _fell_back
	if _up.get("backend") == false:
		services.stop("backend")   # it may run, but wrongly
	_loading = false
	_loaded = false
	_load()
	return true


## An update replaces files that are in use: stop, and load again once it is
## done (_on_finished).
func _unload() -> void:
	Log.log("Setup: stopping the services for an update")
	_loading = false
	_loaded = false
	_asked = false
	_forget_places()
	_call.drop_models()
	for n in SERVICE_NAMES:
		services.stop(n)


## llama-server is ready with its model in; the backend can only be asked for
## its models now.
func _on_service_ready(service: String, ok: bool) -> void:
	Log.log("Setup: %s %s" % [service, "is up" if ok else "failed"])
	var why := String(services.details.get(service, Log.hint()))
	if service == "backend":
		_call.set_problem("" if ok else "The camera cannot be used: %s" % why)
		if ok:
			_call.link_up()
			return
		if not _asked:
			check()   # offers to try again
	_settle(service, ok, why)


func _on_models_state(state: String, message: String) -> void:
	if state == "loading":
		return
	_settle("backend", state == "ready", message)
	if state == "failed":
		# A fresh one, without the files of the models that did load
		services.stop("backend")
		_start_backend()


func _settle(service: String, ok: bool, why: String) -> void:
	if _starting or not _asked:
		return
	_up[service] = ok
	_why[service] = why
	# wait for the other one before saying that loading is over
	if _up.size() < SERVICE_NAMES.size():
		_show_loading()
		return
	if not _up.values().has(false):
		if _checking > 0:
			return
		if _loading and _is_new():
			_start_check()
			return
	_checking = 0
	_end_loading()


func _end_loading() -> void:
	if _loading and _up.values().has(false) and _fall_back():
		return
	_loading = false
	_loaded = not _up.values().has(false)
	_failed = not _loaded
	_forget_places()
	check()
	if _loaded:
		_say_loaded()
		_call.ask_places(Supervisor.LLAMA_PORT)
		if not _is_typing():
			_start_btn.grab_focus()
		return
	var failed := PackedStringArray()
	for n in SERVICE_NAMES:
		if not _up[n]:
			failed.append("%s (%s)" % [SERVICE_NAMES[n], _why[n]])
	_say("Could not load: %s." % ", ".join(failed), RED)


func _say_loaded() -> void:
	if _fell_back != "":
		_say("Loaded%s. %s." % [_vram_text(), _fell_back], YELLOW)
	elif _misplaced.is_empty():
		_say("Everything is loaded%s. Start the call." % _vram_text(), GREEN)
	else:
		_say("Loaded%s, but %s. You can still start the call." % [
			_vram_text(), "; ".join(_misplaced.values())], YELLOW)


func _forget_places() -> void:
	_places.clear()
	_misplaced.clear()


## The backend found out where the models run: after loading, and again when
## Cohere was moved in the settings (then without "llm_bytes").
func _on_places(found: Dictionary) -> void:
	if not _loaded or _starting:
		return
	for id in FIXED_PLACES:
		_places[id] = [GREEN] + FIXED_PLACES[id]
	_place_speech("kokoro", "Kokoro", "replies are spoken later",
		found.get("kokoro", {}))
	_place_speech("stt", "Cohere", "answers to speech come later",
		found.get("stt", {}))
	_place_speech("vad", "Silero", "the processor has a little more to do",
		found.get("vad", {}))
	if found.has("llm_bytes"):
		_place_qwen(int(found["llm_bytes"]))
	Log.log("Setup: where the models run: %s, not as intended: %s" % [
		_places.keys().map(func(id: String) -> String:
			return "%s=%s" % [id, _places[id][1]]), _misplaced.keys()])
	check()
	_say_loaded()


func _place_speech(id: String, model: String, effect: String,
		found: Dictionary) -> void:
	_misplaced.erase(id)
	match String(found.get("device", "")):
		"gpu":
			_places[id] = [GREEN, ON_GPU, ""]
		"cpu" when found.get("fell_back", false):
			_places[id] = [YELLOW, ON_CPU, "The graphics card could not be "
				+ "used, so %s. " % effect
				+ Log.hint() + ". Restart the app to try again"]
			_misplaced[id] = "%s runs on the processor, so %s" % [model, effect]
		"cpu":
			_places[id] = [DIM, ON_CPU, "As chosen"]
		"none":
			_places[id] = [RED, NOT_LOADED, "It could not be loaded, so the "
				+ "microphone cannot be used. " + Log.hint()
				+ ". Restart the app to try again"]
			_misplaced[id] = "%s did not load, so the microphone cannot be used" \
				% model
		_:
			_places.erase(id)


## Less graphics memory than this means that a part of Qwen4 is not on the
## card. Complete it holds about 10.1 GB: the weights less a part that is never
## used, the picture encoder and the working memory. The limit is between that
## and the same without the encoder. 0 = Qwen4 is not on the list.
static func qwen_needs(items: Dictionary) -> int:
	if not (items.has("qwen") and items.has("mmproj")):
		return 0
	return Requirements.download_size(items["qwen"]) \
		+ Requirements.download_size(items["mmproj"]) / 2


## llama-server does not tell where it put Qwen4; the graphics memory it holds
## does.
func _place_qwen(held: int) -> void:
	if _qwen_needs == 0:
		return
	var place := [GREEN, ON_GPU, ""]
	_misplaced.erase("qwen")
	if held < 0:
		place = []   # not known: the rows go on saying "Ready"
	elif held < _qwen_needs:
		var none := held < HARDLY_ANY
		place = [YELLOW, ON_CPU if none else PARTLY,
			"llama-server holds %.1f GB of graphics memory, at least %.1f GB "
			% [held / 1073741824.0, _qwen_needs / 1073741824.0]
			+ "are expected, so replies come later. Close other programs that "
			+ "use the graphics card and restart the app"]
		_misplaced["qwen"] = "Qwen4 runs %son the processor, so replies come " \
			% ("" if none else "partly ") + "later"
	for id in ["qwen", "mmproj"]:
		if place.is_empty():
			_places.erase(id)
		else:
			_places[id] = place


## Enter or Space in a text field must not start the call.
func _is_typing() -> bool:
	var focus := get_viewport().gui_get_focus_owner()
	return focus is LineEdit or focus is TextEdit


## Something failed that is not repeated by itself: the models, or the backend
## before anything is loaded.
func _can_retry() -> bool:
	return not (_installer.busy or _loading or _loaded) and (_failed
		or (services != null and services.states.get("backend") == false))


func _retry() -> void:
	Log.log("Setup: trying again")
	_errors.clear()
	_failed = false
	Requirements.forget()
	if services != null and services.states.get("backend") == false:
		services.states.erase("backend")
	check()


func _show_loading() -> void:
	if not _loading:
		return
	var parts := PackedStringArray()
	var done := 0
	for n in SERVICE_NAMES:
		var state := "loading"
		if _up.has(n):
			state = "ready" if _up[n] else "failed"
			done += int(_up[n])
		parts.append("%s: %s" % [SERVICE_NAMES[n], state])
	_total_bar.indeterminate = done == 0
	_total_bar.value = 100.0 * done / SERVICE_NAMES.size()
	_say("Loading into graphics memory. %s" % ", ".join(parts), YELLOW)


## ", 12.8 of 16.0 GB graphics memory in use", as the driver reports it.
func _vram_text() -> String:
	var mib := Requirements.nvidia_smi("memory.used,memory.total")
	if mib.size() != 2:
		return ""
	var text := ", %.1f of %.1f GB graphics memory in use" % [
		int(mib[0]) / 1024.0, int(mib[1]) / 1024.0]
	Log.log("Setup: models loaded%s" % text)
	return text


# ---------------------------------------------------------------- step 3: start

func _on_start() -> void:
	if _can_retry():
		_retry()
		return
	Log.log("Setup: opening the Chat page")
	_starting = true   # chat.gd goes on with this run's log
	_start_btn.disabled = true
	_start_btn.text = "Opening..."
	_call.leave()
	# two frames, so that the text is on screen while the avatar loads
	await get_tree().process_frame
	await get_tree().process_frame
	get_tree().change_scene_to_file(CHAT_SCENE)


# ------------------------------------------------------------------------ parts

## One card per section: its name, how much of it is ready, its rows.
func _add_section(id: String, items: Array[Dictionary]) -> void:
	var card := PanelContainer.new()
	card.theme_type_variation = "Card"
	card.mouse_filter = MOUSE_FILTER_PASS
	var lines := VBoxContainer.new()
	lines.add_theme_constant_override("separation", 2)
	var head := HBoxContainer.new()
	var title := Label.new()
	title.text = SECTIONS[id]
	title.theme_type_variation = "Heading"
	title.add_theme_font_size_override("font_size", 15)
	title.size_flags_horizontal = SIZE_EXPAND_FILL
	var count := Label.new()
	count.theme_type_variation = "Dim"
	_counts[id] = count
	head.add_child(title)
	head.add_child(count)
	lines.add_child(head)
	for item in items:
		if item["section"] != id:
			continue
		var target := Requirements.target(item)
		var row := Row.new(item, _disk_path(target) if target != "" else "")
		row.pressed.connect(_on_row_button.bind(String(item["id"])))
		_items[item["id"]] = item
		_rows[item["id"]] = row
		lines.add_child(row)
	card.add_child(lines)
	_list.add_child(card)


## What the colors mean, above the dependencies on the right.
func _add_legend() -> void:
	_legend.name = "Legend"
	_legend.alignment = BoxContainer.ALIGNMENT_END
	_legend.add_theme_constant_override("separation", 8)
	for entry in [[RED, "Not downloaded"], [YELLOW, "Not the latest"],
			[GREEN, "Ready"]]:
		var dot := Panel.new()
		dot.custom_minimum_size = Vector2(10, 10)
		dot.size_flags_vertical = SIZE_SHRINK_CENTER
		dot.add_theme_stylebox_override("panel", AppTheme.box(entry[0], 5))
		var label := Label.new()
		label.text = entry[1]
		label.theme_type_variation = "Dim"
		_legend.add_child(dot)
		_legend.add_child(label)
	_list.add_child(_legend)
	_list.move_child(_legend, 0)
	_side.add_child(_beside_legend)
	_side.move_child(_beside_legend, 0)
	_legend.minimum_size_changed.connect(_level_columns)
	_level_columns()


func _level_columns() -> void:
	_beside_legend.custom_minimum_size.y = _legend.get_combined_minimum_size().y


## What is on this PC on the left, the user and the avatar on the right. A wide
## window gets wider margins, not rows too long to read across. In a narrow one
## the user's column comes first: the other is only read when something is
## missing, which the footer says as well.
func _fit_width() -> void:
	var side := maxi(MIN_MARGIN, int(size.x - MAX_WIDTH) / 2)
	$Margin.add_theme_constant_override("margin_left", side)
	$Margin.add_theme_constant_override("margin_right", side)
	var wide := size.x - 2 * MIN_MARGIN >= COLUMNS_FROM
	_columns.vertical = not wide
	_columns.move_child(_side, 1 if wide else 0)
	_beside_legend.visible = wide
	_call.set_column(wide)
	_place_settings.call_deferred()   # once the header has its new width


func _disk_path(relative: String) -> String:
	return (root + relative).trim_suffix("/").replace("/", "\\")


## Gray and off, or the page's one bright button: the next step.
func _light_button(button: Button, on: bool) -> void:
	button.disabled = not on
	button.theme_type_variation = "PrimaryButton" if on else ""


func _say(text: String, color: Color) -> void:
	_summary.text = text
	_summary.add_theme_color_override("font_color", color)
