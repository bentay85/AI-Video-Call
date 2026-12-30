extends SceneTree
# Headless test for ProcessSupervisor (R-15): port probing, pid-file
# bookkeeping, stale reaping with exe-path verification (wrong exe must
# NOT be killed, matching exe must be), llama command construction, the
# non-blocking ready-wait loop (B-10: probes run on a worker
# thread, a port opened LATER is detected asynchronously, a dead process
# ends the wait with service_ready(false), and no poll may stall the main
# thread), and /health gating + periodic health watch (B-11:
# service_ready(true) only once GET /health answers 200 - an open port
# returning an error code is NOT ready - and the watch re-emits
# service_ready(false)/(true) when health flips down and back up).
# Dummies: tiny `python -c "import time; time.sleep(...)"` processes plus
# tests/godot/health_stub.py (a status-file-configurable HTTP server standing
# in for llama-server /health). Never starts the real backend/llama.
# Run: Godot --headless --path . --script res://tests/godot/test_supervisor.gd

const ProcessSupervisorScript := preload("res://scripts/process_supervisor.gd")

const LISTEN_PORT := 45123   # throwaway port for the busy-probe checks
const READY_PORT := 45124    # health-stub port for the B-10/B-11 stages
const DEATH_PORT := 45125    # stays free: the B-10 dead-process test
const SYNC_PORT := 45126     # health-stub port for the sync probe check
const FREE_PORT := 45127     # never occupied

var _sup: Node
var _failures: int = 0
var _frame: int = 0
var _python := ""       # venv python, absolute
var _stub_py := ""      # tests/godot/health_stub.py, absolute
var _dummy1 := -1
var _dummy2 := -1
# async ready-wait (B-10/B-11) test state
var _stage := -1        # -1 setup, 0 ready-wait, 1 health-watch, 2 death, 3 done
var _results := {}      # service name -> last service_ready value
var _details := {}      # service name -> last service_detail text
var _detail_hist: Array = []
var _sync_stub_pid := -1
var _ready_stub_pid := -1
var _ready_start_ms := 0
var _action_ms := 0     # deadline for the current stage's expected event
var _sync_done := false
var _pending_ready := false
var _watch_deltas := false
var _max_frame_delta := 0
var _last_ms := 0
var _saw_down := false
var _saw_up_again := false

func _initialize() -> void:
	_last_ms = Time.get_ticks_msec()
	_python = ProjectSettings.globalize_path("res://backend/.venv/Scripts/python.exe")
	if not FileAccess.file_exists(_python):
		print("TEST FAIL: venv python missing at ", _python)
		quit(1)
		return
	_stub_py = ProjectSettings.globalize_path("res://tests/godot/health_stub.py")
	if not FileAccess.file_exists(_stub_py):
		print("TEST FAIL: health stub missing at ", _stub_py)
		quit(1)
		return
	_sup = ProcessSupervisorScript.new()
	_sup.start_backend = false
	_sup.start_llama = false
	_sup.HEALTH_INTERVAL_S = 1.0  # fast health-watch cycle for B-11
	root.add_child(_sup)

func _process(_delta: float) -> bool:
	_frame += 1
	var now := Time.get_ticks_msec()
	if _watch_deltas:
		_max_frame_delta = maxi(_max_frame_delta, now - _last_ms)
	_last_ms = now
	match _frame:
		1:
			_unit_checks()
			_spawn_dummies()
			_start_stub(SYNC_PORT, 200)
			_action_ms = now + 10_000  # deadline: sync http_status check ok
		3:
			_wrong_exe_reap()
		8:
			_check_wrong_exe_left_alive()
		14:
			_check_reaped_and_cleanup()
			if _sync_done:
				_start_ready_test()
			else:
				_pending_ready = true
		_:
			_advance(now)
	if _stage != 3 and now > _action_ms:
		print("TEST FAIL: supervisor test stuck (stage %d, results %s)"
			% [_stage, str(_results)])
		quit(1)
		return true
	return false

