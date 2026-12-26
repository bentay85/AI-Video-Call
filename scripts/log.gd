extends RefCounted
## Shared run logger for the Godot side (R-9).
##
## The first page calls start() in _enter_tree. Unless the user switched logs
## on, nothing is written to a file, by the services either (Supervisor).
## Otherwise it calls open("godot"), which starts a new
## timestamped file under res://logs/, deletes the logs of earlier runs (tests
## only keep their newest 20 files, like the Python backend) and registers an engine Logger so every
## push_error/push_warning (with function/file/line and script backtraces)
## also lands in the file - a run's log alone must be enough to debug it.
## Game scripts log key steps through Log.log(); before open() is called
## (e.g. headless tool scripts) it degrades to console-only output.
##
## All writes (game thread and engine logger threads) share one FileAccess
## handle guarded by _mutex: two independent handles on the same file race
## and overwrite each other's bytes.
##
## Size control: the same message (or the same engine error site) is written
## REPEAT_BURST times, then one in REPEAT_EVERY with a suppression note, and
## the file stops growing at MAX_BYTES - a loop hitting one error used to
## write 4 MB. Suppressed counts are summarized when the log closes.

static var _file: FileAccess
static var _path: String = ""
static var _tag: String = ""
static var _engine_logger: Logger
static var _mutex := Mutex.new()
static var _bytes: int = 0
static var _capped: bool = false
static var _repeats: Dictionary = {}   # message/error key -> occurrences
## Tests point this at a scratch directory so they never touch logs/.
static var dir_override: String = ""
## Are logs written in this run? Decided once, by start().
static var enabled := true
static var _started := false

const KEEP: int = 20
static var MAX_BYTES: int = 20 * 1024 * 1024   # var: tests shrink it
const REPEAT_BURST: int = 20
const REPEAT_EVERY: int = 500

## Timestamp with milliseconds, so Godot lines can be compared against the
## backend log (Python's logging asctime carries ms too) when reading turns'
## latency traces.
static func _ts() -> String:
	var ms := int(fmod(Time.get_unix_time_from_system(), 1.0) * 1000.0)
	return "%s.%03d" % [Time.get_time_string_from_system(), ms]

## Where run logs go: res://logs when running from the editor (repo
## layout, matches the backend/llama logs), and <exe dir>/logs for an
## exported build - there res:// lives inside the read-only .pck.
static func logs_dir() -> String:
	if not dir_override.is_empty():
		return dir_override
	if OS.has_feature("editor"):
		return "res://logs"
	return OS.get_executable_path().get_base_dir() + "/logs"

## Every page calls this when it opens; the first call counts for the whole
## run, also when the setting changes meanwhile. Headless runs are the test
## suite: they always log, with a tag of their own, so that they do not push
## the app's files out of the newest KEEP.
static func start(wanted: bool) -> void:
	if _started:
		return
	_started = true
	var headless := DisplayServer.get_name() == "headless"
	enabled = wanted or headless
	if enabled:
		open("test-godot" if headless else "godot")
	else:
		_clear(logs_dir())
		print("Log: off, see Logs in the settings")


## Where to look for the reason of a failure, as a sentence without its end.
static func hint() -> String:
	if enabled:
		return "The newest log in logs/ has the reason"
	return "For a log with the reason, switch on Write logs in the settings"


## One file per run: a second call goes on with the first one's file.
static func open(tag: String) -> void:
	if _file != null:
		return
	var dir := logs_dir()
	DirAccess.make_dir_recursive_absolute(dir)
	if not tag.begins_with("test-"):
		_clear(dir)
	# YYYYMMDD-HHMMSS, same as the backend's files, no space (B-23)
	var t := Time.get_datetime_dict_from_system()
	var stamp := "%04d%02d%02d-%02d%02d%02d" % [t.year, t.month, t.day,
		t.hour, t.minute, t.second]
	_path = dir + "/%s-%s.log" % [tag, stamp]
	_tag = tag
	_bytes = 0
	_capped = false
	_repeats.clear()
	_file = FileAccess.open(_path, FileAccess.WRITE)
	if _file == null:
		push_error("Log: cannot open %s (%s)" % [_path, error_string(FileAccess.get_open_error())])
		return
	print("Log: writing to ", _path)
	_write_line("%s INFO run started (godot %s)"
		% [_ts(), Engine.get_version_info().string])
	var logger := _FileLogger.new()
	_engine_logger = logger
	OS.add_logger(logger)
	_prune()

