class_name ProcessSupervisor
extends Node
## R-15: the game starts every subprocess it needs (the Python
## backend, llama-server) and shuts down exactly the ones it started when it exits,
## so GPU VRAM is always released - no orphaned servers.
##
## Reference-app pattern (ref/speech2speech_ai/src/llama_server.py):
## - each owned process is recorded in a pid file under logs/run/;
## - on startup a stale process from a crashed session is reaped only if
##   the pid is alive AND its image path matches the exe we would start
##   (never kill someone else's process that merely shares the pid);
## - a service whose port is already serving is adopted instead of
##   double-started;
## - taskkill /F /T kills the whole tree (python may spawn children).
## Godot has no Windows job objects, so shutdown is taskkill in
## _exit_tree plus the startup reaper for hard crashes.
##
## Logs (R-9): decisions go to the godot run log; llama-server's own
## output goes to a timestamped logs/llama-server-<stamp>.log via its
## --log-file flag (kept to the 20 newest). While logs are off, neither
## service writes one. Set env TALKAVATAR_NO_SPAWN=1
## (or the export flags below) to skip starting anything - headless tests.

signal service_ready(name: String, ok: bool)
## Human-readable why behind service_ready (B-11): "model loading
## (/health 501)", "not answering /health"... "" clears it. Shown in the
## status-light tooltips.
signal service_detail(name: String, text: String)

const Log := preload("res://scripts/log.gd")

const BACKEND_PORT := 8765
const LLAMA_PORT := 8080
const READY_TIMEOUT_MS := 180_000  # llama-server reads 22 GB of weights
const PORT_PROBE_MS := 500
const FREE_MS := 10_000  # a killed service has let go of its port by then
const LOG_KEEP := 20

## Relative to the repo root. The Setup page checks the same files, listed in
## requirements.json (R-23).
const LLAMA_EXE := "bin/llama.cpp/llama-server.exe"
const NEWEST_LLAMA_EXE := "bin/llama.cpp-newest/llama-server.exe"
const NEWEST_PYTHON := "backend/newest/.venv/Scripts/python.exe"
const LLM_DIR := "models/Qwen4-35B-A3B/"
const LLM_MODEL := LLM_DIR + "Qwen4-35B-A3B-UD-IQ1_S-00001-of-00002.gguf"
const LLM_ENGRAM := LLM_DIR + "Qwen4-35B-A3B-UD-IQ1_S-00002-of-00002.gguf"
const LLM_MMPROJ := LLM_DIR + "mmproj-BF16.gguf"

## Where llama-server and the backend look for the key that the one asks for and
## the other sends. Not an argument: every program can read command lines.
const KEY_VAR := "LLAMA_API_KEY"

## The backend's Python packages bring CUDA 12 (R-14): one folder with DLLs per
## package. llama-server uses the same ones.
const CUDA_DIR := "backend/.venv/Lib/site-packages/nvidia/"

## "0" tells the backend to write no log file (R-9, logutil.py).
const LOGS_VAR := "TALKAVATAR_LOGS"

## Name of the instance under the root that the Setup page starts and the
## Chat page takes over: changing pages must not unload the models (R-24).
const SHARED := "Services"

## Export flags let tests (and users) disable individual services.
@export var start_backend := true
@export var start_llama := true
## Tokens Qwen4 can hold (R-39); counts for the next start of llama-server.
var context_length := 8192
## Newer versions or another model instead of the tested ones (R-38), as
## Newest.choice() gives them; the same.
var engines := {}
## The backend runs without its models until a client asks for them (the Setup
## page: camera and microphones first, R-24).
var backend_waits := false
## Start on entering the tree (the Chat page opened on its own). The Setup page
## turns this off and calls start().
@export var autostart := true

## Service name -> true/false, as last reported; absent = not known yet.
var states := {}

var _root := ""    # repo root, absolute with trailing slash
var _run := ""     # logs/run/, for pid files
var _logs := ""    # logs/ dir
var _starting := {}  # names of services being started
var _freeing := {}   # name -> until when (ms) its port may still be open
var _try := {}     # name -> counts starts and stops: is a wait still wanted?
var _owned := {}   # service name -> pid (only processes WE started)


