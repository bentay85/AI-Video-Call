extends SceneTree
# Headless test for the Godot run logger (R-9): timestamped naming without
# spaces (B-23), line flushing, per-tag pruning to the newest KEEP files,
# the app's start deleting older logs, engine warnings captured, and the size controls (repeat cap + byte cap).
# Works in a scratch directory (Log.dir_override) so the real logs/ is never
# touched.
# Run: Godot --headless --path . --script res://tests/godot/test_log.gd

const Log := preload("res://scripts/log.gd")
const DIR := "user://test_log_dir"

var _failures: int = 0
var _done: bool = false

func _initialize() -> void:
	_clean_dir()
	DirAccess.make_dir_recursive_absolute(DIR)
	Log.dir_override = DIR
	# Old-format (space in the name) and new-format fillers of this tag, plus
	# another tag's files that pruning must leave alone.
	var fillers: Array[String] = []
	for i in 25:
		var p := DIR + "/test-godot-19990101-%02d0000.log" % i
		_touch(p)
		fillers.append(p)
	_touch(DIR + "/test-godot-1999-01-01 000000.log")
	for i in 3:
		_touch(DIR + "/godot-19990101-%02d0000.log" % i)
	Log.open("test-godot")
	Log.log("hello from the test")
	push_warning("synthetic probe warning")
	# repeat cap: one message and one error site in a loop
	for i in 1000:
		Log.log("looping line")
	for i in 600:
		push_error("looping error")
	Log.close_log()
	_check(fillers)
	_check_byte_cap()
	_check_clear()
	_check_start()
	Log.dir_override = ""
	_clean_dir()
	_done = true

var _frames: int = 0

func _process(_delta: float) -> bool:
	_frames += 1
	if not _done:
		if _frames > 5:   # _initialize died on a script error
			print("TEST FAIL: _initialize did not finish (script error?)")
			quit(1)
			return true
		return false
	print("TEST: log %s" % ("OK" if _failures == 0 else "FAIL (%d)" % _failures))
	quit(0 if _failures == 0 else 1)
	return true

func _check(fillers: Array[String]) -> void:
	var names := _files_with_prefix("test-godot-")
	if names.is_empty():
		_fail("no test-godot-*.log files found")
		return
	if names.size() != Log.KEEP:
		_fail("expected %d test-godot logs after prune, got %d" % [Log.KEEP, names.size()])
	if _files_with_prefix("godot-").size() != 3:
		_fail("pruning touched another tag's files")
	var newest: String = names[names.size() - 1]
	var re_name := RegEx.create_from_string("^test-godot-\\d{8}-\\d{6}\\.log$")
	if re_name.search(newest) == null:
		_fail("newest log name not test-godot-YYYYMMDD-HHMMSS.log: " + newest)
	if newest.contains(" "):
		_fail("log name contains a space (B-23): " + newest)
	var survivors := 0
	for p in fillers:
		if FileAccess.file_exists(p):
			survivors += 1
	if survivors > Log.KEEP - 1:
		_fail("pruning kept %d filler logs (max %d)" % [survivors, Log.KEEP - 1])
	var text := FileAccess.get_file_as_string(DIR + "/" + newest)
	for want in ["hello from the test", "run started", "run finished",
			"synthetic probe warning"]:
		if want not in text:
			_fail("log content missing %s" % want)
	var re := RegEx.create_from_string("\\d{2}:\\d{2}:\\d{2}\\.\\d{3} ")
	if re.search(text) == null:
		_fail("log lines lack HH:MM:SS.mmm timestamps")
	# 1000 repeats -> REPEAT_BURST full lines + 1 sampled line, plus the
	# close-time summary line
	var loops := text.count("looping line")
	var want_loops := Log.REPEAT_BURST + (1000 - Log.REPEAT_BURST) / Log.REPEAT_EVERY + 1
	if loops != want_loops:
		_fail("looping line written %d times, want %d" % [loops, want_loops])
	var errs := text.count("looping error")
	if errs > Log.REPEAT_BURST + 3:
		_fail("looping error written %d times, cap is %d" % [errs, Log.REPEAT_BURST])
	if "repeat cap:" not in text or "1000x" not in text:
		_fail("repeat-cap note/summary missing")
	print("TEST OK (repeat cap: %d looping lines, %d looping errors, %d bytes)"
		% [loops, errs, text.length()])