## The app starts: only this run's logs are to be found, whoever wrote the
## others. Windows refuses to delete what is still being written, for example
## by another window of the app. Folders (run/, test/) are left alone.
static func _clear(path: String) -> void:
	var dir := DirAccess.open(path)
	if dir == null:
		return
	for f in dir.get_files():
		if f.ends_with(".log"):
			dir.remove(f)

## The run is over: a page that opens after this starts a new one.
static func close_log() -> void:
	_started = false
	if _file == null:
		return
	_write_summary()
	_write_line("%s INFO run finished" % _ts())
	if _engine_logger != null:
		OS.remove_logger(_engine_logger)
		_engine_logger = null
	_mutex.lock()
	_file.close()
	_file = null
	_mutex.unlock()

static func log(message: String) -> void:
	print(message)
	var note: Variant = _repeat_note(message)
	if note == null:
		return
	_write_line("%s INFO %s%s" % [_ts(), message, note])

## "" = write normally, a suffix = write with this suppression note,
## null = suppressed (the same key was seen too often).
static func _repeat_note(key: String) -> Variant:
	_mutex.lock()
	var n: int = int(_repeats.get(key, 0)) + 1
	_repeats[key] = n
	_mutex.unlock()
	if n <= REPEAT_BURST:
		return ""
	if (n - REPEAT_BURST) % REPEAT_EVERY != 0:
		return null
	return " [repeat cap: %d similar lines suppressed, %d so far]" 		% [REPEAT_EVERY - 1, n]

static func _write_summary() -> void:
	var lines: Array[String] = []
	for key in _repeats:
		var n: int = _repeats[key]
		if n > REPEAT_BURST:
			lines.append("  %dx %s" % [n, String(key).left(160)])
	if lines.is_empty():
		return
	_write_line("%s WARN repeat cap: these lines were logged more than %d "
		% [_ts(), REPEAT_BURST] + "times (most were suppressed):")
	for l in lines:
		_write_line(l)

## Appends one line to the run log; safe from any thread. Silently does
## nothing once the log is closed (the engine logger may fire at exit) or
## once MAX_BYTES is reached (after writing one notice).
static func _write_line(line: String) -> void:
	_mutex.lock()
	if _file != null and not _capped:
		if _bytes >= MAX_BYTES:
			_capped = true
			line = ("%s WARN log size cap (%d bytes) reached; further lines "
				+ "are dropped from this file") % [_ts(), MAX_BYTES]
		_file.store_line(line)
		_file.flush()
		_bytes += line.to_utf8_buffer().size() + 1
	_mutex.unlock()

## Keeps only the newest KEEP run logs of the current tag. Opens its own
## DirAccess: handles cache their listing at open time and would miss
## recent files. "<tag>-<digit>" only, so tag "godot" never prunes another
## tag's files.
static func _prune() -> void:
	var dir := DirAccess.open(logs_dir())
	if dir == null:
		return
	var logs: Array[String] = []
	var prefix := _tag + "-"
	for f in dir.get_files():
		if f.begins_with(prefix) and f.ends_with(".log") 				and f.length() > prefix.length() 				and f[prefix.length()].is_valid_int():
			logs.append(f)
	if logs.size() <= KEEP:
		return
	logs.sort()  # timestamped names sort oldest -> newest
	for i in logs.size() - KEEP:
		dir.remove(logs[i])


## Engine-side error/warning stream -> run log (Godot 4.5+ Logger API).
## Virtuals run on arbitrary threads; _write_line serializes access.
class _FileLogger extends Logger:
	const Log := preload("res://scripts/log.gd")

	func _log_error(function: String, file: String, line: int, code: String,
			rationale: String, _editor_notify: bool, error_type: int,
			script_backtraces: Array[ScriptBacktrace]) -> void:
		var levels := ["ERROR", "WARN", "SCRIPT-ERROR", "SHADER-ERROR"]
		var what := code if code != "" else rationale
		# One key per error site + text: a loop failing the same way is
		# written REPEAT_BURST times (with backtraces), then sampled.
		var note: Variant = Log._repeat_note("%s:%d %s" % [file, line, what])
		if note == null:
			return
		Log._write_line("%s %s %s (%s:%d in %s)%s" % [
			Log._ts(), levels[error_type], what,
			file, line, function, note])
		if note != "":
			return   # sampled repeat: skip the backtrace
		for bt in script_backtraces:
			if not bt.is_empty():
				for l in bt.format(6).split("\n"):
					if l.strip_edges() != "":
						Log._write_line(l)