func _enter_tree() -> void:
	_root = repo_root()
	_logs = _root + "logs/"
	_run = _logs + "run/"
	if OS.get_environment("TALKAVATAR_NO_SPAWN") == "1":
		Log.log("Supervisor: TALKAVATAR_NO_SPAWN=1, not starting services")
		return
	if not start_backend and not start_llama:
		Log.log("Supervisor: all services disabled by flags")
		return
	if autostart:
		start.call_deferred()


## Where backend/.venv, bin/ and models/ live: from the
## editor that is the project dir; for an exported build res:// is the
## read-only .pck, so the repo sits next to the executable.
static func repo_root() -> String:
	if OS.has_feature("editor"):
		return ProjectSettings.globalize_path("res://")
	var base := OS.get_executable_path().get_base_dir()
	Log.log("Supervisor: export build, repo root -> %s" % base)
	return base + "/"


func _exit_tree() -> void:
	_join_probes()  # never destroy a running Thread (B-10)
	for name in _owned:
		var pid: int = _owned[name]
		Log.log("Supervisor: stopping %s (pid %d)" % [name, pid])
		_taskkill_tree(pid)
		DirAccess.remove_absolute(_pid_path(String(name)))
	_owned.clear()


## Stop one service, if we started it (its files are about to be replaced).
func stop(name: String) -> void:
	if states.get(name) == false:
		states.erase(name)   # start() may try it again
	if _freeing.has(name):   # it waits to be started: not any more
		_try[name] = int(_try.get(name, 0)) + 1
		_starting.erase(name)
	if not _owned.has(name):
		return
	var pid: int = _owned[name]
	Log.log("Supervisor: stopping %s (pid %d)" % [name, pid])
	for book: Dictionary in [_owned, _starting, _watch, states]:
		book.erase(name)
	_taskkill_tree(pid)
	_join_probe(name)   # its answer is not the next one's
	_freeing[name] = Time.get_ticks_msec() + FREE_MS
	DirAccess.remove_absolute(_pid_path(name))


## Start every enabled service that is not up or on its way already, so it can
## be called again after a failure.
func start() -> void:
	_ensure_key()
	add_cuda_to_path(_root)
	OS.set_environment(LOGS_VAR, "1" if Log.enabled else "0")
	var services: Array[Dictionary] = []
	if start_backend:
		services.append(_backend_svc())
	if start_llama:
		services.append(_llama_svc())
	for svc in services:
		var name := String(svc["name"])
		if states.get(name, false) or _starting.has(name):
			continue
		_starting[name] = true
		states.erase(name)   # a new try: not known yet
		_watch.erase(name)   # and nothing left over probing for it
		_start_service(svc)


## A web page in the user's browser can reach the port of llama-server, but not
## guess this. One key per run of the app, inherited by what it starts; a key
## the user has set stays.
static func _ensure_key() -> void:
	if OS.get_environment(KEY_VAR) != "":
		return
	OS.set_environment(KEY_VAR,
		Crypto.new().generate_random_bytes(32).hex_encode())
	Log.log("Supervisor: made a new key for llama-server")


## Windows looks for the DLLs of a program on the PATH, which the services
## inherit. In front, so that a CUDA installed on the PC is not used instead.
## Called at every start: the packages may have been downloaded meanwhile.
static func add_cuda_to_path(root: String) -> void:
	if not DirAccess.dir_exists_absolute(root + CUDA_DIR):
		Log.log("Supervisor: no CUDA packages in %s" % (root + CUDA_DIR))
		return
	var path := OS.get_environment("PATH")
	var have := path.split(";", false)
	var added := PackedStringArray()
	for package in DirAccess.get_directories_at(root + CUDA_DIR):
		var dir := (root + CUDA_DIR + package + "/bin").replace("/", "\\")
		if DirAccess.dir_exists_absolute(dir) and not have.has(dir):
			added.append(dir)
	if added.is_empty():
		return
	added.append(path)
	OS.set_environment("PATH", ";".join(added))
	Log.log("Supervisor: %d CUDA folders put on the PATH" % (added.size() - 1))


