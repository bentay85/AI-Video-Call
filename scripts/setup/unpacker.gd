extends RefCounted
## Puts the files that programs other than Godot must read next to the exe
## (R-17): the backend's source for Python, its lock file for uv, and the list
## of requirements. They travel inside the exe; export_presets.cfg names them.
## Static only.

const Log := preload("res://scripts/log.gd")

const FILES := ["requirements.json", "backend/pyproject.toml",
	"backend/uv.lock", "backend/.python-version"]
const SOURCES := "backend/src"


## Everything below `from` that must lie below `root`, both with a slash at
## the end. DirAccess lists what is inside the exe as well.
static func files(from: String) -> PackedStringArray:
	var out := PackedStringArray(FILES)
	for file in DirAccess.get_files_at(from + SOURCES):
		if file.ends_with(".py"):
			out.append(SOURCES + "/" + file)
	return out


## Writes what is missing or, after an update of the exe, different. Returns
## "" or what went wrong, for the user.
static func unpack(from: String, root: String) -> String:
	if FileAccess.file_exists(root + "project.godot"):
		Log.log("Setup: the exe is in the project's folder, "
			+ "its files are used as they are")
		return ""
	var written := 0
	for file in files(from):
		var wanted := FileAccess.get_file_as_bytes(from + file)
		if wanted.is_empty() and FileAccess.get_open_error() != OK:
			return "The app is incomplete: %s is not in it." % file
		var path := root + file
		if FileAccess.file_exists(path) \
				and FileAccess.get_file_as_bytes(path) == wanted:
			continue
		DirAccess.make_dir_recursive_absolute(path.get_base_dir())
		var out := FileAccess.open(path, FileAccess.WRITE)
		if out == null or not out.store_buffer(wanted):
			push_error("Setup: cannot write %s" % path)
			return ("The app cannot write to %s. Close it, move it to a folder "
				+ "of your own and start it there.") % root
		out.close()
		written += 1
	if written > 0:
		Log.log("Setup: unpacked %d files to %s" % [written, root])
	return ""
