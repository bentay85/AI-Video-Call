extends SceneTree
# A service that is stopped and started at once (another context length, model
# or version: R-38, R-39) must be a new process, not the dying one adopted.
# Run: Godot --headless --path . --script res://tests/godot/test_restart.gd

const Supervisor := preload("res://scripts/process_supervisor.gd")
const PORT := 45129

var _failures := 0


func _initialize() -> void:
	_run()


func _run() -> void:
	var sup: Node = Supervisor.new()
	sup.start_backend = false
	sup.start_llama = false
	sup.HEALTH_INTERVAL_S = 0.1
	root.add_child(sup)
	await process_frame
	var status := ProjectSettings.globalize_path("user://restart_status.txt")
	var f := FileAccess.open(status, FileAccess.WRITE)
	f.store_string("200")
	f.close()
	var python := ProjectSettings.globalize_path(
		"res://backend/.venv/Scripts/python.exe")
	var svc := {"name": "restart-test", "exe": python, "port": PORT,
		"health_path": "/health", "args": PackedStringArray([
			ProjectSettings.globalize_path("res://tests/godot/health_stub.py"),
			str(PORT), status])}
	var pids := {}
	for i in 4:
		sup._start_service(svc)
		if i == 2:   # stopped while it still waits for the port
			sup.stop("restart-test")
			sup._start_service(svc)
		var until := Time.get_ticks_msec() + 15000
		while sup.states.get("restart-test") != true \
				and Time.get_ticks_msec() < until:
			await process_frame
		_expect(sup.states.get("restart-test") == true, "start %d works" % i)
		var pid: int = sup._owned.get("restart-test", -1)
		_expect(pid > 0 and not pids.has(pid), "with a process of its own")
		pids[pid] = true
		await create_timer(0.25).timeout   # a health probe is on its way
		sup.stop("restart-test")
	_expect(sup._owned.is_empty(), "nothing is left")
	print("TEST: restart %s" % ("OK" if _failures == 0
		else "FAIL (%d)" % _failures))
	quit(0 if _failures == 0 else 1)


func _expect(ok: bool, what: String) -> void:
	print("TEST %s (%s)" % ["OK" if ok else "FAIL", what])
	_failures += int(not ok)
