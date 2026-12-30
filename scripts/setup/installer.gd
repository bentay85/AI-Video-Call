extends Node
## Downloads and installs what the Setup page asks for (R-23), one item at a
## time.
##
## Windows' own curl.exe and tar.exe do the transfer and the unpacking:
## Godot's HTTPRequest cannot resume, and one model is 11 GB. A download goes
## to "<name>.part", is checked against its pinned size and SHA-256, and only
## then takes its real name, so a file that is there is always whole. A
## stopped or failed download resumes where it was.

## `done`/`total` are bytes of the whole item; total 0 = cannot be measured.
## `rate` is bytes per second while downloading, else 0.
signal progress(id: String, phase: String, done: int, total: int, rate: float)
signal item_started(id: String)
signal item_done(id: String, error: String)   # "" = installed
signal finished                               # nothing left in the queue

const Log := preload("res://scripts/log.gd")
const Requirements := preload("res://scripts/setup/requirements.gd")
const Newest := preload("res://scripts/setup/newest.gd")

const POLL_S := 0.25
const HASH_CHUNK := 8 * 1024 * 1024
const SPARE_BYTES := 4_000_000_000   # room to unpack, plus some air
const STOPPED := "stopped"
const CURL_CANNOT_RESUME := [33, 36]

## Repo root with a trailing slash; everything is written below it.
var root := ""
var busy := false
var current := ""   # id of the item being installed

var _queue: Array[Dictionary] = []
var _item_total := 0
var _item_base := 0     # bytes of the item's earlier files
var _stop := false
var _pid := -1
var _stderr := ""
var _hash_thread: Thread
var _hashed := 0


func _exit_tree() -> void:
	stop()
	if _hash_thread != null and _hash_thread.is_started():
		_hash_thread.wait_to_finish()


## Put items in the queue; the work starts at once if nothing is running.
func add(items: Array[Dictionary]) -> void:
	for item in items:
		if not has(item["id"]):
			_queue.append(item)
	if not busy and not _queue.is_empty():
		_work()


## Waiting or being installed right now?
func has(id: String) -> bool:
	return id == current or _queue.any(
		func(item: Dictionary) -> bool: return item["id"] == id)


## Stop and empty the queue; what was downloaded is kept for next time.
func stop() -> void:
	_stop = true
	if _pid > 0 and OS.is_process_running(_pid):
		OS.execute("taskkill", ["/F", "/T", "/PID", str(_pid)])


## One failed item does not hold back the others.
func _work() -> void:
	busy = true
	_stop = false
	while not _queue.is_empty():
		var item: Dictionary = _queue.pop_front()
		var id := String(item["id"])
		current = id
		item_started.emit(id)
		Log.log("Setup: installing %s from %s to %s" % [id,
			", ".join(Requirements.urls(item)), root + Requirements.target(item)])
		var t0 := Time.get_ticks_msec()
		_item_total = Requirements.download_size(item)
		_item_base = 0
		var error := _check_space(item)
		if error == "":
			error = await _install_one(item)
		if error == "":
			error = Requirements.problem(item, root)
		if error == "":
			Log.log("Setup: %s installed in %.1fs" % [id,
				(Time.get_ticks_msec() - t0) / 1000.0])
		elif error == STOPPED:
			Log.log("Setup: stopped by the user during %s" % id)
			_queue.clear()
		else:
			push_error("Setup: %s failed: %s" % [id, error])
		current = ""
		item_done.emit(id, error)
	busy = false
	finished.emit()


func _check_space(item: Dictionary) -> String:
	var need := SPARE_BYTES + Requirements.download_size(item)
	var dir := DirAccess.open(root)
	var free := dir.get_space_left() if dir != null else 0
	if free < need:
		return "not enough disk space: %s needed, %s free" % [
			Requirements.size_text(need), Requirements.size_text(free)]
	return ""


func _install_one(item: Dictionary) -> String:
	match String(item["kind"]):
		"file":
			return await _download(item["id"], item, root + String(item["path"]))
		"archive":
			return await _install_archive(item)
		"python":
			return await _sync_python(item)
		Newest.LLAMA:
			return await _newest_llama()
		Newest.PYTHON:
			return await _newest_python()
	return "has to be installed by hand"


# ------------------------------------------------------------------ download

## `file` = {url, size, sha256}.
func _download(id: String, file: Dictionary, target: String) -> String:
	var part := target + ".part"
	var size := int(file["size"])
	DirAccess.make_dir_recursive_absolute(target.get_base_dir())
	if Requirements.file_size(part) > size:
		DirAccess.remove_absolute(part)
	var error := ""
	if Requirements.file_size(part) < size:
		error = await _fetch(id, String(file["url"]), part, size)
	if error == "":
		error = await _verify(id, part, size, String(file["sha256"]))
	if error != "":
		return error
	if FileAccess.file_exists(target):
		Log.log("Setup: replacing %s (%d bytes)" % [target,
			Requirements.file_size(target)])
	var err := DirAccess.rename_absolute(part, target)
	return "" if err == OK else "cannot write %s (%s)" % [target,
		error_string(err)]