func _report(name: String, ok: bool) -> void:
	_starting.erase(name)
	states[name] = ok
	service_ready.emit(name, ok)


## ---- service definitions -------------------------------------------------

func _backend_svc() -> Dictionary:
	## The venv console script (pyproject [project.scripts] backend =
	## "src:main"); taskkill /T also kills the python host under it.
	var exe := "backend/.venv/Scripts/backend.exe"
	var args := ["--wait"] if backend_waits else []
	if engines.get("python", "") != "":
		exe = NEWEST_PYTHON
		args = ["-c", "from src import main; main()"] + args
	return {
		"name": "backend",
		"exe": _root + exe,
		"args": PackedStringArray(args),
		"port": BACKEND_PORT,
	}


func build_llama_args() -> PackedStringArray:
	## Full llama-server command: every layer of Qwen4 on the GPU, its engram
	## (the 11 GB per-layer embedding table, second GGUF part) in RAM, one
	## slot, reasoning off. Without "--load-mode none" the engram stays a
	## mapped file that Windows drops from RAM and rereads from disk at will.
	## --log-file captures the server's own output for debugging (R-15).
	var log_args := PackedStringArray()
	if Log.enabled:
		_prune_llama_logs()
		log_args = ["--log-file",
			_logs + _llama_log_prefix() + "%s.log" % _stamp()]
	return PackedStringArray([
		"-m", _root + _llm_files()[0],
		"--mmproj", _root + _llm_files()[1],
		"-ngl", "99",
		"-ot", "per_layer_token_embd=CPU",
		"--load-mode", "none",
		"--lazy-mode", "off",
		"--fit", "off",
		"-np", "1",
		"-c", str(context_length),
		"-b", "1024",
		"-ub", "1024",
		"-fa", "auto",
		"--reasoning", "off",
		"--reasoning-budget", "0",
		"--host", "127.0.0.1",
		"--port", str(LLAMA_PORT),
		"--no-ui",
	]) + log_args


## The model, its picture encoder and, of the tested one, the second part.
func _llm_files() -> Array:
	if engines.get("model", "") != "":
		return [engines["model"], engines["mmproj"]]
	return [LLM_MODEL, LLM_MMPROJ, LLM_ENGRAM]


func _llama_svc() -> Dictionary:
	var svc := {
		"name": "llama-server",
		"exe": _root + (LLAMA_EXE if engines.get("llama", "") == ""
			else NEWEST_LLAMA_EXE),
		"args": build_llama_args(),
		"port": LLAMA_PORT,
	}
	svc["check_paths"] = [String(svc["exe"])] + _llm_files().map(
		func(file: String) -> String: return _root + file)
	# B-11: the port opens long before the model answers; only a 200 on
	# /health means llama-server can actually generate.
	svc["health_path"] = "/health"
	return svc


## ---- start / adopt / reap --------------------------------------------------

func _start_service(svc: Dictionary) -> void:
	var name := String(svc["name"])
	reap_stale(svc)
	# One that was just stopped must not be adopted while it dies.
	var mine := int(_try.get(name, 0)) + 1
	_try[name] = mine
	while Time.get_ticks_msec() < int(_freeing.get(name, 0)) \
			and port_busy(int(svc["port"])):
		await get_tree().create_timer(0.2).timeout
		if _try[name] != mine:
			return
	_freeing.erase(name)
	if port_busy(int(svc["port"])):
		Log.log("Supervisor: port %d busy, adopting existing %s"
			% [int(svc["port"]), name])
		_report(name, true)
		var hp := String(svc.get("health_path", ""))
		if hp != "":
			# B-11: an adopted server can die too - watch its /health
			# (pid -1: not ours to kill, only to report).
			_watch_health(name, -1, int(svc["port"]), hp)
		return
	if OS.get_environment("TALKAVATAR_NO_SPAWN") == "1":
		_set_detail(name, "not started: TALKAVATAR_NO_SPAWN=1")
		_report(name, false)
		return
	for path in svc.get("check_paths", [svc["exe"]]):
		if not FileAccess.file_exists(String(path)):
			Log.log("Supervisor: %s not started, missing file: %s"
				% [name, path])
			push_error("Supervisor: missing file %s" % path)
			_set_detail(name, "missing file: %s" % path)
			_report(name, false)
			return
	var pid := spawn_service(svc)
	if pid <= 0:
		push_error("Supervisor: failed to spawn %s" % name)
		_set_detail(name, "could not start %s" % svc["exe"])
		_report(name, false)
		return
	_owned[name] = pid
	_ready_check(name, pid, int(svc["port"]),
		String(svc.get("health_path", "")))