## Only what the app starts may talk to llama-server.
func _check_key(args: String) -> void:
	var name: String = ProcessSupervisorScript.KEY_VAR
	var before := OS.get_environment(name)
	OS.unset_environment(name)
	_sup.start()   # both services are off: this only makes the key
	var key := OS.get_environment(name)
	if key.length() != 64 or not key.is_valid_hex_number():
		_fail("no random key of 256 bits for llama-server")
	_sup.start()
	if OS.get_environment(name) != key:
		_fail("the key must stay the same as long as the app runs")
	OS.unset_environment(name)
	_sup.start()
	if OS.get_environment(name) == key:
		_fail("every run of the app needs a key of its own")
	if args.contains("api-key"):
		_fail("the key must not be on the command line")
	OS.set_environment(name, "mine")
	_sup.start()
	if OS.get_environment(name) != "mine":
		_fail("a key set by the user must stay")
	if before == "":
		OS.unset_environment(name)
	else:
		OS.set_environment(name, before)

## R-14: llama-server finds the CUDA of the Python packages, before any other.
func _check_cuda_path() -> void:
	var base := ProjectSettings.globalize_path("res://logs/run/test-cuda/")
	var before := OS.get_environment("PATH")
	ProcessSupervisorScript.add_cuda_to_path(base)
	if OS.get_environment("PATH") != before:
		_fail("without the packages the PATH must stay")
	var bin: String = base + ProcessSupervisorScript.CUDA_DIR + "cublas/bin"
	DirAccess.make_dir_recursive_absolute(bin)
	ProcessSupervisorScript.add_cuda_to_path(base)
	ProcessSupervisorScript.add_cuda_to_path(base)
	if OS.get_environment("PATH") != bin.replace("/", "\\") + ";" + before:
		_fail("the CUDA folder is not in front of the PATH, once: %s"
			% OS.get_environment("PATH").left(300))
	OS.set_environment("PATH", before)
	var dir := bin
	while dir.length() >= base.length() - 1:
		DirAccess.remove_absolute(dir)
		dir = dir.get_base_dir()

func _unit_checks() -> void:
	_check_cuda_path()
	# path normalization used for the exe-path reap check
	if not ProcessSupervisorScript._same_path("C:\\A\\B.exe", "c:/a/b.EXE"):
		_fail("case/slash-insensitive path compare")
	# llama command line: reference flags + our log file (R-15)
	var joined: String = " ".join(_sup.build_llama_args())
	for want in ["--log-file", "--port 8080", "--mmproj", "-ngl 99",
			"--reasoning off", "Qwen4-35B-A3B-UD-IQ1_S-00001-of-00002.gguf",
			"-ot per_layer_token_embd=CPU", "--load-mode none", "--no-ui"]:
		if not joined.contains(want):
			_fail("llama args missing '%s'" % want)
	_check_key(joined)
	var log_script := preload("res://scripts/log.gd")
	log_script.enabled = false   # R-9
	if " ".join(_sup.build_llama_args()).contains("log-file"):
		_fail("llama-server writes a log although logs are off")
	log_script.enabled = true
	# a missing engram must be named, not end in a crash of llama-server
	if not str(_sup._llama_svc()["check_paths"]).contains("00002-of-00002"):
		_fail("the engram file is not checked before the start")
	# B-11: the llama service definition must declare its health path
	# the Setup page's backend waits with its models (R-24)
	_sup.backend_waits = true
	if _sup._backend_svc()["args"] != PackedStringArray(["--wait"]):
		_fail("the backend is not told to wait")
	_sup.backend_waits = false
	if not (_sup._backend_svc()["args"] as PackedStringArray).is_empty():
		_fail("the backend waits without being told")
	if String(_sup._llama_svc().get("health_path", "")) != "/health":
		_fail("llama service missing health_path=/health")
	# port busy-probe primitive: free -> occupied -> free (the SYNC probe,
	# still used by the startup adopt check - B-10 keeps it working)
	if _sup.port_busy(LISTEN_PORT):
		_fail("port %d should be free before the probe listener" % LISTEN_PORT)
	var listener := TCPServer.new()
	if listener.listen(LISTEN_PORT) != OK:
		_fail("could not occupy port %d for the busy probe" % LISTEN_PORT)
	elif not _sup.port_busy(LISTEN_PORT):
		_fail("port %d should read busy while TCPServer listens" % LISTEN_PORT)
	listener.stop()
	if _sup.port_busy(LISTEN_PORT):
		_fail("port %d should be free again after stop()" % LISTEN_PORT)

func _stub_status_file(port: int) -> String:
	return ProjectSettings.globalize_path("res://logs/run/test-health-%d.txt" % port)

