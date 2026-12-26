extends SceneTree
## The files the exe puts next to itself (R-17), from this project instead of
## from inside an exe.
## Run: godot --headless --path . --script res://tests/godot/test_unpacker.gd

const Unpacker := preload("res://scripts/setup/unpacker.gd")

var _root := ProjectSettings.globalize_path("user://unpack test") + "/"
var _failures := 0


func _initialize() -> void:
	_clean()
	DirAccess.make_dir_recursive_absolute(_root)
	var files := Unpacker.files("res://")
	_expect(files.has("backend/src/server.py")
		and files.has("backend/uv.lock"), "the backend is on the list")
	_expect(Unpacker.unpack("res://", _root) == "", "it unpacks")
	_expect(_same(files), "every file arrives unchanged")

	var server := _root + "backend/src/server.py"
	_write(server, "old version")
	var other := _root + "requirements.json"
	var before := FileAccess.get_modified_time(other)
	OS.delay_msec(1100)
	_expect(Unpacker.unpack("res://", _root) == "" and _same(files),
		"after an update the new version is there")
	_expect(FileAccess.get_modified_time(other) == before,
		"what did not change is not written again")

	_write(_root + "project.godot", "")
	_write(server, "being worked on")
	_expect(Unpacker.unpack("res://", _root) == ""
		and FileAccess.get_file_as_string(server) == "being worked on",
		"an exe in the project's own folder leaves the source alone")
	DirAccess.remove_absolute(_root + "project.godot")

	DirAccess.remove_absolute(server)
	DirAccess.make_dir_absolute(server)   # a file cannot be written there
	_expect(Unpacker.unpack("res://", _root).contains("cannot write"),
		"a folder that cannot be written to is explained")
	DirAccess.remove_absolute(server)
	_clean()
	print("TEST: unpacker %s" % ("OK" if _failures == 0
		else "FAIL (%d)" % _failures))
	quit(_failures)


func _same(files: PackedStringArray) -> bool:
	for file in files:
		if FileAccess.get_file_as_bytes(_root + file) \
				!= FileAccess.get_file_as_bytes("res://" + file):
			print(file)
			return false
	return true


func _write(path: String, text: String) -> void:
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(text)
	f.close()


## Only what unpack() writes.
func _clean() -> void:
	for file in Unpacker.files("res://"):
		DirAccess.remove_absolute(_root + file)
	for dir in ["backend/src", "backend", ""]:
		DirAccess.remove_absolute(_root + dir)


func _expect(ok: bool, what: String) -> void:
	print(("TEST OK (%s)" if ok else "TEST FAIL (%s)") % what)
	if not ok:
		_failures += 1
