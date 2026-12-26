extends SceneTree
# Live test for ProcessSupervisor (R-15): drives the REAL startup path for
# the TTS backend (never llama-server - this stays inside the 2 GB CPU
# budget). Two supported scenarios:
#  - port 8765 free: the supervisor must spawn the backend, reach
#    readiness, and on exit taskkill it (port free again, pid file gone);
#  - port 8765 busy (user's own backend): the supervisor must ADOPT it -
#    no pid file written, and after exit the foreign process stays up.
# Run CPU-only:  $env:ONNX_PROVIDER="CPUExecutionProvider"
#   Godot --headless --path . --script res://tests/godot/test_supervisor_live.gd

const ProcessSupervisorScript := preload("res://scripts/process_supervisor.gd")
const BACKEND_PORT := 8765

var _sup: Node
var _stage := 0          # 0 waiting for ready, 1 freed, 2 verifying, 3 done
var _ready_ok: bool = false
var _spawned: bool = false  # did WE start it (vs adopt)?
var _t0 := 0
var _verify_ms := 0
var _failures := 0

func _initialize() -> void:
	_t0 = Time.get_ticks_msec()
	_spawned = not _sup_probe(BACKEND_PORT)
	print("TEST: port ", BACKEND_PORT, " ",
		"free -> spawn path" if _spawned else "busy -> adopt path")
	_sup = ProcessSupervisorScript.new()
	_sup.start_backend = true
	_sup.start_llama = false
	_sup.service_ready.connect(func(svc: String, ok: bool) -> void:
		print("TEST: service_ready ", svc, " ok=", ok)
		if svc == "backend" and _stage == 0:
			_ready_ok = ok)
	root.add_child(_sup)

func _process(_delta: float) -> bool:
	if _stage == 0:
		if not _ready_ok:
			if Time.get_ticks_msec() - _t0 > 90_000:
				print("TEST FAIL: backend never became ready (90 s)")
				_teardown()
				quit(1)
				return true
			return false
		if _spawned:
			var f := FileAccess.open("res://logs/run/backend.pid", FileAccess.READ)
			if f == null:
				print("TEST FAIL: spawn path must write logs/run/backend.pid")
				_failures += 1
			else:
				print("TEST: backend pid file = ", f.get_as_text().strip_edges())
				f.close()
		elif FileAccess.file_exists("res://logs/run/backend.pid"):
			print("TEST FAIL: adopt path must not write a pid file")
			_failures += 1
		_sup.free()  # runs _exit_tree: taskkill only for the spawned one
		_stage = 1
		_verify_ms = Time.get_ticks_msec()
		return false
	if _stage == 1:
		if Time.get_ticks_msec() - _t0 > 115_000:
			print("TEST FAIL: overall timeout in verify stage")
			quit(1)
			return true
		if Time.get_ticks_msec() - _verify_ms < 500:
			return false
		var busy := _sup_probe(BACKEND_PORT)
		if _spawned:
			if busy:
				print("TEST FAIL: port still busy after supervisor exit")
				_failures += 1
			if FileAccess.file_exists("res://logs/run/backend.pid"):
				print("TEST FAIL: pid file not cleaned at exit")
				_failures += 1
		elif not busy:
			print("TEST FAIL: adopted (foreign) backend was killed!")
			_failures += 1
		if _failures > 0:
			print("TEST FAIL: %d problem(s)" % _failures)
			quit(1)
			return true
		print("TEST: supervisor live OK (%s path, %.1fs to ready)"
			% ["spawn" if _spawned else "adopt",
				(Time.get_ticks_msec() - _t0) / 1000.0])
		quit(0)
		return true
	return true

## port probe without the supervisor (tiny inline StreamPeerTCP check)
func _sup_probe(port: int) -> bool:
	var tcp := StreamPeerTCP.new()
	if tcp.connect_to_host("127.0.0.1", port) != OK:
		return false
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < 500:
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

func _teardown() -> void:
	if _sup != null and is_instance_valid(_sup):
		_sup.free()