## The app starts: the logs of every earlier run go, nothing else does.
func _check_clear() -> void:
	for f in ["godot-19990101-000000.log", "tts-19990101-000000.log",
			"llama-server-19990101-000000.log", "test-tts-19990101-000000.log",
			"notes.txt"]:
		_touch(DIR + "/" + f)
	DirAccess.make_dir_absolute(DIR + "/run")
	_touch(DIR + "/run/backend.pid")
	Log.open("godot")
	Log.log("this run")
	Log.open("godot")   # the next page: goes on with the same file
	var logs := _files_with_prefix("")
	if logs.size() != 1 or not logs[0].begins_with("godot-2"):
		_fail("starting the app must leave only its own log: %s" % [logs])
	if not FileAccess.file_exists(DIR + "/notes.txt") \
			or not FileAccess.file_exists(DIR + "/run/backend.pid"):
		_fail("only logs may be deleted")
	Log.close_log()
	if not logs.is_empty() and not FileAccess.get_file_as_string(
			DIR + "/" + logs[0]).contains("this run"):
		_fail("a page change must not empty the log")
	DirAccess.remove_absolute(DIR + "/run/backend.pid")
	DirAccess.remove_absolute(DIR + "/run")

## R-9: start() decides once per run; a test run logs in any case.
func _check_start() -> void:
	_clean_dir()
	Log.enabled = false
	if not Log.hint().contains("Write logs"):
		_fail("while logs are off, a message must say how to get one")
	Log._started = false
	Log.start(false)
	if not Log.enabled or _files_with_prefix("test-godot-").size() != 1:
		_fail("a headless run must log")
	if not Log.hint().contains("logs/"):
		_fail("while logs are on, a message must say where they are")
	Log.enabled = false
	Log.start(true)
	if Log.enabled:
		_fail("the next page must not decide again")
	Log.close_log()
	Log.start(false)
	if not Log.enabled or Log._file == null:
		_fail("after the end of a run, a page must start a new one")
	Log.close_log()
	_clean_dir()
	print("TEST OK (start: decided once)")

func _check_byte_cap() -> void:
	var old_max: int = Log.MAX_BYTES
	Log.MAX_BYTES = 4000
	Log.open("capped")
	for i in 400:
		Log.log("distinct line %d %s" % [i, "x".repeat(40)])
	Log.close_log()
	Log.MAX_BYTES = old_max
	var names := _files_with_prefix("capped-")
	if names.size() != 1:
		_fail("expected one capped log, got %d" % names.size())
		return
	var text := FileAccess.get_file_as_string(DIR + "/" + names[0])
	if text.length() > 4000 + 300:
		_fail("byte cap ignored: %d bytes" % text.length())
	if "log size cap" not in text:
		_fail("byte cap notice missing")
	print("TEST OK (byte cap: %d bytes)" % text.length())

func _files_with_prefix(prefix: String) -> Array[String]:
	var out: Array[String] = []
	var dir := DirAccess.open(DIR)   # fresh handle: listings are cached
	for f in dir.get_files():
		if f.begins_with(prefix) and f.ends_with(".log"):
			out.append(f)
	out.sort()
	return out

func _touch(p: String) -> void:
	var f := FileAccess.open(p, FileAccess.WRITE)
	f.store_line("filler")
	f.close()

func _clean_dir() -> void:
	var dir := DirAccess.open(DIR)
	if dir == null:
		return
	for f in dir.get_files():
		dir.remove(f)

func _fail(msg: String) -> void:
	print("TEST FAIL: ", msg)
	_failures += 1