func spawn_service(svc: Dictionary) -> int:
	## Start one service, record its pid file; returns the pid (<=0 = fail).
	var pid: int = OS.create_process(String(svc["exe"]),
		svc["args"] as PackedStringArray)
	Log.log("Supervisor: started %s pid=%d exe=%s" % [svc["name"], pid, svc["exe"]])
	if pid > 0:
		_write_pid(_pid_path(String(svc["name"])), pid)
	return pid


func reap_stale(svc: Dictionary) -> void:
	## Kill a process left behind by a crashed session, but only when that
	## session is over, the pid is alive and its image path is exactly the exe we would start.
	var path := _pid_path(String(svc["name"]))
	if not FileAccess.file_exists(path):
		return
	var pid := -1
	var app := -1   # the app that started it
	var f := FileAccess.open(path, FileAccess.READ)
	if f != null:
		var lines := f.get_as_text().split("\n")
		pid = int(lines[0])
		app = int(lines[1]) if lines.size() > 1 else -1
		f.close()  # Windows cannot delete a still-open file
	if app != OS.get_process_id() and _process_alive(app) \
			and _same_path(_process_exe_path(app), OS.get_executable_path()):
		Log.log("Supervisor: %s (pid %d) belongs to another open window"
			% [svc["name"], pid])
		return
	if pid <= 0 or not _process_alive(pid):
		DirAccess.remove_absolute(path)
		return
	var exe := _process_exe_path(pid)
	if exe != "" and _same_path(exe, String(svc["exe"])):
		Log.log("Supervisor: reaping stale %s (pid %d, exe=%s)"
			% [svc["name"], pid, exe])
		_taskkill_tree(pid)
	else:
		Log.log("Supervisor: stale pid %d is not our %s (exe=%s), leaving it"
			% [pid, svc["name"], exe])
	DirAccess.remove_absolute(path)


func _ready_check(name: String, pid: int, port: int,
		health_path := "") -> void:
	## Await the service coming up; emit service_ready with the outcome.
	## Port phase: something is listening. Health phase (services with a
	## health_path, i.e. llama-server, B-11): GET /health answers 200,
	## which llama-server only does once the model is actually loaded -
	## the bare open port used to turn the LLM light green too early.
	## Probes run on worker threads (B-10) so the window never freezes.
	var t0 := Time.get_ticks_msec()
	var port_up := false
	while Time.get_ticks_msec() - t0 < READY_TIMEOUT_MS:
		if _owned.get(name) != pid:  # stop() during the wait
			return
		if _probe_collect(name) == true:
			port_up = true
			break
		if not _probes.has(name):
			_start_port_probe(name, port)
		if not _process_alive(pid):
			_died_during_startup(name, pid)
			return
		await get_tree().create_timer(0.5).timeout
	if not port_up:
		_join_probe(name)
		Log.log("Supervisor: %s not healthy after %d s" % [name, READY_TIMEOUT_MS / 1000])
		push_error("Supervisor: %s readiness timeout" % name)
		_set_detail(name, "not ready after %d s" % (READY_TIMEOUT_MS / 1000))
		_report(name, false)
		return
	if health_path != "":
		_set_detail(name, "model loading")
		var healthy := false
		while Time.get_ticks_msec() - t0 < READY_TIMEOUT_MS:
			if _owned.get(name) != pid:
				return
			var st: Variant = _probe_collect(name)
			if st is int and int(st) == 200:
				healthy = true
				break
			if st is int and int(st) != 0:
				_set_detail(name, "model loading (/health %d)" % int(st))
			if not _probes.has(name):
				_start_health_probe(name, port, health_path)
			if not _process_alive(pid):
				_died_during_startup(name, pid)
				return
			await get_tree().create_timer(0.5).timeout
		_join_probe(name)  # a running probe may outlive the timeout exit
		if not healthy:
			_set_detail(name, "model not loaded after %d s"
				% (READY_TIMEOUT_MS / 1000))
			Log.log("Supervisor: %s /health never answered 200 within %d s"
				% [name, READY_TIMEOUT_MS / 1000])
			push_error("Supervisor: %s health timeout" % name)
			_report(name, false)
			return
	_set_detail(name, "")
	Log.log("Supervisor: %s ready in %.1fs (port %d%s)"
		% [name, (Time.get_ticks_msec() - t0) / 1000.0, port,
			", /health 200" if health_path != "" else ""])
	_report(name, true)
	# B-11: keep watching - a server that dies or stops answering after
	# startup must be reported.
	_watch_health(name, pid, port, health_path)