func _fetch(id: String, url: String, part: String, size: int) -> String:
	var args := PackedStringArray(["--fail", "--location", "--silent",
		"--show-error", "--connect-timeout", "20", "--speed-limit", "1000",
		"--speed-time", "60", "--retry", "5", "--retry-delay", "2",
		"--continue-at", "-", "--output", part, url])
	var state := {"t": Time.get_ticks_msec(), "n": Requirements.file_size(part),
		"rate": 0.0}
	var show := func() -> void:
		var n := Requirements.file_size(part)
		var now := Time.get_ticks_msec()
		var ms := now - int(state["t"])
		if ms >= 1000:   # smoothed, or the time left would jump about
			var rate := maxi(0, n - int(state["n"])) * 1000.0 / ms
			state["rate"] = rate if state["rate"] == 0.0 \
				else lerpf(state["rate"], rate, 0.3)
			state["t"] = now
			state["n"] = n
		progress.emit(id, "downloading", _item_base + n, _item_total,
			state["rate"])
	var code: int = await _run(Requirements.system_exe("curl.exe"), args, show)
	if code in CURL_CANNOT_RESUME and not _stop:
		Log.log("Setup: the server cannot resume, starting %s again" % url)
		DirAccess.remove_absolute(part)
		code = await _run(Requirements.system_exe("curl.exe"), args, show)
	if _stop:
		return STOPPED
	return "" if code == 0 else "download failed: %s" % _last_line(
		"curl error %d" % code)


func _verify(id: String, path: String, size: int, sha256: String) -> String:
	if Requirements.file_size(path) != size:
		var got := Requirements.file_size(path)
		DirAccess.remove_absolute(path)
		return "the download has %d bytes instead of %d" % [got, size]
	_hashed = 0
	_hash_thread = Thread.new()
	_hash_thread.start(_sha256.bind(path))
	while _hash_thread.is_alive():
		progress.emit(id, "checking", _item_base + _hashed, _item_total, 0.0)
		await get_tree().create_timer(POLL_S).timeout
	var got: String = _hash_thread.wait_to_finish()
	if _stop:
		return STOPPED
	if got != sha256:
		Log.log("Setup: %s has SHA-256 %s, want %s" % [path, got, sha256])
		DirAccess.remove_absolute(path)
		return "the downloaded file is damaged (wrong checksum), try again"
	return ""


## Runs on a worker thread.
func _sha256(path: String) -> String:
	var ctx := HashingContext.new()
	ctx.start(HashingContext.HASH_SHA256)
	var f := FileAccess.open(path, FileAccess.READ)
	while f != null and f.get_position() < f.get_length() and not _stop:
		ctx.update(f.get_buffer(HASH_CHUNK))
		_hashed = f.get_position()
	return ctx.finish().hex_encode()


# ------------------------------------------------------------------- install

## Unpack next to the old version and swap at the end: a half-unpacked
## program is never mistaken for an installed one.
func _install_archive(item: Dictionary) -> String:
	var dest := root + String(item["dest"])
	var fresh := dest + ".new"
	var zips := PackedStringArray()
	for file in item["parts"]:
		var zip := root + "bin/downloads/" + String(file["url"]).get_file()
		zips.append(zip)
		if not FileAccess.file_exists(zip):
			var error: String = await _download(item["id"], file, zip)
			if error != "":
				return error
		_item_base += int(file["size"])
	_remove_tree(fresh)
	DirAccess.make_dir_recursive_absolute(fresh)
	for zip in zips:
		var code: int = await _run(Requirements.system_exe("tar.exe"), PackedStringArray(["-xf",
			zip, "-C", fresh, "--strip-components", str(int(item["strip"]))]),
			func() -> void: progress.emit(item["id"], "unpacking", 0, 0, 0.0))
		if _stop:
			return STOPPED
		if code != 0:
			DirAccess.remove_absolute(zip)   # do not trip over it again
			return "cannot unpack %s: %s" % [zip.get_file(),
				_last_line("tar error %d" % code)]
	var marker := FileAccess.open(fresh + "/" + Requirements.MARKER,
		FileAccess.WRITE)
	if marker == null:
		return "cannot write to %s" % fresh
	marker.store_string(String(item["build"]))
	marker.close()
	var old := dest + ".old"
	_remove_tree(old)
	var err := OK
	if DirAccess.dir_exists_absolute(dest):
		err = DirAccess.rename_absolute(dest, old)
	if err == OK:
		err = DirAccess.rename_absolute(fresh, dest)
	if err != OK:
		return "cannot replace %s (%s); is it in use?" % [dest,
			error_string(err)]
	_remove_tree(old)
	for zip in zips:
		DirAccess.remove_absolute(zip)
	return ""


func _sync_python(item: Dictionary) -> String:
	return await _uv(item["id"], ["sync", "--project", root + "backend"])


func _uv(id: String, args: Array) -> String:
	var uv := root + "bin/uv/uv.exe"
	if not FileAccess.file_exists(uv):   # one on PATH is another version
		return "uv is missing"
	var code: int = await _run(uv, PackedStringArray(args),
		func() -> void: progress.emit(id,
			"installing: " + _last_line("starting"), 0, 0, 0.0))
	if _stop:
		return STOPPED
	return "" if code == 0 else "uv %s failed: %s" % [args[0], _last_line(
		"exit code %d" % code)]