func _start_stub(port: int, status: int) -> void:
	var sf := _stub_status_file(port)
	var f := FileAccess.open(sf, FileAccess.WRITE)
	if f == null:
		_fail("cannot write health stub status file %s" % sf)
		return
	f.store_string(str(status))
	f = null
	var pid := OS.create_process(_python,
		PackedStringArray([_stub_py, str(port), sf]))
	if pid <= 0:
		_fail("could not start health stub on port %d" % port)
	if port == SYNC_PORT:
		_sync_stub_pid = pid
	else:
		_ready_stub_pid = pid

func _set_stub_status(port: int, status: int) -> void:
	var f := FileAccess.open(_stub_status_file(port), FileAccess.WRITE)
	if f == null:
		_fail("cannot rewrite health stub status file for port %d" % port)
		return
	f.store_string(str(status))

func _advance(now: int) -> void:
	# dead-pid liveness settles within a frame or two of the taskkill
	if _dead_check_pid > 0 and now - _dead_check_ms > 400:
		if _sup._process_alive(_dead_check_pid):
			_fail("B-10: killed pid still reported alive by _process_alive")
		_dead_check_pid = -1
	if not _sync_done:
		# retry the sync probe until the just-spawned stub is listening
		var got: int = _sup.http_status(SYNC_PORT, "/health", 300)
		if got == 200:
			if _sup.http_status(FREE_PORT, "/health", 250) != 0:
				_fail("B-11: http_status on a closed port should be 0")
			_sync_done = true
			print("TEST: sync http_status 200/refused ok")
			if _pending_ready:
				_start_ready_test()
		return
	match _stage:
		0:
			_advance_ready(now)
		1:
			_advance_watch(now)
		2:
			if _results.has("test-dies"):
				if _results["test-dies"] != false:
					_fail("B-10: a service that died must end the wait " \
						+ "with service_ready(false)")
				_stage = 3
				_finish()

func _advance_ready(now: int) -> void:
	var el := now - _ready_start_ms
	# scripted timeline: health stub (HTTP 500) spawns at +0.8 s - the
	# port opening LATER is the B-10 async part; /health flips to 200 only
	# after the loop has actually SEEN the 500 (>= +3.5 s) and only then
	# may service_ready(true) arrive (B-11).
	if _ready_stub_spawned_ms == 0 and el >= 800:
		_start_stub(READY_PORT, 500)
		_ready_stub_spawned_ms = now
	if _ready_stub_spawned_ms > 0 and el >= 3500 and _stub500_seen:
		_set_stub_status(READY_PORT, 200)
		_ready_stub_spawned_ms = -2  # flipped; never flip again
	if _results.has("test-ready"):
		_watch_deltas = false
		if _results["test-ready"] != true:
			_fail("ready-wait must report service_ready(true) once " \
				+ "/health answers 200, got %s" % str(_results))
		elif _max_frame_delta > 250:
			_fail("B-10: ready-wait stalled the main thread for %d ms"
				% _max_frame_delta)
		elif el < 3500:
			_fail("B-11: ready(true) at %d ms, before the /health 200 " \
				+ "flip at 3500 ms - open port must not count as ready" % el)
		elif not _stub500_seen:
			_fail("B-11: detail history should have shown /health 500 " \
				+ "while unhealthy, got %s" % str(_detail_hist))
		elif not String(_details.get("test-ready", "~")).is_empty():
			_fail("B-11: service_detail should clear once healthy, " \
				+ "got '%s'" % str(_details.get("test-ready")))
		else:
			print(("TEST: async + health-gated ready at %d ms, " \
				+ "max frame stall %d ms") % [el, _max_frame_delta])
		_action_ms = Time.get_ticks_msec() + 500
		_stage = 1

var _ready_stub_spawned_ms := 0
var _stub500_seen := false

func _advance_watch(now: int) -> void:
	# the periodic health watch must notice the stub going back to 500
	# and re-emit service_ready(false) + a detail, then recover (true).
	if not _saw_down:
		if now >= _action_ms:
			_set_stub_status(READY_PORT, 500)
			_action_ms = now + 8000
	elif not _saw_up_again:
		if now >= _action_ms:
			_set_stub_status(READY_PORT, 200)
			_action_ms = now + 8000
	else:
		print("TEST: health watch flip down/up observed")
		_start_death_test()
		_action_ms = now + 10_000
		_stage = 2