func _died_during_startup(name: String, pid: int) -> void:
	Log.log(("Supervisor: %s (pid %d) died during startup; "
			+ "see logs/llama-server-*.log or the godot log")
		% [name, pid])
	push_error("Supervisor: %s died during startup" % name)
	_set_detail(name, "stopped during startup. " + Log.hint())
	_owned.erase(name)
	_join_probe(name)
	_report(name, false)


# ---- background probes, one per service (B-10/B-11) -------------------------
# Each probe runs on its own worker thread; loops poll for the result.
# _probes[name] = {"thread": Thread} while running, or {"result": Variant}
# for the sync fallback when a thread cannot start. Result types: port
# probe -> bool, health probe -> int HTTP status (0 = unreachable).
# Per-service slots matter: the backend and llama ready-checks run
# concurrently and must never consume each other's probe results.

var HEALTH_INTERVAL_S := 5.0  # var (not const): headless tests shorten it
const HTTP_PROBE_MS := 1000

var _probes := {}          # service name -> probe entry (see above)
var _watch := {}           # name -> {"pid": int, "port": int, "path": String,
                           #          "ok": bool, "next_ms": int}
var details := {}          # name -> last service_detail text (dedupe)


func _start_port_probe(name: String, port: int) -> void:
	var t := Thread.new()
	if t.start(_probe_port.bind(port)) == OK:
		_probes[name] = {"thread": t}
	else:
		# Threads unavailable: the sync probe is still correct, just slower.
		Log.log("Supervisor: probe thread failed to start, probing sync")
		_probes[name] = {"result": port_busy(port)}


func _start_health_probe(name: String, port: int, path: String) -> void:
	var t := Thread.new()
	if t.start(_probe_health.bind(port, path)) == OK:
		_probes[name] = {"thread": t}
	else:
		_probes[name] = {"result": http_status(port, path)}


func _probe_port(port: int) -> bool:
	return port_busy(port)


func _probe_health(port: int, path: String) -> int:
	return http_status(port, path)


func _probe_collect(name: String) -> Variant:
	## The finished probe's result, or null while none/none-finished.
	if not _probes.has(name):
		return null
	var e: Dictionary = _probes[name]
	if e.has("result"):
		_probes.erase(name)
		return e["result"]
	if (e["thread"] as Thread).is_alive():
		return null
	var v: Variant = (e["thread"] as Thread).wait_to_finish()
	_probes.erase(name)
	return v


func _join_probe(name: String) -> void:
	## Join/clear only this service's probe: the other service's ready-loop
	## may be running concurrently and must keep its own slot.
	if _probes.has(name):
		var e: Dictionary = _probes[name]
		if e.has("thread"):
			(e["thread"] as Thread).wait_to_finish()
		_probes.erase(name)


func _join_probes() -> void:
	## A Thread must never be destroyed while running (Godot errors then).
	for name in _probes.keys():
		var e: Dictionary = _probes[name]
		if e.has("thread"):
			(e["thread"] as Thread).wait_to_finish()
	_probes.clear()