# ---------------------------------------------------------- newest versions

## R-38, see newest.gd. The tested version is not touched.
func _newest_llama() -> String:
	var releases: Variant = await _get_json(Newest.LLAMA, Newest.LLAMA_RELEASES)
	if _stop:
		return STOPPED
	if releases == null:
		return "GitHub cannot be asked for the newest version: %s" \
			% _last_line("no answer")
	var archive := Newest.pick_llama(releases)
	if archive.is_empty():
		return "no new version for CUDA 12 was found"
	Log.log("Setup: the newest llama.cpp is %s" % archive["build"])
	if archive["build"] == Newest.build(Newest.LLAMA, root):
		return ""
	_item_total = Requirements.download_size(archive)
	return await _install_archive(archive)


## A copy of the backend's project with looser versions, in an environment of
## its own. The backend's source is shared.
func _newest_python() -> String:
	var id := Newest.PYTHON
	var dir: String = root + Newest.DIRS[id] + "/"
	DirAccess.make_dir_recursive_absolute(dir)
	DirAccess.remove_absolute(dir + Requirements.MARKER)
	var stt: Variant = await _get_json(id, Newest.STT_RELEASE)
	if _stop:
		return STOPPED
	for file in ["uv.lock", ".python-version"]:
		if FileAccess.file_exists(root + "backend/" + file):
			DirAccess.copy_absolute(root + "backend/" + file, dir + file)
	var toml := FileAccess.get_file_as_string(root + "backend/pyproject.toml")
	var error := ""
	for release: Variant in [stt, null]:   # null: the tested transcribe.cpp
		if not _write(dir + "pyproject.toml", Newest.relax(toml, release)):
			return "cannot write to %s" % dir
		error = await _uv(id, ["lock", "--upgrade", "--project", dir])
		if error == "" or error == STOPPED:
			break
	if error == "":
		error = await _uv(id, ["sync", "--no-dev", "--no-install-project",
			"--project", dir])
	if error != "":
		return error
	if not (_write(root + Newest.PACKAGES + "/backend.pth", root + "backend")
			and _write(dir + Requirements.MARKER, "%s\n%s" % [
				Time.get_datetime_string_from_system(false, true).left(16),
				Newest.lock_id(root)])):
		return "cannot write to %s" % dir
	Log.log("Setup: newer packages: %s" % ", ".join(Newest.changes(root)))
	return ""


static func _write(path: String, text: String) -> bool:
	var f := FileAccess.open(path, FileAccess.WRITE)
	return f != null and f.store_string(text)


## null when it cannot be had.
func _get_json(id: String, url: String) -> Variant:
	var path := root + "bin/downloads/%s.json" % id
	DirAccess.make_dir_recursive_absolute(path.get_base_dir())
	var code: int = await _run(Requirements.system_exe("curl.exe"),
		PackedStringArray(["--fail", "--location", "--silent", "--show-error",
			"--connect-timeout", "20", "--max-time", "60", "--output", path, url]),
		func() -> void: progress.emit(id, "looking for new versions", 0, 0, 0.0))
	var out: Variant = JSON.parse_string(
		FileAccess.get_file_as_string(path)) if code == 0 else null
	DirAccess.remove_absolute(path)
	return out


## Only ever called on our own folders below bin/.
func _remove_tree(path: String) -> void:
	var dir := DirAccess.open(path)
	if dir == null:
		return
	dir.include_hidden = true
	for sub in dir.get_directories():
		_remove_tree(path + "/" + sub)
	for file in dir.get_files():
		dir.remove(file)
	DirAccess.remove_absolute(path)


# ------------------------------------------------------------------ processes

## Run a program without blocking the window; returns its exit code.
func _run(exe: String, args: PackedStringArray, tick: Callable) -> int:
	_stderr = ""
	var pipes := OS.execute_with_pipe(exe, args, false)
	if pipes.is_empty():
		_stderr = "cannot start %s" % exe
		return -1
	_pid = int(pipes["pid"])
	while OS.is_process_running(_pid):
		_drain(pipes)
		tick.call()
		await get_tree().create_timer(POLL_S).timeout
	_drain(pipes)
	var code := OS.get_process_exit_code(_pid)
	_pid = -1
	if code != 0 and not _stop:
		Log.log("Setup: %s exited with %d: %s" % [exe.get_file(), code,
			_stderr.strip_edges().right(2000)])
	return code


## Both pipes must be emptied, or a talkative program waits forever.
func _drain(pipes: Dictionary) -> void:
	(pipes["stdio"] as FileAccess).get_buffer(65536)
	_stderr += (pipes["stderr"] as FileAccess).get_buffer(65536) \
		.get_string_from_utf8()
	_stderr = _stderr.right(8000)


func _last_line(fallback: String) -> String:
	var lines := _stderr.strip_edges().split("\n", false)
	return lines[-1].strip_edges() if not lines.is_empty() else fallback