func _on_ready(name: String, ok: bool) -> void:
	if _stage == 1 and name == "test-ready":
		if not ok:
			if not _saw_down:
				_saw_down = true
				if String(_details.get("test-ready", "")).find("not answering") < 0:
					_fail("B-11: health-down should set a 'not answering' " \
						+ "detail, got '%s'" % str(_details.get("test-ready", "")))
				_action_ms = Time.get_ticks_msec() + 500
		elif _saw_down:
			_saw_up_again = true
		return
	_results[name] = ok

func _on_detail(_name: String, text: String) -> void:
	_details[_name] = text
	_detail_hist.append(text)
	if text.contains("/health 500"):
		_stub500_seen = true

func _start_ready_test() -> void:
	## B-10 + B-11: the ready-wait loop must await (not block the main
	## thread), detect a port that opens later, and only report ready
	## once /health answers 200.
	var pid: int = _sup.spawn_service(_dummy_svc("test-ready", _python))
	if pid <= 0:
		_fail("spawn test-ready dummy failed")
		_stage = 3
		_finish()
		return
	_sup._owned["test-ready"] = pid
	_sup.service_ready.connect(_on_ready)
	_sup.service_detail.connect(_on_detail)
	_sup._ready_check.call_deferred("test-ready", pid, READY_PORT, "/health")
	_ready_start_ms = Time.get_ticks_msec()
	_action_ms = _ready_start_ms + 25_000
	_last_ms = _ready_start_ms  # not the blocking checks earlier this frame
	_watch_deltas = true
	_stage = 0

func _start_death_test() -> void:
	## B-10: a process that dies during startup ends the wait with false
	## (this also exercises the tasklist-free _process_alive path).
	var pid: int = _sup.spawn_service(_dummy_svc("test-dies", _python))
	if pid <= 0:
		_fail("spawn test-dies dummy failed")
		return
	_sup._owned["test-dies"] = pid
	_sup._ready_check.call_deferred("test-dies", pid, DEATH_PORT)
	_sup._taskkill_tree(pid)  # dies on purpose, right away

func _dummy_svc(svc_name: String, exe: String) -> Dictionary:
	return {
		"name": svc_name,
		"exe": exe,
		"args": PackedStringArray(["-c", "import time; time.sleep(120)"]),
		"port": 0,
	}

func _spawn_dummies() -> void:
	_dummy1 = _sup.spawn_service(_dummy_svc("test-dummy1", _python))
	_dummy2 = _sup.spawn_service(_dummy_svc("test-dummy2", _python))
	if _dummy1 <= 0 or _dummy2 <= 0:
		_fail("spawn_service returned pid<=0 (%d, %d)" % [_dummy1, _dummy2])
		return
	if not _sup._process_alive(_dummy1) or not _sup._process_alive(_dummy2):
		_fail("dummy processes not alive right after spawn")
	# B-10: liveness is OS.is_process_running only - a dead pid needs no
	# tasklist probe (killing a child we just spawned, then checking).
	var quick := OS.create_process(_python,
		PackedStringArray(["-c", "import time; time.sleep(0.2)"]))
	if quick > 0:
		_sup._taskkill_tree(quick)
		# give taskkill a beat, then the answer must be plain false
		await_finish_dead(quick)
	# pid files must carry the spawned pids (logs/run/)
	_expect_file_content("logs/run/test-dummy1.pid",
		"%d\n%d" % [_dummy1, OS.get_process_id()])
	_expect_file_content("logs/run/test-dummy2.pid",
		"%d\n%d" % [_dummy2, OS.get_process_id()])

var _dead_check_pid := -1
var _dead_check_ms := 0

func await_finish_dead(pid: int) -> void:
	_dead_check_pid = pid
	_dead_check_ms = Time.get_ticks_msec()

func _wrong_exe_reap() -> void:
	## A pid file whose process is NOT our exe must never be killed.
	var svc := _dummy_svc("test-dummy1", "C:/Windows/System32/notepad.exe")
	_sup.reap_stale(svc)