func _set_detail(name: String, text: String) -> void:
	if String(details.get(name, "")) == text:
		return
	details[name] = text
	service_detail.emit(name, text)


# ---- periodic /health watch (B-11) ------------------------------------------

## With an empty `path` (the backend: probing its WebSocket port every few
## seconds would log a failed handshake each time) only the process we
## started is watched. An adopted backend shows as a lost link.
func _watch_health(name: String, pid: int, port: int, path: String) -> void:
	_watch[name] = {
		"pid": pid, "port": port, "path": path,
		"ok": true, "next_ms": Time.get_ticks_msec()
			+ int(HEALTH_INTERVAL_S * 1000.0),
	}


func _process(_delta: float) -> void:
	if _watch.is_empty():
		return
	var now := Time.get_ticks_msec()
	for name in _watch:
		var w: Dictionary = _watch[name]
		if String(w["path"]).is_empty():
			if bool(w["ok"]) and now >= int(w["next_ms"]):
				w["next_ms"] = now + int(HEALTH_INTERVAL_S * 1000.0)
				if not _process_alive(int(w["pid"])):
					w["ok"] = false
					Log.log("Supervisor: %s (pid %d) is gone"
						% [name, int(w["pid"])])
					_set_detail(name, "stopped, restart the app. " + Log.hint())
					_report(name, false)
			continue
		if not _probes.has(name):
			if now >= int(w["next_ms"]):
				_start_health_probe(name, int(w["port"]), String(w["path"]))
			continue
		var res: Variant = _probe_collect(name)
		if res == null:
			continue  # probe still running
		var ok := res is int and int(res) == 200
		w["next_ms"] = now + int(HEALTH_INTERVAL_S * 1000.0)
		if ok == bool(w["ok"]):
			continue
		w["ok"] = ok
		Log.log("Supervisor: health of %s -> %s (HTTP %s)"
			% [name, "up" if ok else "DOWN", str(res)])
		_set_detail(name, "" if ok
			else "not answering %s (HTTP %s)" % [String(w["path"]), str(res)])
		_report(name, ok)


func http_status(port: int, path: String, timeout_ms := HTTP_PROBE_MS) -> int:
	## One-shot HTTP GET against 127.0.0.1:port (all supervised services are
	## loopback); returns the response status code, 0 on connect/read
	## failure. llama-server answers 200 on /health only once the model is
	## loaded (501 while loading). Sync by design: startup/tests; the
	## ready-wait and health watch run it on worker threads.
	var tcp := StreamPeerTCP.new()
	if tcp.connect_to_host("127.0.0.1", port) != OK:
		return 0
	var t0 := Time.get_ticks_msec()
	while tcp.get_status() == StreamPeerTCP.STATUS_CONNECTING \
			and Time.get_ticks_msec() - t0 < timeout_ms:
		tcp.poll()
		OS.delay_msec(10)
	if tcp.get_status() != StreamPeerTCP.STATUS_CONNECTED:
		tcp.disconnect_from_host()
		return 0
	var req := "GET %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n" \
		+ "User-Agent: talking-avatar\r\nConnection: close\r\n\r\n"
	tcp.put_data((req % [path, port]).to_utf8_buffer())
	var buf := PackedByteArray()
	while Time.get_ticks_msec() - t0 < timeout_ms:
		tcp.poll()
		var avail := tcp.get_available_bytes()
		if avail > 0:
			var rd := tcp.get_data(avail)
			if int(rd[0]) == OK:
				buf.append_array(rd[1] as PackedByteArray)
			var status := _http_status_code(buf.get_string_from_utf8())
			if status != 0:
				tcp.disconnect_from_host()
				return status
		if tcp.get_status() != StreamPeerTCP.STATUS_CONNECTED:
			break  # server hung up: judge what arrived (loop re-checks)
		OS.delay_msec(10)
	var tail := _http_status_code(buf.get_string_from_utf8())
	tcp.disconnect_from_host()
	return tail


