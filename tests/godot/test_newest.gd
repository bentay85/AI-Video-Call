extends SceneTree
# Newer versions and other models (R-38), without the network: picking a build
# from GitHub's list, loosening pyproject.toml, reading the models folder, what
# the services are started with.
# Run: Godot --headless --path . --script res://tests/godot/test_newest.gd

const Newest := preload("res://scripts/setup/newest.gd")
const Supervisor := preload("res://scripts/process_supervisor.gd")

var _failures := 0
var _root := ProjectSettings.globalize_path("user://newest_test") + "/"
var _repo := ProjectSettings.globalize_path("res://")


func _initialize() -> void:
	_test_pick()
	_test_relax()
	_test_python_build()
	_test_models()
	_test_services()
	print("TEST: newest versions %s" % ("OK" if _failures == 0
		else "FAIL (%d)" % _failures))
	quit(0 if _failures == 0 else 1)


func _asset(file: String, digest := "sha256:ab") -> Dictionary:
	return {"name": file, "size": 5.0, "digest": digest,
		"browser_download_url": "https://x/" + file}


func _test_pick() -> void:
	var got := Newest.pick_llama([
		{"assets": []},
		{"assets": [_asset("cudart-llama-bin-win-cuda-12.4-x64.zip"),
			_asset("llama-b9-bin-win-cuda-13.5-x64.zip"),
			_asset("llama-b9-bin-win-cuda-12.4-x64.zip", "")]},
		{"assets": [_asset("llama-b8-bin-win-cuda-12.4-x64.zip")]},
		{"assets": [_asset("llama-b7-bin-win-cuda-12.4-x64.zip")]}])
	_expect(got["build"] == "b8-cuda12.4" and got["parts"] == [{"size": 5,
		"sha256": "ab", "url": "https://x/llama-b8-bin-win-cuda-12.4-x64.zip"}],
		"the newest with a file for CUDA 12 and a checksum: %s" % got)
	_expect(Newest.pick_llama([]).is_empty()
		and Newest.pick_llama({"message": "rate limit"}).is_empty(), "or none")


func _test_relax() -> void:
	var toml := FileAccess.get_file_as_string(_repo + "backend/pyproject.toml")
	var loose := Newest.relax(toml)
	_expect(loose.contains("\"misaki>=") and loose.contains("\"mcp>="),
		"exact versions are loosened")
	_expect(loose.contains("\"onnxruntime-gpu[cuda,cudnn]==1.26.0\"")
		and loose.contains("\"transcribe-cpp==")
		and loose.contains("requires-python = \"==3.12.*\""),
		"not what CUDA 12 holds")
	var whl := "transcribe_cpp_native_cu12-9.8.7-py3-none-win_amd64.whl"
	var newer := Newest.relax(toml, {"assets": [_asset("a.zip"), _asset(whl)]})
	_expect(newer.contains("\"transcribe-cpp==9.8.7\"")
		and newer.contains("\"transcribe-cpp-native-cu12==9.8.7\"")
		and newer.contains("transcribe-cpp-native-cu12 = { url = \"https://x/"
			+ whl + "\" }"), "but with its new build for CUDA 12")
	_expect(Newest.relax(toml, {"assets": [_asset("a.zip")]}) == loose,
		"without one it stays")


func _test_python_build() -> void:
	_write("backend/uv.lock", "name = \"a\"\nversion = \"1\"\n")
	_write("backend/newest/uv.lock", "name = \"a\"\nversion = \"2\"\n")
	_write(Newest.PACKAGES + "/backend.pth", _root + "backend")
	_write("backend/newest/build.txt", "today\n" + Newest.lock_id(_root))
	_expect(Newest.build(Newest.PYTHON, _root) == "today"
		and Newest.changes(_root) == PackedStringArray(["a 1 -> 2"]), "is there")
	var on := {"enabled": true, "llama": true, "python": true, "model": "x"}
	_expect(Newest.choice(on, _root) == {"llama": "", "python": "today",
		"model": "", "mmproj": ""}, "only what is there is used")
	on["enabled"] = false
	_expect(Newest.choice(on, _root)["python"] == "", "nothing when it is off")
	_write("backend/uv.lock", "name = \"a\"\nversion = \"3\"\n")
	_expect(Newest.build(Newest.PYTHON, _root) == "",
		"not after an update of the app")


func _test_models() -> void:
	if not FileAccess.file_exists(_repo + Supervisor.LLM_MODEL):
		print("TEST SKIP (the models are not here)")
		return
	var models := Newest.models(_repo)
	var qwen := models.filter(func(m: Dictionary) -> bool:
		return m["path"] == Supervisor.LLM_MODEL)
	_expect(qwen.size() == 1 and qwen[0]["mmproj"] == Supervisor.LLM_MMPROJ
		and qwen[0]["mib"] in range(10500, 11000), "Qwen4 without its table: %s" % [qwen])
	_expect(not models.any(func(m: Dictionary) -> bool:
		return m["path"].contains("cohere")), "speech models are no choice")


func _test_services() -> void:
	var s: Node = Supervisor.new()
	s.autostart = false
	s._root = "R/"
	s.backend_waits = true
	_expect(s._backend_svc()["exe"].ends_with("/.venv/Scripts/backend.exe")
		and s._llama_svc()["exe"] == "R/bin/llama.cpp/llama-server.exe"
		and s._llama_svc()["check_paths"].size() == 4, "the tested ones")
	s.engines = {"llama": "b8", "python": "today", "model": "models/a/b.gguf",
		"mmproj": "models/a/m.gguf"}
	var backend: Dictionary = s._backend_svc()
	var llama: Dictionary = s._llama_svc()
	_expect(backend["exe"] == "R/backend/newest/.venv/Scripts/python.exe"
		and backend["args"][-1] == "--wait"
		and llama["exe"] == "R/bin/llama.cpp-newest/llama-server.exe"
		and llama["args"].slice(0, 4) == PackedStringArray(["-m",
			"R/models/a/b.gguf", "--mmproj", "R/models/a/m.gguf"]),
		"or the chosen ones")
	s.free()


func _write(path: String, text: String) -> void:
	DirAccess.make_dir_recursive_absolute((_root + path).get_base_dir())
	var f := FileAccess.open(_root + path, FileAccess.WRITE)
	f.store_string(text)


func _expect(ok: bool, what: String) -> void:
	print("TEST %s (%s)" % ["OK" if ok else "FAIL", what])
	_failures += int(not ok)