func _check_wrong_exe_left_alive() -> void:
	if not _sup._process_alive(_dummy1):
		_fail("wrong-exe reap killed a process it must leave alone")
	if FileAccess.file_exists("res://logs/run/test-dummy1.pid"):
		_fail("stale pid file should be cleared even when not killing")
	# a second window of the app is open: its service is not a leftover
	var script := ProjectSettings.globalize_path("res://logs/run/test-window.gd")
	var f := FileAccess.open(script, FileAccess.WRITE)
	f.store_string("extends SceneTree\nfunc _process(_d):\n"
		+ "\treturn Time.get_ticks_msec() > 20000\n")
	f.close()
	var other := OS.create_process(OS.get_executable_path(),
		["--headless", "--path", OS.get_temp_dir(), "--script", script])
	var pid_file := ProjectSettings.globalize_path("res://logs/run/test-dummy1.pid")
	f = FileAccess.open(pid_file, FileAccess.WRITE)
	f.store_string("%d\n%d" % [_dummy1, other])
	f.close()
	_sup.reap_stale(_dummy_svc("test-dummy1", _python))
	if not _sup._process_alive(_dummy1) or not FileAccess.file_exists(pid_file):
		_fail("the service of another open window was taken for a leftover")
	_sup._taskkill_tree(other)
	DirAccess.remove_absolute(script)
	# now reap the same pid with the MATCHING exe: it must die
	_sup._write_pid(ProjectSettings.globalize_path("res://logs/run/test-dummy1.pid"),
		_dummy1)
	_sup.reap_stale(_dummy_svc("test-dummy1", _python))

func _check_reaped_and_cleanup() -> void:
	if _sup._process_alive(_dummy1):
		_fail("correct-exe reap did not kill pid %d" % _dummy1)
	if FileAccess.file_exists("res://logs/run/test-dummy1.pid"):
		_fail("reaped service left its pid file")
	_check_down_reasons()
	_sup._taskkill_tree(_dummy2)  # stand-in for _exit_tree's stop

func _check_down_reasons() -> void:
	## A red light must say why (R-20), and a backend that dies after
	## startup must turn it red (R-15); it has no /health to probe.
	var ready := {}
	var why := {}
	var on_ready := func(n: String, ok: bool) -> void: ready[n] = ok
	var on_detail := func(n: String, text: String) -> void: why[n] = text
	_sup.service_ready.connect(on_ready)
	_sup.service_detail.connect(on_detail)
	var svc := _dummy_svc("test-missing", "C:/nowhere/missing.exe")
	svc["port"] = FREE_PORT
	_sup._start_service(svc)
	if ready.get("test-missing") != false \
			or not String(why.get("test-missing", "")).contains("missing.exe"):
		_fail("missing exe must be reported with its path, got %s" % str(why))
	_sup._watch_health("test-gone", _dummy1, 0, "")   # _dummy1 was reaped
	_sup._watch["test-gone"]["next_ms"] = 0
	_sup._process(0.0)
	if ready.get("test-gone") != false \
			or not String(why.get("test-gone", "")).contains("stopped"):
		_fail("a dead backend must turn its light red, got %s" % str(ready))
	_sup._watch.erase("test-gone")
	_sup.service_ready.disconnect(on_ready)
	_sup.service_detail.disconnect(on_detail)

func _finish() -> void:
	if _sup._process_alive(_dummy2):
		_fail("taskkill tree did not kill dummy2")
	for pid in [_sync_stub_pid, _ready_stub_pid]:
		if pid > 0:
			_sup._taskkill_tree(pid)
	for f in ["test-dummy1", "test-dummy2", "test-dies"]:
		var p := "res://logs/run/%s.pid" % f
		if FileAccess.file_exists(p):
			DirAccess.remove_absolute(ProjectSettings.globalize_path(p))
	for port in [SYNC_PORT, READY_PORT]:
		var p := _stub_status_file(port)
		if FileAccess.file_exists(p):
			DirAccess.remove_absolute(p)
	if _failures > 0:
		print("TEST FAIL: %d problem(s)" % _failures)
		quit(1)
		return
	print("TEST: supervisor OK")
	quit(0)

func _expect_file_content(res_path: String, want: String) -> void:
	var f := FileAccess.open(res_path, FileAccess.READ)
	if f == null:
		_fail("pid file %s missing (%s)" % [res_path,
			error_string(FileAccess.get_open_error())])
		return
	var got := f.get_as_text().strip_edges()
	if got != want:
		_fail("pid file %s = '%s', want '%s'" % [res_path, got, want])

func _fail(msg: String) -> void:
	print("TEST FAIL: ", msg)
	_failures += 1