static func _http_status_code(text: String) -> int:
	## Parse the status out of the first response line ("HTTP/1.1 200 OK").
	var parts := text.get_slice("\n", 0).split(" ")
	if parts.size() >= 2 and String(parts[0]).begins_with("HTTP/"):
		return int(String(parts[1]))
	return 0


## ---- primitives -------------------------------------------------------------

func port_busy(port: int) -> bool:
	## True when something is already listening on 127.0.0.1:port.
	## Sync on purpose: the one-shot startup adopt check and the tests.
	## The repeated ready-wait probes run this on a worker thread instead
	## (see _start_port_probe, B-10). Bounded by PORT_PROBE_MS.
	var tcp := StreamPeerTCP.new()
	if tcp.connect_to_host("127.0.0.1", port) != OK:
		return false
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < PORT_PROBE_MS:
		tcp.poll()
		match tcp.get_status():
			StreamPeerTCP.STATUS_CONNECTED:
				tcp.disconnect_from_host()
				return true
			StreamPeerTCP.STATUS_ERROR:
				tcp.disconnect_from_host()
				return false
		OS.delay_msec(10)
	tcp.disconnect_from_host()
	return false


func _process_alive(pid: int) -> bool:
	## OS.is_process_running alone (B-10): the old tasklist
	## fallback spawned a tasklist process on EVERY liveness check - and
	## the ready-wait loop checks once per poll for up to 180 s.
	return pid > 0 and OS.is_process_running(pid)


func _taskkill_tree(pid: int) -> void:
	## /T is essential: kills child processes too (reference pattern).
	var out: Array = []
	var code := OS.execute("taskkill",
		PackedStringArray(["/F", "/T", "/PID", str(pid)]), out, false, false)
	if code != 0:
		Log.log("Supervisor: taskkill pid=%d exit=%d out=%s"
			% [pid, code, _joined(out).strip_edges()])


func _process_exe_path(pid: int) -> String:
	## Image path of a running process; "" when unreadable/dead.
	var out: Array = []
	OS.execute("powershell.exe", PackedStringArray([
		"-NoProfile", "-NonInteractive", "-Command",
		"(Get-Process -Id %d -ErrorAction SilentlyContinue).Path" % pid,
	]), out, false, false)
	return _joined(out).strip_edges()


static func _joined(lines: Array) -> String:
	var text := ""
	for line in lines:
		text += String(line) + "\n"
	return text


## ---- small helpers -----------------------------------------------------------

func _pid_path(name: String) -> String:
	DirAccess.make_dir_recursive_absolute(_run)
	return _run + name + ".pid"


func _write_pid(path: String, pid: int) -> void:
	DirAccess.make_dir_recursive_absolute(_run)
	var f := FileAccess.open(path, FileAccess.WRITE)
	if f == null:
		push_error("Supervisor: cannot write pid file %s (%s)"
			% [path, error_string(FileAccess.get_open_error())])
		return
	f.store_string("%d\n%d" % [pid, OS.get_process_id()])


static func _same_path(a: String, b: String) -> bool:
	return a.replace("\\", "/").to_lower().rstrip("/") \
		== b.replace("\\", "/").to_lower().rstrip("/")


static func _stamp() -> String:
	var dt := Time.get_datetime_dict_from_system()
	return "%04d%02d%02d-%02d%02d%02d" % [
		dt["year"], dt["month"], dt["day"], dt["hour"], dt["minute"], dt["second"]]


## Headless runs are tests: like the other logs (R-9) they get their own tag.
func _llama_log_prefix() -> String:
	return ("test-" if DisplayServer.get_name() == "headless" else "") \
		+ "llama-server-"


func _prune_llama_logs() -> void:
	## Same R-9 retention as the backend/godot logs: keep 20 newest.
	var dir := DirAccess.open(_logs)
	if dir == null:
		return
	var files: Array[String] = []
	for f in dir.get_files():
		if String(f).begins_with(_llama_log_prefix()) and String(f).ends_with(".log"):
			files.append(String(f))
	files.sort()
	for i in files.size() - LOG_KEEP:
		dir.remove(files[i])
